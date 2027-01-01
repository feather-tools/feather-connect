## Why

Someone who wants to use Feather Connect has to read its repository: guides in one folder, each
connector's page in another, and nothing that leads from "what is this" to a flow that runs. This change
(issue 233, R15.6) publishes one documentation site with a way in, the words the hub uses, the guides for
running it, and a reference for every connector, template, command and API route.

What people get. A developer follows one page from an empty folder to a tested flow, and the code on that
page is code that the product's tests run. An operator finds the guides with a search and a menu. Anyone
looks up a command or a connector and reads what this version does, because the reference is made from the
code each time the site is built.

## What Changes

- **A documentation site** on this repository's GitHub Pages, at
  `https://feather-tools.github.io/feather-connect/`, beside the package index that is there already.
- **Rebuilt on every merge** to `main`, and after a release (owner, 28-Dec-2026).
- **Getting started and the concepts** are new pages. The guides, and the connectors', templates' and flow
  library's pages, are the files the repository has already, kept once.
- **The reference** is made from the code: the command line's help, the API's routes, what each connector
  declares.
- **Examples are files the tests run**, included by the pages (owner, 28-Dec-2026).
- **Built with Zensical** (owner, 1-Jan-2027), in place of MkDocs with Material, agreed on 28-Dec-2026:
  Material's own build now says its support ends on 5-May-2027. ADR 0069.

Not in this change:

- New concept pages on approvals and on write modes. Builds 5 to 11 of #209 and #202 still change both, so
  they follow those builds; #233 stays open for them. Until then the command guides cover approvals.
- A copy of the site for each release (owner, 28-Dec-2026: later).
- The requirements, the process guide and the decision records: links to them lead to GitHub.

How we will know it is broken: a page with a broken link or a missing example fails the pull request's
Checks. A publish that fails is a failed run of "Pages site" on GitHub, and the site published before stays.
Nothing runs in the product, so there is no new log, measure or alert.

## Capabilities

### New Capabilities

- `documentation-site`: what a reader of the published documentation can count on.

### Modified Capabilities

None.

## Impact

- New: `scripts/docs_site.py`, `docs/site/` (the site's settings, its tool and its own pages),
  `docs/examples/`. No product code changes.
- Workflows: `pages.yml` builds the documentation and the package index as one site, on a push to `main`
  too; `ci.yml`'s Checks builds the site.
- A new dependency, Zensical, in a uv project of its own, apart from the product's lock file (ADR 0069).
- Requirements: R15.6 Partial. Docs: `docs/architecture.md` (Releases), `AGENTS.md`, `README.md`.
- The owner, once, before the merge: turn on GitHub Pages with "GitHub Actions" as its source (also asked
  for by #235). Until then the publish step of each merge fails.
- Undoing it: remove the push trigger and the documentation's steps from `pages.yml`. The index stays.
