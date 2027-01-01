## Context

The repository's Pages site is published whole by one workflow (ADR 0062), which today holds only the
package index. The guides live in `docs/` and in each package's README, and link to each other as files,
so they read well on GitHub. Design agreed on issue #233 (28-Dec-2026): a Python site generator, GitHub
Pages on every merge, examples as files the tests run. The tool changed on 1-Jan-2027 (ADR 0069).

## Goals / Non-Goals

**Goals:** one place for each text; a reference that can't fall behind the code; a build that stops on a
broken link; no change to the product or its lock file.

**Non-Goals:** a site per release; documentation pages inside the product.

## Decisions

1. **A script gathers the site's source; the tool only renders it.** `scripts/docs_site.py` copies the
   guides and READMEs, makes the reference, moves the links and writes the menu. The alternative, the
   tool's own plugins, ties the site to one tool: Zensical runs none of MkDocs's page-making plugins.
   With a script, changing the tool changes one settings file.
2. **Guides keep their links as files.** A link to a file leads to its page on the site, or to GitHub when
   it has none. The alternative, links written for the site, would break the same guides on GitHub.
3. **The reference is made from what the code declares already:** the command line's parser, the API's
   routes, each connector's package object. The alternative, pages written by hand, falls behind. What a
   request's body holds is not declared in the code, so it stays in the server commands' guide.
4. **The index and the documentation are one upload.** Publishing replaces the whole site, so a run that
   left one out would take it away. The documentation is built first and the index is written into it.
   With no published release there is no index, and the run says so. With a release, a
   download that fails, or no wheel at all, stops the run, as before.
5. **Every run of `pages.yml` waits its turn.** A release waits for its own run. GitHub replaces a waiting
   run by a newer one unless told otherwise, so a merge during a release would have cancelled the
   release's run. `queue: max` keeps them all, in order.

```mermaid
flowchart LR
  guides["docs/ and READMEs"] --> script["scripts/docs_site.py"]
  code["What the code declares"] --> script
  own["docs/site/pages/"] --> script
  script --> zensical["Zensical"] --> site["GitHub Pages"]
  examples["docs/examples/, run by the tests"] --> zensical
  wheels["Wheels of every release"] --> index["scripts/release.py index"] --> site
```

## Risks / Trade-offs

- **Zensical is young (0.1).** Its version is locked, and the settings are MkDocs's own format, which
  MkDocs with Material also reads.
- **The site follows `main`, not the release a reader runs.** The home page says so.
- **`scripts/docs_site.py` reads two private names**, argparse's subcommands and the command line's
  parser; its tests fail when either changes.
