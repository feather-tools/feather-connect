## Context

The owner agreed the mockups and the recommended option of every open point on 27-Dec-2026 (issue 198). A
route's rules stay settings, `approval-rule.<name>`, one line each (ADR 0049, decision 5): this change
changes how a line is written and how the page makes one, not what a rule does.

```mermaid
flowchart LR
  box["tick boxes<br/>(one Save)"] -->|"set / clear / off,<br/>one setting each"| settings[("route settings<br/>approval-rule.&lt;name&gt;")]
  maker["rule maker<br/>column, condition, value, what waits"] -->|"Try, then Save:<br/>a line with symbols"| settings
  cli["fcon settings set"] --> settings
  flow["a flow's Approval(rules=...)"] -->|at install| settings
  settings -->|read_rule: symbols,<br/>or the earlier words| gate["the gate"]
  settings -->|"str(rule): symbols"| page["page, command, errors"]
```

## Goals / Non-Goals

**Goals:** an operator ticks the common choices and makes the rest by choosing; one spelling, with symbols,
written and shown everywhere; nothing stored or published breaks.

**Non-Goals:** new kinds of rule; mass deletes as a box (they keep their section); `>=` or `<=`.

## Decisions

### 1. The earlier words are read, never written

`read_rule` reads `price moves over 30%`, `price below 1.00` and `price above 9999` as well as the
symbols, to the same rule; `str(rule)` writes only symbols, and the list of what a rule is says only
symbols. A stored line keeps its bytes until it is saved again, when the settings service stores its
canonical spelling, as it does for every setting. *Rejected:* a migration that rewrites stored lines
(convention 15 lets a migration only add, and an installed older package would bring its words back);
dropping the words later (every package published before then would stop installing).

### 2. A box is a view over the route's rules, not a setting of its own

A box is ticked when a rule of its kind (`any delete`, `any new`, `any update`, `flow code`) holds now,
whatever its name. Saving changes as few settings as it can: ticking turns back on a flow's rule of that
kind that an operator switched off, or else sets the rule named after the box (`any-delete`); unticking
clears an operator's value whose flow value holds nothing, and sets `off` where the flow's own would hold.
So unticking an operator's choice goes back to the flow's own, Reset keeps working, and the flow's rules
keep their names. *Rejected:* boxes as separate settings, which would store one meaning twice.

One Save writes each changed box as its own setting change, at the version the page read, through the
same service as every other form: each is audited, and a refused one stops the rest and is told of, with
the ones before it saved. *Rejected:* one transaction for all boxes, which the settings service does not
offer and the few boxes do not need.

### 3. The page names a rule it makes

From the column and condition: `price-change`, `price-below`, `price-above`, `unit-changes`, with `-2` and
up while the name is taken. *Rejected:* a typed name, which is the typing the owner wants gone.

### 4. The columns are the fields sent in the last 7 days

The page already reads those changes to count what a rule would have held; their field names are the
choices, sorted. With none sent, or on a dataset whose fields the person may not see, a text field takes
the column's name. *Rejected:* the dataset's declared fields, which many datasets lack.

## Threats

The form's column, condition and value are outside input. The condition is one of a fixed list, else 400.
The column and value are joined into a line that `read_rule` must read back to the same rule, at most 300
characters, else the page refuses it. The new patterns use possessive runs, as the old ones do, so a long
line is tried from one place. Who may change a setting, the reason in a protected environment, CSRF and
the audit are the settings service's, unchanged. A column's name is not personal data; values are never
shown on this page.

## Risks / Trade-offs

- A field whose name ends in ` change` can't take a limit rule, and one holding `<` or `>` can't be named:
  rare, and listed under "Deliberately not handled".
- Undo: no data changes. The previous version reads every line this one writes only if it knows the
  symbols, so a downgrade after an operator saves a rule would refuse that rule; the release notes say so.
