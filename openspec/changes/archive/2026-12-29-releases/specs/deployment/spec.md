# Deployment

## ADDED Requirements

### Requirement: Starts from a release's download
The standard setup SHALL start from the one file a release offers for it, with no copy of the source code and nothing to build.

#### Scenario: Release 0.1.0 on a machine without the source code

```gherkin
Given a machine with only the setup file of version "0.1.0", and a new, empty Postgres 18 database
When the operator fills in the settings and starts the setup
Then the product answers that it is ready to take work, with no upgrade run by hand
```

### Requirement: A release's setup runs only its own image
The setup of a release SHALL run that release's image and no other, even if another image is later put under the same version.

#### Scenario: Another image under the same version is not run

```gherkin
Given a machine with only the setup file of version "0.1.0", and a new, empty Postgres 18 database
And another image was put in the image registry (the place images are fetched from) as "0.1.0"
When the operator fills in the settings and starts the setup
Then the product, its worker and its database upgrade run the image that version "0.1.0" was released with
```
