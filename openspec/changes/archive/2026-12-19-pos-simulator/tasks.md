## 1. First-time setup: only what this change adds

- [x] 1.1 The POS system's package under `simulator/packages/` (its own module and entry point, title "POS 1"; folded into one package by 3.7), in `simulator/pyproject.toml`'s dependencies, sources, pytest paths, coverage and import sorting; `uv lock` from `simulator/`; a deptry step from its folder in the CI job's Simulator section
- [x] 1.2 `acceptance-tests/` (for QA): the simulator started with POS 1 (`FCON_SIMULATOR_SYSTEMS=pos-1`); page objects for a program calling POS 1 (`pages/pos_program.py`: its token, items and invoices calls), for a test driving POS 1 through the control API (`pages/pos_control_api.py`) and for POS 1's section of the control page (`pages/pos_control_page.py`); the steps in `steps/pos_steps.py`

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 pos-simulator "The program gets the 5 invoices with its access token"
- [x] 2.2 pos-simulator "The access token is said to last 3600 seconds"
- [x] 2.3 pos-simulator "The expired access token is refused as not authorized"
- [x] 2.4 pos-simulator "A new access token reads the 5 invoices"
- [x] 2.5 pos-simulator "The program is told its refresh token is invalid"
- [x] 2.6 pos-simulator "The program still gets the 5 invoices with its access token"
- [x] 2.7 pos-simulator "The program is told the organization 60002 does not exist"
- [x] 2.8 pos-simulator "The program gets only INV-000001, changed to 1500.00"
- [x] 2.9 pos-simulator "The 5 invoices come in pages of 2, 2 and 1"
- [x] 2.10 pos-simulator "The item and its new price show among what POS 1 was sent"
- [x] 2.11 pos-simulator "Ginger tea at -5.00 is refused, Masala tea kept"
- [x] 2.12 pos-simulator "Masala tea is refused and not kept"
- [x] 2.13 pos-simulator "The read is told to try again after midnight UTC"
- [x] 2.14 pos-simulator "A failed call is told in the POS's words"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 The POS's format (decision 1): a missing or unknown organization on every call; a body or query it can't read answered 400 code 1001, never the kit's 422; each common call fault the spec's failed call does not drive (refused, sign-in expired and refused, call limit) answered in the POS's format
- [x] 3.2 The routes (decisions 4 to 6): item create and change with every field checked, a duplicate SKU and an unknown item refused; the received `items` and `prices`; invoices changed since a time, ordered by change then id, `per_page` from 1 to 200, `has_more_page`; the kit's data faults on invoices; a deleted invoice no longer served, and no deletions offered; the starting set of 5 invoices and the invoice maker
- [x] 3.3 The tokens (decisions 2 and 3): the token address's checks (grant type, refresh token), a missing, unknown or expired access token refused, the expiry after 3600 seconds on the kit's clock, the 1,000 newest kept, tokens not drawn from the seeded random numbers, no token in the call log; `access-tokens-expired` expiring the tokens given before it was switched on and none after, again after off and on
- [x] 3.4 The scenarios (decisions 4 and 7): `record-refused` for its share of item calls only; `day-limit-reached` with `Retry-After` the seconds to midnight UTC on the kit's clock; the common call limit as the per-minute one (429, `Retry-After: 60`, code 44: the simulator-app spec's "Too many calls" covers the limit itself); `refresh-refused` on the token address only
- [x] 3.5 Docs: `simulator/README.md` (POS 1 in a list of the simulated systems, with its address, its calls and its own scenarios); `docs/requirements.md` § 7, R9.3 and R13.21 still Partial, naming #133 done and #132 open (or both done, whichever merges second)
- [x] 3.6 `openspec validate pos-simulator --type change --strict` before archive: no errors; `--strict` only flags the fenced Gherkin scenarios as missing WHEN/THEN bullets (spec-as-source)
- [x] 3.7 One package (R13.21): the package folded into `fcon_simulator.pos`, its tests into `tests/pos/`, its entry point in `fcon-simulator`'s `pyproject.toml`; the workspace, lock file, coverage and CI's deptry step lose the package
- [x] 3.8 Access tokens kept with the state (decision 2): kept through `state.keep`, taken up at start, kept again after a reset, forgotten when they expire or past the 1,000 newest

## 4. One invoice with its line items (decision 8, the user's ask of 18-Dec-2026)

- [x] 4.1 pos-simulator "INV-000001 sold 1 Espresso machine and 2 Descaling kits"
- [x] 4.2 pos-simulator "The program is told invoice 460000000099999 does not exist"
- [x] 4.3 pos-simulator "The new invoice sells Masala tea at 120.00"
- [x] 4.4 Inner tests: the answer's shape, 404 code 1002, the sign-in and organization checks, the data faults, the starting lines adding up to each total, lines drawn from the seed once per state, kept across a restart and after a reset, forgotten with their invoice
- [x] 4.5 The new path in the API description (`openapi.json`)
- [x] 4.6 B7 confirmed by the owner on #123: confirmed by the owner, 19-Dec-2026, on #123

