# webhook-to-api-template Specification

## Purpose
The *webhook to API* template is a complete flow a developer copies into a project of their own
and then changes freely. A system tells the hub that a record changed by a webhook: a call the
system makes to the hub's address, signed with a secret the two share, so the hub takes no word
from anyone else. The webhook only names the record; the hub fetches the record itself from the
system's JSON web API and writes it to a second API. The copy comes with example settings for the
simulated ERP 1, whose materials it fetches, and POS 1, which it sets them at as items, simulated
records for its tests, and a step-by-step guide that shows how to sign and send a webhook. The
examples use Masala tea, the material "TEA-001". Covers R1.7 and R13.11 for this template.

## Requirements

### Requirement: Webhook to API
The system SHALL fetch each record a signed webhook names and write it to the second API, from a project started from the template and run on the hub.

#### Scenario: Masala tea renamed in the ERP reaches the till

```gherkin
Given the developer has started a project from the template "webhook-to-api" in an empty folder named "materials-webhook"
And the project runs on the hub, with the example settings it came with, pointing at ERP 1 and POS 1, and its webhook's secret set
And the user has renamed "TEA-001" to "Masala chai" in ERP 1
When a webhook signed with the secret names "TEA-001"
Then POS 1 was sent the item "TEA-001" "Masala chai"
```
