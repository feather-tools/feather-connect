# 0062. Releases are published on GitHub alone, signed without a stored key, under one version

- Status: accepted (the owner, 28-Dec-2026)
- Date: 2026-12-28
- Decision-makers: the project owner
- Decided in: issue #235 (`openspec/changes/releases`); settles the image registry of catalogue decision D-10

## Context and Problem Statement

R15.7 asks for releases versioned by meaning, published as packages and as signed images with a list
of what they contain. ADR 0015 left the image's registry and signature open. Today only our own team
uses the packages; a PyPI account does not exist yet. The connectors were to be released each on its
own (ADR 0041, R13.16).

## Considered Options

- Everything on GitHub: the image on its container registry, the packages on an index of static pages
  on this repository's GitHub Pages site. PyPI when others need the packages.
- The packages on PyPI from the start.
- The packages on GitHub Packages, or straight from the files attached to a release.

And for versions: one for the product, its built-in connectors and the image, or one for each.

## Decision Outcome

Chosen option: "everything on GitHub, one version for all" (the owner, 28-Dec-2026).

- A tag `vX.Y.Z` on `main` releases `fcon-sdk`, `fcon-server`, `fcon-cli`, the built-in connectors and
  the image `ghcr.io/feather-tools/fcon`, all at X.Y.Z. A published version never changes;
  a trial is `vX.Y.ZrcN`.
- The image is signed by the release workflow with Sigstore's cosign, by the workflow's own identity.
  Its contents list is stored with it. Operators pin the image by digest; checking the signature is
  optional.
- The index is `https://feather-tools.github.io/feather-connect/simple/`, rebuilt from the wheels
  attached to every release. One workflow builds the whole Pages site, the documentation included.

### Consequences

- Good, because there is no account to create, no token to store and no service to run.
- Good, because one number answers "which version": of the server, the library or a connector.
- Good, because the index is an ordinary one, so uv, the server and the bundle need no change.
- Bad, because a project must name our index for each of our packages, and list `fcon-server` beside
  `fcon-cli`, or uv looks for them on PyPI. `fcon new` writes both.
- Bad, because the `fcon-*` names stay free on PyPI, and someone else could take one before we move.
- Bad, because a connector's fix waits for, or causes, a release of everything.
- Bad, because the move to PyPI means changing the address and locking each project again.

## More Information

GitHub Packages has no Python index. A release's files redirect to another host, which the server
and `fcon build --bundle` refuse. The Pages site is public, so nothing private is ever published there
(#244). A connector from another repository keeps its own version (#243).
