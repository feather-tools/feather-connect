## 1. The first load and the report

- [x] 1.1 `durability_hub.Hub` opens what the load tests' hub differs in; the durability run stays as it is
- [x] 1.2 `load_hub.py`: one server, one worker, and a package that makes its own records
- [x] 1.3 `load_report.py`: the targets, the last runs, a known miss, the report as text and JSON
- [x] 1.4 `load_run.py`: the first load, three times

## 2. The other numbers

- [x] 2.1 The webhook: the arrival and the answer, with a destination that answers and one that does not
- [x] 2.2 The day's records on two machines of a fixed size
- [x] 2.3 The cost of an approval rule on 100,000 records

## 3. The workflow

- [x] 3.1 `load.yml`: weekly and by hand, compared with the last runs on `main`
- [x] 3.2 A full run on GitHub's runner (two: on a Xeon 6975P-C and an EPYC 9V74)
- [x] 3.3 With #285's fix taken out of a scratch copy, the first load fails the run (its seal never ended: exit code 2)

## 4. Completion

- [x] 4.1 `docs/requirements.md`, `docs/runbook.md`, the release checklist
- [x] 4.2 Static checks, coverage of the new files, `openspec validate`
- [x] 4.3 Review, at most three rounds (two, by a fresh session of the same model: another was not available)
