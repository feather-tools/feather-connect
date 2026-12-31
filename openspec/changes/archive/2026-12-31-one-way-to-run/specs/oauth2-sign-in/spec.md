# OAuth2 Sign-in

## REMOVED Requirements

### Requirement: A local run signs in the same way

**Reason**: A flow runs only through a hub (issue 271), where the worker signs in.

**Migration**: Set the connection's sign-in on the hub.
