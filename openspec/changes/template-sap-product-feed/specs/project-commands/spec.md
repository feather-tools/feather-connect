# Project Commands

## ADDED Requirements

### Requirement: Start a project from a template
The system SHALL copy a template, a complete project ready to change, into an empty folder as the developer's own package, named after the folder, whose tests and check pass at once. A later version of the template never changes the copy.

#### Scenario: A project started from a template passes its tests at once

```gherkin
Given an empty folder named "shop-feed"
When the developer starts a project from the template "sap-product-feed" in it
Then the project's tests pass
```

#### Scenario: The copy is the developer's own package

```gherkin
Given the developer has started a project from the template "sap-product-feed" in an empty folder named "shop-feed"
When the developer checks the project
Then the check passes, listing the flows "products-feed" and "prices-feed" of the package "shop-feed"
```

### Requirement: An unknown template is named, with the templates there are
The system SHALL refuse a template it does not have, name the templates it has, and write nothing.

#### Scenario: A misspelt template is named

```gherkin
Given an empty folder named "shop-feed"
When the developer starts a project from the template "sap-products" in it
Then the command says there is no template "sap-products", and lists "sap-product-feed"
And the folder is left empty
```
