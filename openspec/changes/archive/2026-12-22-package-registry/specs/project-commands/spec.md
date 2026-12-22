# Project Commands

## MODIFIED Requirements

### Requirement: The package is built with its catalog
The system SHALL check the project, then build one package file holding the package, the catalog of what it declares and the exact versions and hashes of every library it uses, ready to be published; a check that fails builds nothing.

#### Scenario: The package and its catalog are built

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer builds the package
Then the package file of "shop-flows 0.1.0" is built, and its checksum shown
And its catalog lists the flow "shop-flows.orders-sync"
```

#### Scenario: A failing check builds nothing

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has left the key out of the flow's dataset
When the developer builds the package
Then nothing is built
And the check's finding is shown, saying the dataset "orders-sync-records" has no key
```

## ADDED Requirements

### Requirement: A library every server can run
The system SHALL refuse to build a package that uses a library with no ready-made build for Linux on both kinds of processor, naming the library and what to do.

#### Scenario: A library missing one kind of processor is named

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the project uses a library that has no ready-made build for ARM processors
When the developer builds the package
Then nothing is built
And the finding names that library, saying to choose a version that has one
```

### Requirement: The package file can carry its libraries
The system SHALL, when asked, put every library the package uses into its file, for a server that can reach no package index.

#### Scenario: The libraries travel in the file

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer builds the package with its libraries
Then the package file of "shop-flows 0.1.0" carries every library the project uses
```
