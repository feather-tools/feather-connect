## Why

Nobody can install Feather Connect without its source code. An operator builds the image from a
checkout, and a developer's new project can't find the flow library, because the packages are on no
index. This change (issue 235, R15.7) publishes both: putting a version tag on the code publishes the
image, signed and with a list of what it contains, and the Python packages.

What people get. An operator downloads one small setup file from a release and starts it; Docker
fetches exactly that release's image and refuses any other. A developer starts a project and it finds
the flow library, the command line and the built-in connectors by itself, at the version they choose.
A server fetches a flow's connector from the same address. The owner puts on a tag, and the rest
follows: no release appears unless its image and packages were built, tested and signed.

## What Changes

- **A release on a version tag.** Tagging `v0.1.0` on `main` checks the versions, builds the image for
  both kinds of processor and tests each, signs it, builds the packages, and publishes the release with
  its notes. A tag whose number is not the code's version is refused.
- **One version for everything**: `fcon-sdk`, `fcon-server`, `fcon-cli`, the built-in connectors
  (Postgres, HTTP, DuckDB) and the image. The first is 0.1.0.
- **The image** goes to `ghcr.io/feather-tools/fcon`, signed by the build itself with Sigstore's cosign
  (no key is stored), with its contents list (SBOM) attached.
- **The packages** go to a package index on this repository's GitHub Pages site,
  `https://feather-tools.github.io/feather-connect/simple/`, with every earlier version. PyPI comes
  later (owner, 28-Dec-2026: GitHub Pages first); #170 waits until then.
- **A new project names that index** for each of our packages, the built-in connectors included, so
  adding one later needs no setting up. Other libraries still come from PyPI.
- **A setup to download with each release**: the one-machine setup, naming the image by its digest (the
  fingerprint of its exact contents). The file in the repository goes on building from the checkout,
  for developers: it can't hold the digest of an image that is built from it.
- **The guides**: installing and upgrading from a release, checking the signature (optional), adding
  the index to a server, and the owner's steps for a release.

Not in this change:

- The SAP connector and the SAP product feed template. They move to the private repository (#243), and
  a published version can't be taken back. The template keeps its local index until then.
- Publishing on PyPI (#170); private connectors (#244); signing flow packages (#69).
- The documentation site (#233). It will share the Pages site: the one workflow that builds the site
  is made here, and #233 adds its pages to it.
- Checking the flow library's public names between releases, and upgrades with real data (#25).

How we will know it is broken: a release that fails shows as a failed workflow run on GitHub, which
emails whoever put on the tag, and no release appears. The index is rebuilt last: the run waits for it
and locks a small project from it, so a failure there is red too. By then the release is out, and
running the index's workflow again is the repair. Nothing runs in the product, so there is no new log, measure or alert.

## Capabilities

### New Capabilities

- `releases`: what a release publishes, under one version that never changes afterwards, and how
  developers and servers get its packages.

### Modified Capabilities

- `project-commands`: a new project finds the product's packages by itself.
- `deployment`: the standard setup of a release runs exactly that release's image.

## Impact

- Code: `scripts/release.py` (versions, the index's pages, the notes, the setup file); the skeleton of
  `fcon new`; the packages' versions and how they name each other. Nothing in the server.
- Workflows: a new `publish.yml` makes the release on a tag; a new `pages.yml` builds the Pages site.
  `release.yml` goes on keeping the draft, as a preview.
- Requirements: R15.7 Done for M1; R13.16 says "released on its own" today, and becomes "one
  distribution each, released together under the product's version"; D-10's registry is settled.
- Docs: `docs/deploy.md`, `docs/runbook.md` (An upgrade), `docs/architecture.md`, the release checklist
  in `AGENTS.md`. ADR 0061.
- The owner, once, on GitHub. Before the merge: let only the owner create `v*` tags. Before the first
  release: turn on Pages with "GitHub Actions" as its source, and immutable releases. After the first
  trial: make the image public, or nobody outside can fetch it.
- Undoing it: nothing in the product changes. A bad release is followed by a new version; operators go
  back by starting the previous release's setup.
