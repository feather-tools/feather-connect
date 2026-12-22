"""Feather Connect's simulator: simulated outside systems for development, tests and demos.

The app (`app.build_app`) runs every installed simulated system side by side under
`/systems/<name>/`, with one control page (`/`) and its API (`/api/`). A simulated system is a
module built with the kit (`fcon_simulator.kit`), such as ERP 1 (`fcon_simulator.erp`) and POS 1
(`fcon_simulator.pos`). Never runs in production (ADR 0040, issue 131).
"""
