# 0069. The documentation site is built with Zensical, from pages our own script gathers

- Status: accepted (the owner, 01-Jan-2027)
- Date: 2027-01-01
- Decision-makers: the project owner
- Decided in: issue #233 (`openspec/changes/documentation-site`); settles the documentation address of catalogue decision D-10

## Context and Problem Statement

R15.6 asks for a documentation site with a tested reference. The product has no Node toolchain, so the
site's generator should need none. MkDocs with the Material theme was agreed on 28-Dec-2026. On
1-Jan-2027 Material's own build said that its support ends on 5-May-2027, and named Zensical, by the same
team, as its successor.

## Considered Options

- **Zensical:** Python packages alone, MIT, reads MkDocs's settings file. Young: version 0.1.8.
- **MkDocs with Material:** mature, with many plugins. Critical fixes only, until 5-May-2027.
- **Sphinx:** rejected on 28-Dec-2026 as heavier, and built around another markup.

## Decision Outcome

Chosen option: "Zensical" (the owner chose the tool on 1-Jan-2027).

- It is locked in a uv project of its own, `docs/site/`, which the product never installs.
- Its settings stay in MkDocs's format, and `scripts/docs_site.py` does everything a plugin would: it
  gathers the guides, makes the reference from the code and writes the menu.
- The site is `https://feather-tools.github.io/feather-connect/`, published by `pages.yml` with the
  package index (ADR 0062).

### Consequences

- Good, because there is no second move in May.
- Good, because both tools read the same settings, so going back is a small change.
- Good, because a build stops on a broken link, a missing heading or a missing example.
- Bad, because a young tool may change between versions: an upgrade is tried before it is locked.
- Bad, because few MkDocs plugins work with it. The site uses none.
