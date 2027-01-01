# The documentation site

Published at <https://feather-tools.github.io/feather-connect/> by `.github/workflows/pages.yml`, on
each merge to `main` and after each release (issue #233, ADR 0069). To see it on your machine, from
the repository's root:

```sh
uv run scripts/docs_site.py build/docs-site
uv run --project docs/site zensical build --strict --config-file build/docs-site/mkdocs.yml
python -m http.server --directory build/docs-site/site 8000    # then open http://127.0.0.1:8000
```

| What | Where it comes from |
|---|---|
| Getting started and the concepts | Written for the site, in `pages/` here |
| The guides | `docs/`: the deploy guide, the runbook, the command guides, the integration patterns |
| The reference | Made from the code at each build: the command line's help, the API's routes, the connectors' declarations. The connectors', templates' and flow library's own READMEs are part of it |
| The examples | `docs/examples/`. A page includes the file, and `tests/test_docs_examples.py` runs it |

- **A link** is written to the file in this repository, as GitHub follows it. On the site it leads to
  that file's page, or to GitHub when the file isn't on the site. A link to nothing stops the build.
- **A new guide** gets a line in `GUIDES` in `scripts/docs_site.py`, which also puts it in the menu. A
  new connector or template needs nothing.
- **Code in a page** comes from a file in `docs/examples/` that a test runs, never typed into the page.
