# ADR Review Manifest

- Status: accepted (the owner, 29-Dec-2026)
- Review date: 2026-12-29

## Review Summary

One new ADR, 0063: the vendor-specific connectors, their simulated systems and their template live
in fcon-ready-made-integrations; the product keeps the generic connectors, light ERP 1 and POS 1,
and two example templates. The light systems' technical choices are in `design.md`.

## In-Force ADRs Reviewed

- [0040 The simulator apart from the product](../../../adr/0040-the-simulator-apart-from-the-product.md): the simulator stays an app of its own; its rule that every simulated system is a module of `fcon-simulator` is superseded by 0063 (a ready-made one comes from its own package)
- [0041 Connector packages](../../../adr/0041-connector-packages.md): a distribution per connector, found by entry point, with read and write sides, stays; the placing of the first vendor connectors and their template in this repository is superseded by 0063
- [0045 The registry](../../../adr/0045-packages-published-into-a-registry.md): a ready-made connector is published into a hub's registry like any third-party package; followed as it stands
- [0062 Releases on GitHub, one version for all](../../../adr/0062-releases-on-github-one-version.md): the built-in connectors and the new templates follow it; the SAP connector and template it held back leave the repository

## New Durable ADRs Created

- [0063 Ready-made integrations in their own repository](../../../adr/0063-ready-made-integrations-in-their-own-repository.md)
