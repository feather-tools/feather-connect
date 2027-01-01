## 1. First-time setup: `acceptance-tests/` exists; only what this change adds

- [x] 1.1 The documentation as its maintainer builds it and its reader reads it (pages/documentation.py)

## 2. Step definitions: one task per group of pending steps

- [x] 2.1 The first flow, taken from the built page into a new project, checked and tested
- [x] 2.2 A command's and a connector's page of the reference
- [x] 2.3 A link to nothing refused

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 `scripts/docs_site.py`: links, the reference, the menu (design 1, 2, 3)
- [x] 3.2 Getting started, the concepts, and the examples with their tests
- [x] 3.3 `pages.yml`: the documentation with the index, on a push to `main`, each run in its turn (design 4, 5)
- [x] 3.4 `ci.yml`: Checks builds the site; Dependabot watches its lock file
- [x] 3.5 Docs: `AGENTS.md`, `README.md`, `docs/architecture.md`, `docs/requirements.md` (R15.6, D-10)

## 4. Completion

- [x] 4.1 Run the change's scenarios by name: every one passes
- [x] 4.2 Every end-of-change check of the Python column passes for the files the change touches
- [x] 4.3 The review, its findings triaged (one round, by a fresh Claude session of the same model; then, in the takeover, three rounds by Codex)
- [x] 4.4 The owner accepts ADR 0069 (01-Jan-2027)
- [ ] 4.5 Before the merge, the owner turns on GitHub Pages with "GitHub Actions" as its source
