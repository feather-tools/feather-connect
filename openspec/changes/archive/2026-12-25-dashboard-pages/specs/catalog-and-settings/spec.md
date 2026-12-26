# Catalog and Settings

## ADDED Requirements

### Requirement: A dataset's and a route's settings are changed on their pages
The system SHALL list, on the page of a dataset and of a route, every setting in force and where it came from, and let an operator change it or go back to the code's, or the product's when the code gives none. A change needs a reason where the environment needs one.

#### Scenario: The tries of the warehouse route changed, then given back

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And an operator is signed in to the dashboard
When the operator changes the tries of the route "warehouse" on its page to "8"
Then the page of the route shows the tries "8" from the operator, with who and when
When the operator gives back the tries of the route "warehouse" on its page
Then the page of the route shows the tries "6", from the product's default
```

#### Scenario: A viewer sees a dataset's settings, and can't change them

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And a viewer is signed in to the dashboard
When the viewer opens the settings of the orders
Then the page of the orders lists their settings, with none to change
And a change of the tries of the orders the viewer sends is refused
```

### Requirement: A change made since the page was read is refused
The system SHALL refuse a change of a dataset or a route sent from a page read before someone else changed the same setting, say so, and show the value in force.

#### Scenario: The second of two operators' tries is refused

```gherkin
Given a dataset of orders, split by shop and by day, delivered to the route "warehouse"
And an operator is signed in to the dashboard
And the operator has the tries of the route "warehouse" open on its page
And another operator has set the tries of the route "warehouse" to "10"
When the operator saves the tries "8"
Then the page of the route says someone else changed the tries since it was read
And the page of the route shows the tries "10" from the operator, with who and when
```
