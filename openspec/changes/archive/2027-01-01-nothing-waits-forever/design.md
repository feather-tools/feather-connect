## Context

The owner agreed the designs on issue 202 on 29-Dec-2026: group 3, a waiting delivery is woken when its
turn comes (#254, build 7), and group 1, every wait gets a time limit (#256, #255, #257 and #202's item
1, build 8). The crash tests of #47 (`test_crash_weak_spots.py`) show each fault; they pass once it is
fixed. This change's own choices are below.

```mermaid
flowchart LR
  subgraph server["Server"]
    leader["Scheduler<br/>(lease row, term)"]
    sweep["Sweeper<br/>(missed wake-ups)"]
  end
  subgraph worker["Worker"]
    renew["Renewal<br/>+ its own clock"]
    deliver["Deliver task"]
  end
  host["Package process<br/>(dies with its worker;<br/>send-before deadline)"]
  db[("Postgres<br/>connect limit, keep-alives")]
  leader --> db
  sweep --> db
  renew --> db
  deliver -- "a block, with its deadline" --> host
  deliver -- "ends: wakes the next" --> db
```

## Decisions

### 1. A delivery behind another waits for its predecessor, and the one in front wakes it

A deliver task that finds an earlier delivery of its route and slice still to go is parked, waiting
for its predecessor, as a plan task waits for an earlier run. It takes no worker's place and spends no
try. Every move that ends a delivery's turn, out of applying or into a done state, queues again, in its
own transaction, the task of the slice's first delivery not done. The sweep, every half minute, wakes a
task parked for half a minute or more that nothing holds up: the safety net for a wake-up missed while
the two transactions crossed. The order is unchanged.

Rejected: removing the tasks of the deliveries behind and making one when its turn comes. Urgency is
lent through those tasks (ADR 0056), and a delivery without a task needs a backstop that makes one.

### 2. A worker judges by its own clock that its claim ran out

The renewal keeps the time its last good renewal was sent, on the process's monotonic clock: the
database's lease counts from later. A timer of its own, apart from the renewal's call, gives the task up
once the lease less half a renewal has passed since then (25 s of 30), and stops the task's package at
once. So a call to a database that never answers can't keep a worker sending. A renewal that fails is
tried again a second later. Every connection also gets a connect time limit of 15 seconds, as long as
the line may stay silent, and keep-alive checks, as the scheduler's already has, so a silent connection
fails in seconds rather than never, while a silence shorter than that is ridden out (the crash test "a
silence shorter than a lease changes nothing" holds it).

Rejected: a time limit on each statement alone. It is the database's own, and a silent network never
lets it answer.

### 3. A package's process dies with its worker, and checks its time to send before each block

A thread of the package's own process watches its worker from the start. On Windows it waits on the
worker's process handle, named in its environment and taken out of it before any package code runs (a
virtual environment's launcher stands between the two). Elsewhere it looks every 0.2 seconds whether its
parent changed, as it does once the worker is gone. Then the package's process ends at once.

Just before each block goes to the package, the worker reads what its claim has left, by the database's
clock and fenced by its claim, capped by its own clock's (decision 2). None left, the block is not
handed over; otherwise its frame carries the end of that time on the steady clock the two processes
share on one machine, so a pause of either since counts. The package checks it as the block comes,
before the route's transforms, so transforms that take long never use up a healthy task's time (Codex
round 3). A block that started in time is shaped and written whole. What's left, a freeze between that
check and the writes, is closed only by a version check at the destination (#250).

Rejected: the kernel's parent-death signal, which fires when the worker's thread that started the
package ends, as a worker's threads do; a job object on Windows, which needs the worker's handle kept for
the package's life; a "send before" time on the wall clock, which the database's and the machine's would have to agree on; and a check before
each of the destination's calls, which would cut off a long block for ever, since its time is not renewed
while it is sent.

### 4. The scheduling server's turn is a lease in the database

The row that names the scheduling server gets the time its turn ends. It takes its turn, or another
server takes it over, only when that time has passed, raising the term; it renews it at each tick, at
its term, and every decision's term check renews it too, so a long step that makes progress keeps its
turn; stepping down ends it. The lease lasts 60 seconds, twelve ticks (the owner, accepting ADR 0070). Writes that need the turn
check the term and that its lease has not ended, so a frozen server that wakes writes nothing. When the
lease ended, or the turn was taken, tells since when nothing has been scheduled: no other column. Any
server that follows and finds nothing scheduled for three minutes logs it as an error, once while it
lasts; the workers' list already says "no server schedules" once the lease has ended. The product has
no alerts yet (#127), so this log line is the alert the design asks for until it does. ADR 0070,
accepted by the owner on 01-Jan-2027, records the lease in place of ADR 0035's session lock.

Rejected: keeping the advisory lock and adding keep-alives. A frozen process's connection stays alive,
so its lock never goes.

### 5. A database error that never clears fails after a limit in time, not in tries

A task records when its database errors began (`database_failing_since`), set by the one ending that
retries a database error and cleared by every other ending, a park behind a predecessor or a budget
among them. It waits about as long as its errors have
lasted so far, from the first wait up to the longest, and spends no try, so a short outage is still
ridden out. Once the errors have lasted the limit (`FCON_WORKER_DATABASE_RETRY_FOR`, 15 minutes by
default), the task fails for good, saying what is wrong and what to do; a delivery not started yet
fails with it. This covers reads and deliveries before their attempt, plans and seals, and every run
the supervisor sees end on a database error, event seals among them, which it gave up to the sweeper
before. A database that fails the retry itself gives the task up to the sweeper, as before. A
statement stopped over its time limit still spends a try.

Rejected: counting the errors as tries, which a short outage would use up.

## Risks

- A wake-up missed between two transactions costs at most half a minute, not a queue's throughput.
- The Windows job and the Linux signal change how a package process is started. The tests of the
  hosting and the crash tests cover both ways a worker ends.
- Undone by reverting the PR: the migration only adds columns, so the previous version still runs.
