## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [ ] 1.1 A rehearsed release (a page object): runs `scripts/release.py` on a small copy of the packages, with GitHub's part played by a folder, and serves the site it makes as GitHub Pages would (pages/release_rehearsal.py)
- [ ] 1.2 An image registry of the scenario's own, holding the run's image under a version, which a scenario can replace (pages/image_registry.py)
- [ ] 1.3 The suite's projects take the scenario's index in place of the published one the new skeleton names, and that index serves an `fcon-server` placeholder (pages/package_index.py, `lock_from_it`); a stand-in for PyPI that records what is asked of it

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 releases: everything at one version; a tag that doesn't match refused; a version released twice refused
- [ ] 2.2 releases: the notes, with what was merged before the tag and not after
- [ ] 2.3 releases: a project stays on 0.1.0; a trial version is passed over
- [ ] 2.4 project-commands: the first lock of a new project; a connector added later
- [ ] 2.5 deployment: started from the release's download alone; another image under the same version is not run (the setup file as released, no image override, the local copies removed first)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [ ] 3.1 `scripts/release.py`: set and check the version everywhere; the released and the held-back packages; the index's pages with SHA-256; the notes from only the changes between two tags, with the image's digest; the setup file (design 1, 2, 3, 6)
- [ ] 3.2 Every released package at 0.1.0rc1, naming each other as design 4 says; its index page's details (description, links); `uv.lock` files
- [ ] 3.3 The skeleton of `fcon new` names the index for every released package and lists `fcon-server` (design 5); a test keeps that list and the script's the same
- [ ] 3.4 A release job on a tag, apart from the draft's: check, image per processor pushed and then smoke-tested, sign and check, release (design 1, 7); each job with only its own rights, every action pinned
- [ ] 3.5 `pages.yml`: the site from every release's wheels, on `main`; the release waits for it, then locks a small project from the published index, trying again while the site is refreshed; a server's fetch of a connector from it
- [ ] 3.6 A dry run of `release.yml`, started by hand: everything but publishing
- [ ] 3.7 Docs: `docs/deploy.md` (from a release, the signature, a cloud host, a server's indexes), `docs/runbook.md` (An upgrade), `docs/architecture.md`, `docs/requirements.md` § 7 (R15.7, R13.16, R13.18, D-10), `AGENTS.md` (the release checklist: raise the version, a trial, the tag; the index's repair)

## 4. Completion

- [ ] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps
- [ ] 4.2 Every end-of-change check of the Python column passes for the files the change touches
- [ ] 4.3 The review (Codex, or another Claude model), at most three rounds, its findings triaged
- [ ] 4.4 Review videos watched by the owner; sync the specs and archive the change as the branch's last commit
- [ ] 4.5 Before the merge, the owner lets only themselves create `v*` tags
- [ ] 4.6 After the merge, the owner: Pages and immutable releases on; the trial `v0.1.0rc1`; the image made public; a pull request that sets 0.1.0; then `v0.1.0`
