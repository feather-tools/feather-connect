# ADR Review Manifest

- Status: no new ADR
- Review date: 2026-12-23

## Review Summary

No new ADR. Finding templates through the entry point `fcon.templates` applies ADR 0041's way of
finding connector packages, and a template as a package of its own, copied into the customer's
package, is R13.18's decision. The local package index (design decision 4) is a stop-gap until
releases publish the product's packages, not a lasting commitment. Each choice, with the
alternative rejected, is in `design.md`.

## In-Force ADRs Reviewed

- [0027 Project files and command answers](../../../adr/0027-project-files-and-command-answers.md): a copy is laid out as `fcon new` lays out a project; `fcon new --template` answers in the same JSON form, with the same exit codes
- [0041 Connector packages](../../../adr/0041-connector-packages.md): templates are found by entry point, as connector packages are; the template binds the SAP S4 CPI and Postgres packages' streams and operations by name
- [0045 Packages published into a registry](../../../adr/0045-packages-published-into-a-registry.md): a copy is built, published and installed like any flow package; `--bundle` carries libraries no index the server asks serves
- [0047 SAP through one CPI pass-through iFlow](../../../adr/0047-sap-through-one-cpi-pass-through-iflow.md): the template reads SAP only through the package's streams
