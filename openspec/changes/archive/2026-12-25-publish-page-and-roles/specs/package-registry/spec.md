# package-registry

## ADDED Requirements

### Requirement: Publish a package file on the dashboard
The system SHALL let an operator or anyone above publish a built package file from the dashboard, behind the same checks and limits as the command, and refuse anyone else.

#### Scenario: The file a developer handed over is published

```gherkin
Given the developer has built "shop-flows 1.3", which uses the library "tidy-dates 2.1", carrying its libraries
And an operator is signed in to the dashboard of "staging"
When the operator publishes the file on the packages page
Then the page of "shop-flows" says "1.3" is published, and offers to install it
And "staging" keeps "shop-flows 1.3" with its checksum
```

#### Scenario: Publishing works with scripts off

```gherkin
Given the user has switched scripts off in the browser
And the developer has built "shop-flows 1.3", which uses the library "tidy-dates 2.1", carrying its libraries
And an operator is signed in to the dashboard of "staging"
When the operator publishes the file on the packages page
Then the page of "shop-flows" says "1.3" is published, and offers to install it
```

#### Scenario: The same file again is published once

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And an operator is signed in to the dashboard of "staging"
When the operator publishes the file on the packages page
Then the page of "shop-flows" says "1.3" was already published
```

#### Scenario: A file that is no package is refused

```gherkin
Given an operator is signed in to the dashboard of "staging"
When the operator publishes a file that is no package on the packages page
Then the packages page says the file is not a package file, and to build it again
And "staging" keeps no version
```

#### Scenario: A viewer cannot publish

```gherkin
Given a viewer is signed in to the dashboard of "staging"
When the viewer sends a package file to the packages page
Then the viewer is refused
And "staging" keeps no version
```

### Requirement: Install right after publishing
The system SHALL, when asked, install a version as soon as it is published from the dashboard, and keep it published, saying why, when the install is refused.

#### Scenario: Published and installed in one step

```gherkin
Given the developer has built "shop-flows 1.3", which uses the library "tidy-dates 2.1", carrying its libraries
And a worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
When the operator publishes the file on the packages page, asking to install it now
Then the page then shows "shop-flows 1.3" as installed, without the operator doing anything more
```

#### Scenario: A version that can't be installed stays published

```gherkin
Given the developer has built "shop-flows 1.3", whose code fails when it is imported, carrying its libraries
And a worker is running for "staging"
And an operator is signed in to the dashboard of "staging"
When the operator publishes the file on the packages page, asking to install it now
Then the page of "shop-flows" says why "1.3" was not installed, and offers to install it again
And "staging" keeps "shop-flows 1.3"
```
