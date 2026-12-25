# package-registry Specification

## Purpose
A team's flows reach a server as a *package version*: one file that the team builds in its own
repository, such as "shop-flows 1.3". The file holds the package, its *description* (its name,
version and summary), and its *lock*: the exact version of every library the package uses, with
each one's *hash*, a fingerprint that changes if a single byte does. The file's own fingerprint
is its *checksum*. *Publishing* sends the file to an environment's server, from the command line or on
the dashboard, which keeps it in its
*registry* together with every library the lock names, so what is installed later is exactly what
was tested. The libraries come from the environment's *package indexes*, the places libraries are
downloaded from (PyPI unless an administrator lists others), or from the file itself when it was
built to carry them. Publishing never runs or unpacks the package's code: the server reads only
its description and lock. Publishing only keeps a version; installing and switching it on come
later, and until then the catalog keeps its own record of the versions it was given. Covers R2.1,
R2.2, R2.11 (in part), R2.12 (in part), R2.14 and R2.16 (in part).

## Requirements

### Requirement: A published version is kept with its libraries
The system SHALL keep a published package version and every library its lock pins, each checked against the hash the lock gives, so nothing but the tested code can be installed from it.

#### Scenario: A version and its library are kept

```gherkin
Given the developer has built "shop-flows 1.3", which uses the library "tidy-dates 2.1"
When the developer publishes it to "staging"
Then "staging" keeps "shop-flows 1.3" with its checksum
And it keeps "tidy-dates 2.1" for it
```

#### Scenario: A library that doesn't match its hash is refused

```gherkin
Given the developer has built "shop-flows 1.3", which uses the library "tidy-dates 2.1"
And the package index of "staging" serves "tidy-dates 2.1" with different contents
When the developer publishes it to "staging"
Then the publish fails, saying "tidy-dates 2.1" does not match the hash its lock gives
And "staging" does not keep "shop-flows 1.3"
```

### Requirement: Libraries come only from the environment's package indexes
The system SHALL fetch a package's libraries only from the package indexes listed for the environment, whatever addresses the package's own files name.

#### Scenario: The team's own index serves the library

```gherkin
Given an administrator has listed only the team's own package index for "staging"
And the developer has built "shop-flows 1.3", whose lock says to fetch "tidy-dates 2.1" from another address
When the developer publishes it to "staging"
Then "staging" keeps "tidy-dates 2.1", fetched from the team's own index
And nothing was fetched from the other address
```

### Requirement: A file that carries its libraries needs no index
The system SHALL publish a package version whose file carries its libraries without reaching any package index, behind the same hash checks.

#### Scenario: A server with no index publishes a bundled file

```gherkin
Given "staging" can reach no package index
And the developer has built "shop-flows 1.3", which uses the library "tidy-dates 2.1", carrying its libraries
When the developer publishes it to "staging"
Then "staging" keeps "shop-flows 1.3" and "tidy-dates 2.1"
```

#### Scenario: Without its libraries the file needs an index

```gherkin
Given "staging" can reach no package index
And the developer has built "shop-flows 1.3" without its libraries
When the developer publishes it to "staging"
Then the publish fails, saying the package index could not be reached and to build the file with its libraries
```

### Requirement: A refused file names the check it failed
The system SHALL check a file's size, checksum, description, flow library version and lock before keeping it, and name the check that failed, what is wrong and how to fix it.

#### Scenario: A file for a newer flow library is refused

```gherkin
Given the developer has built "shop-flows 1.3" with a flow library newer than "staging" supports
When the developer publishes it to "staging"
Then the publish fails, saying the flow library's version is not supported by "staging" and to upgrade the server or build with an older flow library
```

### Requirement: A version number is never reused
The system SHALL refuse a different file under a version number already published, and treat the same file published again as already done.

#### Scenario: Another file under the same number is refused

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
And the developer has changed the flow and built it again as "shop-flows 1.3"
When the developer publishes it to "staging"
Then the publish fails, saying "shop-flows 1.3" is already published with another checksum and to raise the version
```

#### Scenario: The same file again is already published

```gherkin
Given the developer has published "shop-flows 1.3" to "staging"
When the developer publishes the same file to "staging" again
Then the answer says "shop-flows 1.3" is already published
```

### Requirement: A broken upload leaves nothing behind
The system SHALL keep nothing usable from an upload that did not finish, remove it after a day, and let the same file be published again.

#### Scenario: A cut-off upload can simply be repeated

```gherkin
Given the developer's upload of "shop-flows 1.3" to "staging" was cut off halfway
When the developer publishes it to "staging" again
Then "staging" keeps "shop-flows 1.3"
```

#### Scenario: An unfinished upload is removed after a day

```gherkin
Given the developer's upload of "shop-flows 1.3" to "staging" was cut off halfway
When a day has passed
Then "staging" holds nothing of that upload
```

### Requirement: Publishing has limits
The system SHALL refuse a publish that would go over the file size cap, the registry's quota or the token's publish rate, naming the limit and who can raise it.

#### Scenario: A token's twenty-first publish in an hour is refused

```gherkin
Given the publishing token "ci-publish" for "staging" has published 20 versions in the last hour
When the developer publishes "shop-flows 1.3" to "staging" with that token
Then the publish fails, saying the token may publish 20 versions an hour
```

#### Scenario: A full registry refuses a new version

```gherkin
Given the registry of "staging" holds as much as its quota allows
When the developer publishes "shop-flows 1.3" to "staging"
Then the publish fails, saying the registry's quota is used up and an administrator can raise it
```

### Requirement: Publishing needs an operator
The system SHALL let an operator or anyone above, or a token that may only publish, publish a version, and refuse a viewer, saying publishing needs an operator.

#### Scenario: A viewer's token cannot publish

```gherkin
Given the developer has a viewer's token for "staging"
When the developer publishes "shop-flows 1.3" to "staging" with that token
Then the publish fails, saying publishing needs an operator
```

### Requirement: Every publish is recorded
The system SHALL record every publish in the audit log, with the version, its checksum and who published it.

#### Scenario: The audit log names the publishing token

```gherkin
Given the developer has the publishing token "ci-publish" for "staging"
When the developer publishes "shop-flows 1.3" to "staging" with that token
Then the audit log records the publish of "shop-flows 1.3" with its checksum and the token "ci-publish"
```

### Requirement: Publishing needs no reason
The system SHALL publish to a protected environment without a reason, since a published version changes nothing that runs.

#### Scenario: CI publishes to "production" without a reason

```gherkin
Given the developer has the publishing token "ci-publish" for the protected environment "production"
When the developer publishes "shop-flows 1.3" to "production" with that token, giving no reason
Then "production" keeps "shop-flows 1.3"
```

### Requirement: An index's password stays secret
The system SHALL keep the password an administrator gives for a package index as a secret that is never shown again.

#### Scenario: An index's password shows only as set

```gherkin
Given an administrator has listed the team's own package index for "staging" with a password
When the administrator looks at the package indexes of "staging"
Then the team's own index is listed with its password shown as set
```

### Requirement: The registry's indexes and limits on a page
The system SHALL let an administrator list, add and remove the package indexes, and set how much space packages may take and how often a token may publish.

#### Scenario: The team's own index added, then removed

```gherkin
Given the user is signed in as "ann", an administrator
When the user adds the team's own package index on the registry page, with a password
Then the registry page lists the index
When the user removes the index, after being told that libraries then come from the public index
Then the registry page no longer lists the index
```

#### Scenario: An address that holds a password is refused

```gherkin
Given the user is signed in as "ann", an administrator
When the user adds a package index whose address holds a password
Then the user is told to give the password in its own field
And the password is nowhere on the page
```

#### Scenario: Publishing more often allowed

```gherkin
Given the user is signed in as "ann", an administrator
When the user sets the registry to 30 publishes an hour
Then the registry page shows 30 publishes an hour
```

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
