"""What an operator sets for an SAP S/4HANA connection through CPI, once for each side (design decision 1; R13.20).

`base_url` is the CPI runtime's address; the connector adds the iFlow's entry point to it
(`/http/fcon/read`), so a side can't be pointed at the other side's entry point. `token_url`,
`client_id` and the secret `client_secret` are a CPI technical user's client details: only the
hub's worker is given them, and it signs in for the package (ADR 0044). `language` is the one a
product's name is read in; `condition_type` the selling prices' condition type.
"""

import fcon_sdk as fc


class SapS4CpiSettings(fc.Settings):
    """A CPI runtime and the client details a side signs in with, the language of names, the prices' condition type."""

    base_url: str
    token_url: str
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    language: str = "EN"
    condition_type: str = "PPR0"
