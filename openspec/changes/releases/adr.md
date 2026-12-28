# ADR Review Manifest

- Status: accepted (the owner, 28-Dec-2026)
- Review date: 2026-12-28

## Review Summary

One new ADR, 0061: where releases are published, how the image is signed, and one version for all. It
settles D-10's image registry. The rest is in `design.md`.

## In-Force ADRs Reviewed

- [0008 fcon technical names](../../../adr/0008-fcon-technical-names.md): the image is `fcon`, the packages `fcon-*`
- [0015 Container setup](../../../adr/0015-container-setup.md): one image; its publishing and signing were left to R15.7
- [0041 Connector packages](../../../adr/0041-connector-packages.md): a distribution per connector stays; its context says each is versioned and released on its own, which 0061 changes for the built-in ones
- [0045 The registry](../../../adr/0045-packages-published-into-a-registry.md): a server takes libraries only from its own list of indexes, at the lock's hashes; followed as it stands

## New Durable ADRs Created

- [0061 Releases on GitHub, one version for all](../../../adr/0061-releases-on-github-one-version.md)
