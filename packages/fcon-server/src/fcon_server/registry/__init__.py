"""The package registry (package-registry; ADR 0042): published package versions and their libraries, per tenant.

`storage` keeps files in Postgres behind one small interface; `limits` holds the file cap, the
quota and the publish rate; `indexes` fetches libraries from the tenant's package indexes;
`administration` lists those indexes and sets the limits for an administrator; `publishing` is
the publish service the API's route calls; `sweeping` removes uploads left incomplete. Reads a
package file only through `fcon_sdk.package_file`, and never runs or unpacks a package's code.
"""
