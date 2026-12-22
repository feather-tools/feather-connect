"""Events pushed to the hub (events-and-readiness, design decisions 1 to 4; ADR 0038).

`inbox` keeps each event once, in its key's slice, and makes sure the slice's seal task exists.
Issue 58's receiver and the `fcon data push` command call it; the event seal reads the inbox.
"""
