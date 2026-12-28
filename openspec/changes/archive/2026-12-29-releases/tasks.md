## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A rehearsed release (a page object): runs `scripts/release.py` on a small copy of the packages, with GitHub's part played by a folder, and serves the site it makes as GitHub Pages would (pages/release_rehearsal.py)
- [x] 1.2 An image registry of the scenario's own, holding the run's image under a version, which a scenario can replace (pages/image_registry.py)
- [x] 1.3 The suite's projects take the scenario's index in place of the published one the new skeleton names, and that index serves an `fcon-server` placeholder (pages/package_index.py, `lock_from_it`); a stand-in for PyPI that records what is asked of it

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 releases: everything at one version; a tag that doesn't match refused; a version released twice refused
- [x] 2.2 releases: the notes, with what was merged before the tag and not after
- [x] 2.3 releases: a project stays on 0.1.0; a trial version is passed over
- [x] 2.4 project-commands: the first lock of a new project; a connector added later
- [x] 2.5 deployment: started from the release's download alone; another image under the same version is not run (the setup file as released, no image override, the local copies removed first)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 `scripts/release.py`: set and check the version everywhere; the released and the held-back packages; the index's pages with SHA-256; the notes from only the changes between two tags, with the image's digest; the setup file (design 1, 2, 3, 6)
- [x] 3.2 Every released package at 0.1.0rc1, naming each other as design 4 says; its index page's details (description, links); `uv.lock` files
- [x] 3.3 The skeleton of `fcon new` names the index for every released package and lists `fcon-server` (design 5); a test keeps that list and the script's the same
- [x] 3.4 `publish.yml` on a tag, apart from the draft's `release.yml`: check, image per processor pushed and then smoke-tested, sign and check, release (design 1, 7); each job with only its own rights, every action pinned
- [x] 3.5 `pages.yml`: the site from every release's wheels, on `main`; the release waits for it, then locks a small project from the published index, trying again while the site is refreshed; a server's fetch of a connector from it
- [x] 3.6 A dry run of `publish.yml`, started by hand: everything but publishing
- [x] 3.7 Docs: `docs/deploy.md` (from a release, the signature, a cloud host, a server's indexes), `docs/runbook.md` (An upgrade), `docs/architecture.md`, `docs/requirements.md` § 7 (R15.7, R13.16, D-10), `AGENTS.md` (the release checklist: raise the version, a trial, the tag; the index's repair)

## 4. Completion

- [x] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps
- [x] 4.2 Every end-of-change check of the Python column passes for the files the change touches
- [x] 4.3 The review (Codex, or another Claude model), at most three rounds, its findings triaged (one round, by a fresh Claude session of the same model: Codex and the other model were not available)
- [x] 4.4 Review videos watched by the owner; sync the specs and archive the change as the branch's last commit
- [ ] 4.5 Before the merge, the owner lets only themselves create `v*` tags
- [ ] 4.6 After the merge, the owner: Pages and immutable releases on; the trial `v0.1.0rc1`; the image made public; a pull request that sets 0.1.0; then `v0.1.0`
