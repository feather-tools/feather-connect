"""What the dashboard's pages show, read from the store (basic-dashboard, design decision 4).

One module per page: the overview, the runs and a run, a task, and the logs. Each function
checks the caller's right, reads within the caller's tenant only, and gives frozen dataclasses
that a page, or later a JSON route, prints as they are. The HTML routes are in
`fcon_server.run_pages`.
"""
