# api-to-warehouse-template Specification

## Purpose
The *API to warehouse* template is a complete flow a developer copies into a project of their own
and then changes freely. It reads a list from a JSON web API, a page at a time and by what changed
since the last read, and keeps a copy of each record in a warehouse: a DuckDB file, or a MotherDuck
database. The flow runs every 15 minutes; that is the code's default, and an operator can change
it. The copy comes with example settings for the simulated ERP 1, whose materials it reads, the
statements that make the warehouse's table, simulated records for its tests, and a step-by-step
guide. The examples use Masala tea, the material "TEA-001". Covers R1.7 and R13.11 for this
template.

## Requirements

### Requirement: API to warehouse
The system SHALL copy each record the API gives into the warehouse, from a project started from the template.

#### Scenario: Masala tea reaches the warehouse

```gherkin
Given the developer has started a project from the template "api-to-warehouse" in an empty folder named "materials-warehouse"
And the project keeps the example settings it came with, pointing at ERP 1 and at the warehouse it has made
When the developer runs the flow "materials-to-warehouse"
Then the warehouse holds 5 materials, "TEA-001" "Masala tea" among them
```
