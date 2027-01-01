# 0059. Approval rules are written with symbols, and the earlier words are still read

- Status: accepted (the owner's merge word, 27-Dec-2026: "once done merge those prs"); amended by
  [0068](0068-one-starting-schema.md) (the earlier words are no longer read)
- Date: 2026-12-27
- Decision-makers: the project owner
- Decided in: issue #198 (`openspec/changes/approval-ticks`)

## Context and Problem Statement

A route's approval rule is one line of text, the same in a flow's code, in the operator's setting and
on the page (ADR 0049). It was written in words: `price moves over 30%`, `price below 1.00`,
`price above 9999`. The owner wants rules chosen on the page and written with symbols, one way
everywhere (26-Dec-2026). Lines in words are already stored as operators' settings and in published
packages' code. How is a rule written, and what happens to the lines already written?

## Considered Options

- Symbols written everywhere; the earlier words still read, to the same rule.
- Symbols, and a migration that rewrites the stored lines.
- Symbols only, the words refused from a later release.

## Decision Outcome

Chosen option: "symbols written everywhere; the earlier words still read". A rule is written
`price < 1.00`, `price > 9999`, `price change > 30%` or `price change > 5.00`; `unit changes`,
`any new`, `any update`, `any delete`, `flow code`, `off` and `, hold group` or `, hold delivery` stay
as they were. `read_rule` reads both spellings to the same rule; everything the product writes or shows
uses the symbols. This is how the approval modes already treat `always` and `per-record`.

### Consequences

- Good, because nothing stored or published breaks, and no migration runs.
- Good, because a person only ever sees one spelling: a line in words is shown with symbols, and
  stored with them the next time it is saved.
- Bad, because the reader keeps three patterns for the words, pinned by tests, for as long as packages
  written with them may be installed.
- Bad, because an earlier version of the product can't read a rule saved with symbols, so going back a
  version after one is saved refuses that rule until it is set again.

## More Information

The migration was rejected: convention 15 lets a migration only add, and the next install of an older
package would bring its words back. Refusing the words later was rejected: every package published
before then would stop installing until its code changed. A field whose name ends in ` change` can't
take a limit rule, since `price change > 5` always means a move.
