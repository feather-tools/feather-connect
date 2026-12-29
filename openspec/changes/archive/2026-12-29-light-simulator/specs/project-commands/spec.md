# Project Commands

## MODIFIED Requirements

### Requirement: Start a project from a template
The system SHALL copy a template, a complete project ready to change, into an empty folder, so that its tests pass at once.

#### Scenario: A project started from a template passes its tests at once

```gherkin
Given an empty folder named "shop-feed"
When the developer starts a project from the template "erp-materials-to-pos" in it
Then the project's tests pass
```

### Requirement: A project started from a template is the developer's own
The system SHALL make the copy the developer's own package, named after its folder and no longer tied to the template, so a later version of the template never changes it.

#### Scenario: The copy's flows carry the folder's name

```gherkin
Given the developer has started a project from the template "erp-materials-to-pos" in an empty folder named "shop-feed"
When the developer checks the project
Then the check passes, listing the flows "materials-feed" and "prices-feed" of the package "shop-feed"
```

### Requirement: An unknown template is named, with the templates there are
The system SHALL refuse a template it does not have, name the templates it has, and write nothing.

#### Scenario: A misspelt template is named

```gherkin
Given an empty folder named "shop-feed"
When the developer starts a project from the template "erp-materials" in it
Then the command says there is no template "erp-materials", and lists "erp-materials-to-pos" and "pos-sales-posting"
And the folder is left empty
```

### Requirement: A template never writes over a project
The system SHALL refuse to start a project from a template in a folder that already holds one, and write nothing.

#### Scenario: A folder with a project is left as it was

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-feed"
When the developer starts a project from the template "erp-materials-to-pos" in it
Then the command says the folder already holds the project "shop-feed"
And the folder's files are as they were
```
