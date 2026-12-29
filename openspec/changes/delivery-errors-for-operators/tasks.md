## 1. Acceptance

- [ ] 1.1 deliveries: the failed delivery of shop 12 skipped on its page
- [ ] 1.2 deliveries: version 1 superseded by the complete read on its page
- [ ] 1.3 deliveries: the warehouse asked to be tried again
- [ ] 1.4 deliveries: the deliveries that failed while the warehouse was down (changed table), and a delivery being tried again is counted apart
- [ ] 1.5 stored-data: order 1002's failed delivery explained to an operator; a viewer sees only that it failed
- [ ] 1.6 server-commands: a delivery skipped from the command line

## 2. The services

- [ ] 2.1 `ACT_ON_DELIVERIES` for an operator
- [ ] 2.2 `delivery.moves`: retry, skip and supersede at the row version read, with the reason, audited; a refusal audited
- [ ] 2.3 Retrying: the try, the route's tries, the last error and the next try, on a delivery and on a route's rows; the error groups count failed and retrying apart
- [ ] 2.4 The later deliveries of a slice that may supersede a failed one
- [ ] 2.5 A record's routes: a failed or retrying delivery's last error as its reason, for an operator

## 3. The pages

- [ ] 3.1 A delivery's page: Skip and Supersede forms, the retrying line and badge
- [ ] 3.2 A route's page: the retrying rows, and the table with Failed and Retrying counts
- [ ] 3.3 The record's page shows the reason (no template change needed if the view already prints it)

## 4. The API and the commands

- [ ] 4.1 `GET /routes/{route}/deliveries`, `GET /deliveries/{id}`, `POST /deliveries/{id}/retry|skip|supersede`
- [ ] 4.2 `GET /routes/{route}/set-aside`, `POST /routes/{route}/set-aside/{id}/send-again|dismiss`
- [ ] 4.3 `fcon deliveries list|show|retry|skip|supersede|set-aside|send-again|dismiss`

## 5. Completion

- [ ] 5.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry
- [ ] 5.2 The independent verifier at 1280 px against the checklist on #209
- [ ] 5.3 The code review (Codex), findings triaged
- [ ] 5.4 Review videos copied to the Demos folder
- [ ] 5.5 Docs: `docs/requirements.md` § 7, the API and commands in the docs that list them
- [ ] 5.6 The specs synced and the change archived
