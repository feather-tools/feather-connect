## 1. Acceptance

- [x] 1.1 deliveries: the failed delivery of shop 12 skipped on its page
- [x] 1.2 deliveries: version 1 superseded by the complete read on its page
- [x] 1.3 deliveries: the warehouse asked to be tried again
- [x] 1.4 deliveries: the deliveries that failed while the warehouse was down (changed table), and a delivery being tried again is counted apart
- [x] 1.5 stored-data: order 1002's failed delivery explained to an operator; a viewer sees only that it failed
- [x] 1.6 server-commands: a delivery skipped from the command line

## 2. The services

- [x] 2.1 `ACT_ON_DELIVERIES` for an operator
- [x] 2.2 `delivery.moves`: retry, skip and supersede at the row version read, with the reason, audited; a refusal audited
- [x] 2.3 Retrying: the try, the route's tries, the last error and the next try, on a delivery and on a route's rows; the error groups count failed and retrying apart
- [x] 2.4 The later deliveries of a slice that may supersede a failed one
- [x] 2.5 A record's routes: a failed or retrying delivery's last error as its reason, for an operator

## 3. The pages

- [x] 3.1 A delivery's page: Skip and Supersede forms, the retrying line and badge
- [x] 3.2 A route's page: the retrying rows, and the table with Failed and Retrying counts
- [x] 3.3 The record's page shows the reason and the retrying line

## 4. The API and the commands

- [x] 4.1 `GET /routes/{route}/deliveries`, `GET /deliveries/{id}`, `POST /deliveries/{id}/retry|skip|supersede`
- [x] 4.2 `GET /routes/{route}/set-aside`, `POST /routes/{route}/set-aside/{id}/send-again|dismiss`
- [x] 4.3 `fcon deliveries list|show|retry|skip|supersede|set-aside|send-again|dismiss`

## 5. Completion

- [x] 5.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry
- [x] 5.2 The independent verifier at 1280 px against the checklist on #209
- [x] 5.3 The code review (Codex, three rounds; every finding fixed or noted in the PR)
- [x] 5.4 Review videos copied to the Demos folder
- [x] 5.5 Docs: `docs/requirements.md` § 7, the API and commands in the docs that list them
- [x] 5.6 The specs synced and the change archived
