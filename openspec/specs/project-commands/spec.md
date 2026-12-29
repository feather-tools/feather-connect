# Project Commands

## Purpose
A developer works on a project, a folder holding one package of flows and connectors, from the
command line, on their own machine and without the server: they start a new flow or a new
connector, check the project, run a flow once, run the project's tests, and build the package.
The project's settings live in the project; the developer's own settings and secrets live in a
local settings file that stays on their machine. Every problem a command finds is a finding: how
serious it is (an error, a warning, or a note), what kind it is, where it is, what is wrong and
how to fix it. Only errors fail a command. Every answer can also be read by a program, such as CI
or an AI agent. The catalog is the list of flows, datasets and routes a package version declares,
which the product records when the package is installed; the connector kit is a set of ready-made
checks that a connector is safe after a crash. Covers R1.3, R1.5 and R1.10.

## Requirements

### Requirement: Start a new flow
The system SHALL add a new flow to a project, with its code, its settings and its tests, which pass and run at once; in a folder with no project it makes the project first, named after the folder.

#### Scenario: A new flow passes its tests at once

```gherkin
Given an empty folder named "shop-flows"
When the developer starts the flow "orders-sync" in it
Then the project's tests pass
```

#### Scenario: A new flow runs at once

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer runs the flow "orders-sync"
Then the run reads 3 sample records, all 3 new
And its destination receives all 3
```

### Requirement: The local settings stay out of git
The system SHALL keep the developer's local settings file, which may hold secrets, out of the project's git repository.

#### Scenario: Git ignores the local settings

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows", kept in git
When the developer writes a secret's value into the local settings file
Then git ignores the local settings file
```

### Requirement: Start a new connector
The system SHALL add a new connector to a project, with its settings and tests that pass the connector kit's checks at once.

#### Scenario: A new connector passes the connector kit's checks

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer starts the connector "crm"
Then the project's tests pass, the connector kit's checks of "crm" among them
```

### Requirement: A project is checked without running it
The system SHALL check a project's flows, datasets, routes and settings without running a flow, connecting anywhere or reading a secret, and say when nothing is wrong.

#### Scenario: A new project has nothing wrong

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer checks the project
Then the check passes with no finding
And it lists the flow "orders-sync"
```

### Requirement: A check lists every problem at once, each with where it is and how to fix it
The system SHALL fail the check when it finds a mistake, and list every problem it finds in one answer, each saying what is wrong, where it is, and how to fix it.

#### Scenario: A module that is not installed is named

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the flow imports the module "shop_api_client", which is not installed
When the developer checks the project
Then the check fails, saying the module "shop_api_client" is missing
And it says to install the package that gives it
```

#### Scenario: Two problems are both listed

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the flow imports the module "shop_api_client", which is not installed
And the project's settings no longer say which contract of the flow library the package is written for
When the developer checks the project
Then the check fails with 2 errors
And it says the module "shop_api_client" is missing
And it says to state the contract the package is written for
```

### Requirement: A secret's value in the project's settings fails the check
The system SHALL fail the check when the project's settings, which are kept in git, hold a secret's value, and say to keep it in the local settings file, without showing the value.

#### Scenario: A secret written in the project's settings is refused

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the project's settings hold the value of the secret "crm_token"
When the developer checks the project
Then the check fails, saying a secret's value never goes in the project's settings, but in the local settings file
And the answer does not show the secret's value
```

### Requirement: A warning does not fail the check
The system SHALL report what is worth knowing as a warning, and pass the check when it finds only warnings.

#### Scenario: A read by change stamp cannot see deletes

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the flow's dataset finds its changes by "updated_at"
When the developer checks the project
Then the check passes with 1 warning
And it warns that a read by "updated_at" cannot see a record deleted at the source
```

### Requirement: A program can read every answer
The system SHALL give every project command's answer, when asked, as one JSON object of a documented form that later versions keep, and end each command with an exit code that says whether it was fine, found failing problems, or was used wrongly.

#### Scenario: The program reads the finding and the exit code

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has left the key out of the flow's dataset
When a program checks the project
Then the answer lists one finding, an error of the kind "dataset-without-key" at "dataset orders-sync-records", with what is wrong and how to fix it
And the exit code says the check found failing problems
```

#### Scenario: A warning leaves the exit code fine

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the flow's dataset finds its changes by "updated_at"
When a program checks the project
Then the answer lists one finding, a warning of the kind "cursor-misses-deletes"
And the exit code says the command was fine
```

#### Scenario: A flow the project does not have is a command used wrongly

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When a program runs the flow "returns-sync"
Then the answer says the project has no flow "returns-sync", and lists "orders-sync"
And the exit code says the command was used wrongly
```

### Requirement: A run shows what each destination received and what was set aside
The system SHALL run a flow once on the developer's machine and show what each destination received, what was set aside with its reason, and what waits for approval.

#### Scenario: A refused record is shown set aside

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows", its destination refusing record 2, because "the name is too long"
When the developer runs the flow "orders-sync"
Then its destination receives 2 of the 3
And the run shows record 2 set aside, because "the name is too long"
```

### Requirement: A run uses the developer's local settings
The system SHALL run a flow with the project's settings and the developer's local settings and secrets.

#### Scenario: The local settings give the destination its secret

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows", its destination needing the secret "crm_token"
And the developer's local settings give "crm_token" a value
When the developer runs the flow "orders-sync"
Then its destination receives all 3
```

#### Scenario: A secret with no value stops the run

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows", its destination needing the secret "crm_token"
When the developer runs the flow "orders-sync"
Then the run fails, saying the secret "crm_token" has no value
And it says to set it in the local settings file
```

### Requirement: The project's tests are run in one command
The system SHALL run the project's tests and name each test that fails.

#### Scenario: A failing test is named

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has written a test "test_orders_have_a_total" that fails
When a program runs the project's tests
Then the answer says 1 test failed, naming "test_orders_have_a_total"
And the exit code says the tests found failing problems
```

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

### Requirement: The check warns when a transform changed without a new version
The system SHALL warn when a dataset's transform does something different from the last built package's while its transform version, the number its author raises to have stored records made again, is the same. A change to comments or layout alone is not a change.

#### Scenario: A changed transform with the same version is named

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has built the package once
And the developer has changed what the dataset's transform does, without changing its transform version
When the developer checks the project
Then the check passes with 1 warning
And it warns that the transform changed but its transform version did not, so stored records are not made again
```

#### Scenario: A new transform version silences the warning

```gherkin
Given the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
And the developer has built the package once
And the developer has changed what the dataset's transform does, and raised its transform version
When the developer checks the project
Then the check passes with no warning about the transform
```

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

### Requirement: The check warns of a full read that can't delete
The system SHALL warn, without failing the check, of a dataset polled in full, not pushed, whose source can't fetch one record by its key, and say what to add. A pushed dataset compared on a schedule without such a fetch fails the check instead.

#### Scenario: The orders' source can only be read in full

```gherkin
Given a project whose orders are polled in full from a source that can't fetch an order by its key
When the developer checks the project
Then the check passes with a warning that orders deleted at the source are kept, and to add a fetch by key to the source
```

### Requirement: A new project finds the product's packages
A new project SHALL get each of the product's packages from the product's package index (the address that lists every release's packages) and never from anywhere else, with nothing for the developer to set up.

#### Scenario: The first lock of a new project

```gherkin
Given version "0.1.0" of the product is released
When the developer starts the flow "orders-sync" in an empty folder named "shop-flows"
And locks the project's libraries, fixing the exact version of each
Then the flow library and the command line come from the product's package index, at version "0.1.0"
And the public package index was asked for none of the product's packages
```

#### Scenario: A connector added later

```gherkin
Given version "0.1.0" of the product is released
And the developer has started the flow "orders-sync" in an empty folder named "shop-flows"
When the developer adds the Postgres connector to the project
Then it comes from the product's package index, at version "0.1.0"
```
