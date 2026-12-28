## Context

Today `release.yml` keeps a draft of the next release's notes, CI builds the image and throws it away,
and `scripts/product_index.py` serves the packages on a developer's own machine. The owner agreed on
issue 235 (28-Dec-2026): the image on GitHub's registry, signed without a stored key, its contents list
attached; one version for all; the setup pinned to the image's digest; the packages on GitHub Pages
first, PyPI later. ADR 0062 holds where things are published and what a version covers. This file holds
the rest.

```mermaid
flowchart LR
    owner(["owner: tag v0.1.0"]) --> check["check: tag = every package's version,<br/>on main, not yet published"]
    check --> image["image, once per processor:<br/>build, push by digest,<br/>fetch it back, smoke test"]
    check --> wheels["packages:<br/>build the wheels"]
    image --> sign["join both, sign with cosign,<br/>check the signature and the list"]
    sign --> release["GitHub release:<br/>notes, wheels, setup file"]
    wheels --> release
    release --> pages["pages.yml, on main:<br/>rebuild the whole site"]
    pages --> index[("GitHub Pages<br/>/simple/: every release's wheels")]
    sign --> ghcr[("ghcr.io/feather-tools/fcon")]
```

## Goals / Non-Goals

**Goals:** one tag does it all, and no release appears before everything in it is tested and signed; an operator and a developer need no
checkout; every step but the pushing itself can be run and tested on a laptop.

**Non-Goals:** PyPI (#170); the SAP connector and its template (#243); the documentation pages (#233);
a `latest` tag on the image, since the guide pins a digest.

## Decisions

### 1. The tag starts it, and the release appears last

The owner pushes the tag. The workflow pushes each processor's image by its digest, fetches that digest
back and smoke-tests it, so what is tested is what is published. It joins the two under a passing name
(`build-<run>`), signs, then makes a draft release with every file, puts the version's name on the image,
and publishes the draft. If a step fails, no release appears. After a passing fault the same run is
started again; a fault in the code or the workflow needs a new version, since a tag is never moved.

The notes are made in this run from the merged pull requests between the last normal release's tag and
this one; only a published release counts, so a tag whose release failed is passed over. Today's kept draft stays as a preview only: it goes on collecting merges made after the tag,
and takes its number from labels, not from the tag. Rejected: publishing that draft; the owner
publishing first and the workflow filling it in, which shows an empty release while it builds, and
after a failure.

### 2. The wheels on the releases are the record; the index is made from them each time

`pages.yml` downloads the wheels of every published release, writes the index's pages with each wheel's
SHA-256, and publishes the whole site. A Pages site is replaced whole each time, so one workflow must own
it: #233 adds the documentation to the same run. The wheels are served from the site itself, since a
release's own download address leads to another host, which the server and `fcon build --bundle` refuse.
The release workflow starts `pages.yml` on `main`, as GitHub lets only the default branch publish the
site, and waits for it. Running it again is always safe. Rejected: a `gh-pages` branch, which keeps
every wheel in the repository's history for good and lets two workflows write over each other.

### 3. The setup file is made at release time

`deploy/compose.yaml` keeps building from the checkout. The release writes a copy with the build
taken out and `ghcr.io/feather-tools/fcon@sha256:…` in its place, and packs it with the `Caddyfile` and
`.env.example` as one download. It fails if it doesn't find exactly the three places it expects. A file
in the repository can't name the digest of an image built from that same commit. Rejected: a commit
after each release that writes the digest back, which leaves the tagged file naming the release before.

### 4. The product's three packages name each other exactly; a connector takes its version or later

`fcon-cli 0.1.0` needs `fcon-server==0.1.0` and `fcon-sdk==0.1.0`: they are one product. A connector
needs `fcon-sdk>=0.1.0`, its own version, because the worker runs it on the server's own flow library, which may be
newer; the contract version already guards what doesn't fit. Rejected: exact everywhere, which says less
than what really runs; no version, as today, which lets a new command line meet an old server package.

### 5. A new project says where each of our packages comes from

uv takes a package from our index only when the project says so for it, and lists it itself; what our
packages need in turn is looked for on PyPI (tried on 28-Dec-2026). So the project names our index for
every released package, the connectors it doesn't use yet included, and its development group lists
`fcon-server` beside `fcon-cli`, which needs it. Without that the lock fails today, and would take a
stranger's package if someone registered the name on PyPI. Rejected: our index for every library, which
would put it in front of PyPI for all of them.

### 6. A trial release

`v0.1.0rc1` publishes the same way, marked as a trial on GitHub. Once a normal version exists, uv passes
over it unless a project pins the library, the server and the command line all to it. The first run of the
workflow is such a trial, so a fault in it doesn't use up 0.1.0. The tag must be the code's version, so this change sets
0.1.0rc1, and a small pull request after a good trial sets 0.1.0. Rejected: a tag that differs from the code's version.

### 7. The contents list by the image build, the signature by cosign

The image build writes the list itself (SPDX, one per processor) and stores it with the image, so
signing the image's digest covers the list. The signature names this repository's release workflow and
the tag, and `cosign verify` in the guide checks both. No scenario covers either, since signing needs
GitHub itself: the release run checks both before it publishes, and the trial proves them. Rejected: a separate tool for the list, one more
thing to pin; a stored signing key, which can leak and must be replaced.

## Threats (security-baseline)

- **Someone with write access releases their own code** by pushing a tag. A rule on GitHub lets only the
  owner create `v*` tags. It is the real barrier, so it is set before this change merges: a tag runs the
  workflow of its own commit. The workflow's own check, that the tag is on `main`, catches mistakes only.
- **A published file is replaced.** Immutable releases, once on, lock the tag and its files, not the
  notes' text, so the guide takes the digest from the setup file; the
  setup names the image by digest; a project's lock and the server compare each wheel's SHA-256.
- **A stranger registers one of our names on PyPI.** A new project takes ours only from our index
  (decision 5). A server fetches only the file whose hash the lock gives.
- **A compromised action or build step** reads or publishes. Each job has only the rights it needs, only
  the signing job can sign, every action and the contents list's scanner are pinned, no secret is stored, and the
  build of the code runs in jobs that can't publish the release.
- **Something private reaches the public index.** The packages released are a list in the script, not
  whatever is in the folder; a test fails when a package is in neither the released nor the held-back list.

## Risks / Trade-offs

- The signing, the push and Pages can't be tried on a laptop or in a PR. The trial release proves them,
  and the workflow checks its own result each time.
- Moving to PyPI changes the index's address in every project once. The Pages index can stay up beside it.
- A Pages site holds at most 1 GB; a release's wheels are a few MB.

## Undoing it

Nothing in the product or its database changes. Removing the tag's workflow stops releases; what is
published stays, and an operator can go back to building from a checkout.
