## 1. Acceptance

- [x] 1.1 approvals: a rule written in words is refused
- [x] 1.2 users-and-access: a role that is none of the three is refused

## 2. The starting schema

- [x] 2.1 `scripts/compare_schemas.py`, with a test for each kind of difference, and CI's step
- [x] 2.2 `20261228T1201Z_starting_schema.sql` in place of the 42 migrations
- [x] 2.3 `scripts/check_migrations.py` lets exactly those 42 go
- [x] 2.4 `fcon db upgrade` and `scripts/worktree_env.py` refuse a database made before it
- [x] 2.5 The engine without `interval_at` and `waits_for_task_id`

## 3. Nothing kept for versions never released

- [x] 3.1 The developer role
- [x] 3.2 Packages built with an earlier flow library
- [x] 3.3 The earlier words of approval rules and modes

## 4. Docs

- [x] 4.1 ADR 0068, convention 15, `CONTRIBUTING.md`, the runbook, the deployment guide, the requirements

## 5. Completion

- [x] 5.1 Local checks, independent review, archive
