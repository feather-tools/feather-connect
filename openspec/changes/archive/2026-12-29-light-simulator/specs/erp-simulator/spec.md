# ERP Simulator

## ADDED Requirements

### Requirement: Only the materials or prices changed since a time
The system SHALL serve only the materials, or the prices, changed since a time a program gives.

#### Scenario: Only Masala tea's new price is read

```gherkin
Given a program has signed in to ERP 1 and has noted the time
And the user has then changed the price of "TEA-001" to 135.00 on the control page
When the program reads the prices changed since the noted time
Then it gets "TEA-001" at 135.00 rupees alone
```

### Requirement: A program signs in with its client details
The system SHALL give a program that sends a client id and secret to ERP 1's token address an access token lasting an hour, and SHALL turn away a call made without a current one.

#### Scenario: No Masala tea without signing in

```gherkin
Given the simulator is running with ERP 1
When a program reads the materials of ERP 1 without signing in
Then it is told it must sign in, and does not get "TEA-001"
```

#### Scenario: Masala tea with an access token

```gherkin
Given the simulator is running with ERP 1
When a program signs in with its client details and reads the materials of ERP 1
Then it gets 5 materials, among them "TEA-001" "Masala tea"
```

### Requirement: Materials and their prices, a page at a time
The system SHALL serve its materials and their prices, one current price per material, a page at a time of the size a program asks, each page saying whether more follow.

#### Scenario: The 5 prices come in pages of 2, 2 and 1

```gherkin
Given a program has signed in to ERP 1
When the program reads the prices 2 to a page
Then it gets 3 pages of 2, 2 and 1 prices, the last saying no more follow
And among them "TEA-001" at 120.00 rupees
```

### Requirement: One material or price read alone
The system SHALL serve one material, or one price, by its material number, and say a material it does not hold is not there.

#### Scenario: A deleted Masala tea is not there

```gherkin
Given a program has signed in to ERP 1
And the user has deleted the material "TEA-001" on the control page
When the program reads the material "TEA-001" alone
Then it is told "TEA-001" is not there
```

### Requirement: A sale is posted with its lines
The system SHALL keep a sale a program posts, with its lines, under the bill number it gives; posting the same bill again replaces it and makes no second sale.

#### Scenario: Bill B-0001 posted twice is one sale

```gherkin
Given a program has signed in to ERP 1
When the program posts the sale of bill "B-0001", 2 "TEA-001" at 120.00 rupees and 1 "FG-1002" at 129.00 rupees, twice
Then ERP 1 was sent one sale of bill "B-0001", for 369.00 rupees
```

### Requirement: A sale naming a material ERP 1 doesn't hold is refused
The system SHALL refuse a sale whose line names a material it does not hold, saying which, and keep nothing of it.

#### Scenario: A sale of TEA-999 is refused

```gherkin
Given a program has signed in to ERP 1
When the program posts the sale of bill "B-0009", 1 "TEA-999" at 50.00 rupees
Then it is refused, the program told ERP 1 holds no material "TEA-999"
And ERP 1 was sent no sale of bill "B-0009"
```

## REMOVED Requirements

### Requirement: Signing in
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Products and prices through the read iFlow
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Automatic mode's prices start within 30 days
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A price changed through the write iFlow
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Refused without a security token
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Refused with an out-of-date version
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: ERP 1's own failure scenarios
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Only the allowed APIs pass
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Price changes pushed to the hub
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Each call shown with its source
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A sale posted as a sales order
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A goods movement posted as a material document
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A posting naming a product ERP 1 does not hold is refused whole
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A posting without a security token is refused
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Postings meet the failure scenarios too
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A product's details come with it when asked
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Each price names its sales area
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A read can start after a key
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Each answer says who gave it
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A posted document is found by its reference
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A sales order item keeps the price it was posted with
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: The security token comes with a session
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A posting's answer can be lost
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A security token can expire once
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Each iFlow names its version and allow-list
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A hub address that can't be used stops the start
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: A link to an entry leads back to it
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Automatic mode goes on with no product to price
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: the light ERP 1's requirements above; the vendor-shaped system lives on in fcon-ready-made-integrations.

### Requirement: Only what changed since a time
**Reason**: ERP 1 was shaped on one vendor's ERP and its integration layer; that system moved to fcon-ready-made-integrations (issue 243, ADR 0063).
**Migration**: replaced by "Only the materials or prices changed since a time".
