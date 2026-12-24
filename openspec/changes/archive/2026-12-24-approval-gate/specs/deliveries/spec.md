# Deliveries

## REMOVED Requirements

### Requirement: Approval holds a delivery for a person
**Reason**: What waits for approval, and what a decision does, now has a specification of its own.
**Migration**: See `approvals`, "Every delivery waits". A route already set to need approval still holds every delivery; each hold now appears when the delivery is first tried, with its changes to look at.
