"""The JSON API under `/api/v1/` (server-commands, design decisions 2 and 3; ADR 0032).

What the command line's server commands call with an API token. `routes` turns JSON into calls of
the services (`status`, `runs`, `check`, the budgets) and their answers back into JSON; `access` checks the
token on every route and reads a request's body; `errors` gives every refusal one form. The
services take the store, the caller and plain values, so a page can call them too.
"""
