# Connections

## MODIFIED Requirements

### Requirement: The Connections pages are an operator's
The system SHALL show the Connections pages only to an operator or a higher role (a developer or an administrator); a viewer who opens one is refused.

#### Scenario: A viewer is refused the Connections page

```gherkin
Given "shop-flows 1.0" has been recorded
And a viewer is signed in to the dashboard
When the viewer opens the Connections page
Then the page is refused
```
