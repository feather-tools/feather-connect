"""A connection's values on the server (connection-secrets): its settings, its sealed secrets, its tests.

`sealing` seals and opens a secret under FCON_ENCRYPTION_KEY (ADR 0036); `service` is what the
command line, and later the pages, call to see, change and test a connection's values; it also
gives a worker a task's connection values. `oauth2` asks a side's token address for an access
token, for a connection that signs in with OAuth2 (oauth2-tokens).
"""
