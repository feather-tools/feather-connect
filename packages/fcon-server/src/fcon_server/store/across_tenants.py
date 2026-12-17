"""The only statements that run across tenants (engine-core design decision 2, ADR 0030), by name.

The engine's claim, the sweeper's scans, the scheduler's scan of scheduled flows (ADR 0035), the
leader's scan of the flows that wait for their data (events-and-readiness, decision 6) and
a worker's claim of a connection's test (run-actions, design decision 3) and the retention job's
scans of the days and of old rows (events-and-readiness, decision 9) serve every tenant, so they
can't be scoped to one.
`Transaction.fetch_across_tenants` runs a statement named here and refuses anything else; each
row it gives carries its tenant, and every later statement runs in a context built from it.
Their callers are in `fcon_server.engine`, the readiness check's and retention's in `fcon_server.events`, and the
test's claim in `fcon_server.worker`.
"""

from collections.abc import Mapping
from typing import Literal, LiteralString

type AcrossTenants = Literal[
    "claim",
    "expired_leases",
    "missed_task_wakes",
    "missed_run_wakes",
    "ended_day_runs",
    "scheduled_flows",
    "connection_test_claim",
    "readiness_flows",
    "missing_seal_tasks",
    "retention_day_versions",
    "retention_day_routes",
    "retention_day_datasets",
    "retention_old_rows",
]

# The engine's claim (`fcon_server.engine.claims`, design decision 6). Each (tenant, flow)'s
# claimable tasks (queued, "not before" passed, the task each waits for done, and for a seal task
# every read of its run and slice ended: the seal task's barrier, #42 round 3; per slice, #94) get their place in
# the flow: their rank, by priority then age, after the flow's claimed tasks. Places past the cap
# are left out, and the rest are taken by priority, then place, then age, so every flow's oldest
# task comes before any flow's second. The first free one is locked with SKIP LOCKED, so two
# claims never take the same one; it is rechecked as still queued once locked. It is set claimed
# with the caller's new token and a lease by the database's clock (ADR 0029).
# A worker's claim takes read and deliver tasks only of the package versions it hosts, given as
# two lists of equal length, `packages` and `versions`, the package being the task's flow's
# (engine-workers, decision 5); both null, any task. Plan and seal tasks run no package code, so
# any worker takes them, one hosting nothing included (engine-tasks, decision 1); but a hosted
# seal task, of a pushed slice, runs in its package's host, so it is taken as a read task is
# (events-and-readiness, decision 3). It takes only the `kinds` it runs, null for every kind.
# Params: claim_token, lease, cap_per_flow, now, engine, packages, versions, kinds.
_CLAIM = """
    WITH claimed_per_flow AS (
        SELECT tenant_id, flow_id, count(*) AS claimed
        FROM fcon.task WHERE state = 'claimed'
        GROUP BY tenant_id, flow_id
    ),
    claimable AS (
        SELECT task.tenant_id, task.id, task.created_at,
            CASE task.priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END AS priority_rank,
            coalesce(busy.claimed, 0) + row_number() OVER (
                PARTITION BY task.tenant_id, task.flow_id
                ORDER BY CASE task.priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,
                    task.created_at, task.id
            ) AS place_in_flow
        FROM fcon.task AS task
        LEFT JOIN claimed_per_flow AS busy ON busy.tenant_id = task.tenant_id AND busy.flow_id = task.flow_id
        WHERE task.state = 'queued' AND task.not_before <= statement_timestamp()
            AND (
                task.waits_for_task_id IS NULL
                OR EXISTS (
                    SELECT FROM fcon.task AS predecessor
                    WHERE predecessor.tenant_id = task.tenant_id AND predecessor.id = task.waits_for_task_id
                        AND predecessor.state = 'done'
                )
            )
            AND (%(kinds)s::text[] IS NULL OR task.kind = ANY(%(kinds)s::text[]))
            AND (
                %(packages)s::text[] IS NULL
                OR (task.kind IN ('plan', 'seal') AND NOT task.is_hosted)
                OR EXISTS (
                    SELECT FROM fcon.catalog_entry AS flow
                    WHERE flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
                        AND (flow.package, task.package_version) IN (
                            SELECT * FROM unnest(%(packages)s::text[], %(versions)s::text[])
                        )
                )
            )
            AND (
                task.kind <> 'seal'
                OR NOT EXISTS (
                    SELECT FROM fcon.task AS read
                    WHERE read.tenant_id = task.tenant_id AND read.run_id = task.run_id AND read.kind = 'read'
                        AND read.partition_id = task.partition_id
                        AND read.state NOT IN ('done', 'failed', 'cancelled')
                )
            )
    ),
    chosen AS (
        SELECT task.tenant_id, task.id
        FROM fcon.task AS task
        JOIN claimable ON claimable.tenant_id = task.tenant_id AND claimable.id = task.id
        WHERE task.state = 'queued' AND claimable.place_in_flow <= %(cap_per_flow)s
        ORDER BY claimable.priority_rank, claimable.place_in_flow, claimable.created_at, claimable.id
        LIMIT 1
        FOR UPDATE OF task SKIP LOCKED
    )
    UPDATE fcon.task AS task
    SET state = 'claimed', claim_token = %(claim_token)s, claim_count = task.claim_count + 1,
        lease_ends_at = statement_timestamp() + %(lease)s,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = task.row_version + 1
    FROM chosen
    WHERE task.tenant_id = chosen.tenant_id AND task.id = chosen.id
    RETURNING task.tenant_id, task.id, task.kind, task.run_id, task.flow_id, task.package_version,
        task.partition_id, task.delivery_id, task.interval_at, task.claim_token, task.claim_count,
        task.tries_spent, task.lease_ends_at, statement_timestamp() AS claimed_at, task.is_hosted
"""

# The sweeper's scan for claimed tasks whose lease ended by the database's clock (ADR 0029):
# their worker died or lost touch (`fcon_server.engine.sweeper`). With the token each claim holds,
# so the reclaim leaves a task claimed again since. Params: none.
_EXPIRED_LEASES = """
    SELECT tenant_id, id, kind, run_id, claim_token
    FROM fcon.task
    WHERE state = 'claimed' AND lease_ends_at < statement_timestamp()
"""

# The sweeper's scan for tasks still waiting for a predecessor that is done: the transaction that
# finished the predecessor missed waking them. Params: none.
_MISSED_TASK_WAKES = """
    SELECT task.tenant_id, task.id, task.kind, task.run_id
    FROM fcon.task AS task
    WHERE task.state = 'waiting' AND task.waiting_reason = 'predecessor'
        AND EXISTS (
            SELECT FROM fcon.task AS predecessor
            WHERE predecessor.tenant_id = task.tenant_id AND predecessor.id = task.waits_for_task_id
                AND predecessor.state = 'done'
        )
"""

# The sweeper's scan for the plan task of each flow's (and slice's) oldest queued run still waiting
# for its predecessor run (the overlap queue), when no run of its flow and slice is running or
# queued before it:
# the earlier run's end missed waking it. Params: none.
_MISSED_RUN_WAKES = """
    SELECT plan.tenant_id, plan.id, plan.kind, plan.run_id
    FROM fcon.task AS plan
    JOIN fcon.run AS run ON run.tenant_id = plan.tenant_id AND run.id = plan.run_id
    WHERE plan.kind = 'plan' AND plan.state = 'waiting' AND plan.waiting_reason = 'predecessor'
        AND plan.waits_for_task_id IS NULL AND run.state = 'queued'
        AND NOT EXISTS (
            SELECT FROM fcon.run AS earlier
            WHERE earlier.tenant_id = run.tenant_id AND earlier.flow_id = run.flow_id
                AND earlier.slice IS NOT DISTINCT FROM run.slice
                AND (earlier.state = 'running'
                    OR (earlier.state = 'queued' AND (earlier.created_at, earlier.id) < (run.created_at, run.id)))
        )
"""

# The sweeper's scan for running day's runs whose day has ended in their flow's time zone, by the
# application's clock (engine-core design decision 7): `close_day_run` closes each once its seal
# tasks are done, and decides again under the run's lock. Params: now.
_ENDED_DAY_RUNS = """
    SELECT tenant_id, id
    FROM fcon.run
    WHERE started_by = 'day' AND state = 'running' AND day < (%(now)s::timestamptz AT TIME ZONE time_zone)::date
"""

# The scheduler's scan (scheduler design decision 4, ADR 0035): each tenant's flows in the code,
# with their package version and their chosen settings, the code's (its current definition's
# `settings`) with the operator's over them, whose schedule in force is set: neither `none` nor
# missing. A flow over a table of slices gives an entry per row (#94, design decision 5), its
# `slice` the row's values and its schedule the row's own over the code's flow value, an
# operator's over both; any other flow one entry, with no slice. A flow switched off is kept, so each of its starts is recorded as skipped.
# A flow that waits for its data (its definition's `ready`) is never an entry, whatever its schedule.
# Params: none.
_SCHEDULED_FLOWS = """
    SELECT tenant_id, flow_id, package_version, chosen, slice
    FROM (
        SELECT flow.tenant_id, flow.id AS flow_id, version.version AS package_version,
            -- Later wins: the code's flow settings, the row's own schedule, the operator's settings
            -- (the owner, 13-Dec-2026: the table gives each store's default; an operator's overrides it).
            coalesce(code.definition -> 'settings', '{}'::jsonb)
                || CASE WHEN jsonb_typeof(row_.value -> 'schedule') = 'string'
                    THEN jsonb_build_object('schedule', row_.value -> 'schedule') ELSE '{}'::jsonb END
                || coalesce(operator.chosen, '{}'::jsonb) AS chosen,
            row_.value -> 'values' AS slice, row_.ordinality
        FROM fcon.catalog_entry AS flow
        JOIN fcon.package_version AS version
            ON version.tenant_id = flow.tenant_id AND version.id = flow.package_version_id
        LEFT JOIN fcon.catalog_definition AS code
            ON code.tenant_id = flow.tenant_id AND code.package_version_id = flow.package_version_id
                AND code.entry_id = flow.id
        LEFT JOIN LATERAL (
            SELECT jsonb_object_agg(setting.setting, setting.value) AS chosen
            FROM fcon.operator_setting AS setting
            WHERE setting.tenant_id = flow.tenant_id AND setting.entry_id = flow.id AND setting.value IS NOT NULL
        ) AS operator ON true
        LEFT JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(code.definition -> 'slices') = 'array' THEN code.definition -> 'slices' END
        ) WITH ORDINALITY AS row_ (value, ordinality) ON true
        -- A flow that waits for its data runs when its period is ready, never on a schedule (review D19).
        WHERE flow.kind = 'flow' AND flow.is_in_code AND jsonb_typeof(code.definition -> 'ready') IS DISTINCT FROM 'object'
    ) AS flows
    WHERE coalesce(chosen ->> 'schedule', 'none') <> 'none'
    ORDER BY tenant_id, flow_id, ordinality
"""

# A worker's claim of a connection's test asked for on its page (run-actions, design decision 3):
# the oldest request, of any tenant, for a package version the worker hosts (two lists of equal
# length, `packages` and `versions`), queued, or claimed by a worker whose lease, by the database's
# clock (ADR 0029), ran out. Locked with SKIP LOCKED, so two workers never take the same one; set
# claimed with the caller's new token and a lease. A worker's own move, as the engine's claim:
# no audit record. The open requests' unique index, partial, holds only the rows this scans.
# Params: packages, versions, claim_token, lease, now, actor.
_CONNECTION_TEST_CLAIM = """
    WITH chosen AS (
        SELECT tenant_id, id
        FROM fcon.connection_test_request
        WHERE state <> 'done' AND (state = 'queued' OR lease_ends_at < statement_timestamp())
            AND (package, version) IN (SELECT * FROM unnest(%(packages)s::text[], %(versions)s::text[]))
        ORDER BY created_at, id
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    UPDATE fcon.connection_test_request AS request
    SET state = 'claimed', claim_token = %(claim_token)s, lease_ends_at = statement_timestamp() + %(lease)s,
        updated_at = %(now)s, updated_by = %(actor)s, row_version = request.row_version + 1
    FROM chosen
    WHERE request.tenant_id = chosen.tenant_id AND request.id = chosen.id
    RETURNING request.tenant_id, request.id, request.connection, request.package, request.version,
        request.created_by, request.row_version
"""

# The leader's readiness check (events-and-readiness, design decision 6): each tenant's flows in the
# code that wait for their data (their current definition's `ready` item), with their package
# version, their table of slices when they have one, and their chosen settings, the code's with the
# operator's over them. A read of the catalog only. Params: none.
_READINESS_FLOWS = """
    SELECT flow.tenant_id, flow.id AS flow_id, flow.name, version.version AS package_version,
        code.definition -> 'ready' AS ready, code.definition -> 'slices' AS slices,
        coalesce(code.definition -> 'settings', '{}'::jsonb) || coalesce(operator.chosen, '{}'::jsonb) AS chosen
    FROM fcon.catalog_entry AS flow
    JOIN fcon.package_version AS version
        ON version.tenant_id = flow.tenant_id AND version.id = flow.package_version_id
    JOIN fcon.catalog_definition AS code
        ON code.tenant_id = flow.tenant_id AND code.package_version_id = flow.package_version_id
            AND code.entry_id = flow.id
    LEFT JOIN LATERAL (
        SELECT jsonb_object_agg(setting.setting, setting.value) AS chosen
        FROM fcon.operator_setting AS setting
        WHERE setting.tenant_id = flow.tenant_id AND setting.entry_id = flow.id AND setting.value IS NOT NULL
    ) AS operator ON true
    WHERE flow.kind = 'flow' AND flow.is_in_code AND jsonb_typeof(code.definition -> 'ready') = 'object'
    ORDER BY flow.tenant_id, flow.id
"""

# The sweeper's scan for pushed slices with events ready to seal and no seal task open
# (events-and-readiness, task 3.5): a flow switched on again, or a seal task lost. Each slice once,
# with its dataset's full name. Params: none.
_MISSING_SEAL_TASKS = """
    SELECT DISTINCT event.tenant_id, dataset.name AS dataset_name, event.partition_id
    FROM fcon.inbox_event AS event
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = event.tenant_id AND dataset.id = event.dataset_id
    WHERE event.state = 'waiting'
        AND (event.not_before IS NULL OR event.not_before <= statement_timestamp())
        AND (event.event_claim_token IS NULL OR event.claim_expires_at < statement_timestamp())
        AND NOT EXISTS (
            SELECT FROM fcon.task AS task
            WHERE task.tenant_id = event.tenant_id AND task.kind = 'seal' AND task.partition_id = event.partition_id
                AND task.state IN ('queued', 'waiting', 'claimed')
        )
"""

# -- retention (events-and-readiness, design decision 9; ADR 0039) ------------------------------------
# The sweeper's retention job reads each day before today across tenants: a day of a table split
# by day holds every tenant's rows. Params `starts` and `ends` bound the day. A keep time read
# here is the setting in force: the operator's value (`chosen`), else the code's (`code`, its
# current definition's `settings`), else null, so the product's default holds
# (`catalog.known_settings`), or the `default` given.

# Each version with a record block in the day, and everything that may still need it (decision 9):
# its routes whose delivery of it is not done (`delivery.ledger.FINAL`), counting a released
# delivery of its records (which has no version of its own, `delivery.holds.release`), when the last done one
# ended, the open holds, open or retrying set-aside records and waiting records pointing to its
# records, whether a pin of its dataset is at or above its commit, the slices (its own, and
# those its records moved from) whose current snapshot base is below its commit, so the snapshot
# still reads its blocks, and of those the busy ones: with a delivery not done, or an open hold,
# waiting record or set-aside record of a delivery, so work outstanding may still need the slice's
# state at an earlier commit than a new base would keep. `fcon_server.events.retention.why_kept`
# decides. Params: starts, ends.
_RETENTION_DAY_VERSIONS = """
    SELECT version.tenant_id, version.id, version.dataset_id, version.partition_id, version.state,
        version.commit_number, version.row_version, coalesce(version.sealed_at, version.created_at) AS sealed_at,
        coalesce(chosen.value, code.definition -> 'settings' ->> 'keep-records') AS keep_records,
        ARRAY(
            SELECT DISTINCT route.name FROM fcon.delivery AS delivery
            JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
            WHERE delivery.tenant_id = version.tenant_id
                AND (delivery.version_id = version.id OR delivery.id IN (
                    SELECT released.released_delivery_id FROM fcon.waiting_record AS released
                    WHERE released.tenant_id = version.tenant_id AND released.version_id = version.id
                        AND released.state = 'released'
                ))
                AND delivery.state NOT IN ('applied', 'skipped', 'superseded', 'reversed', 'lost')
            ORDER BY route.name
        ) AS routes_not_done,
        (
            SELECT max(delivery.updated_at) FROM fcon.delivery AS delivery
            WHERE delivery.tenant_id = version.tenant_id AND delivery.version_id = version.id
                AND delivery.state IN ('applied', 'skipped', 'superseded', 'reversed', 'lost')
        ) AS last_delivery_done_at,
        (
            SELECT count(*) FROM fcon.hold AS hold
            JOIN fcon.delivery AS held ON held.tenant_id = hold.tenant_id AND held.id = hold.delivery_id
            WHERE hold.tenant_id = version.tenant_id AND held.version_id = version.id AND hold.state = 'waiting'
        ) AS open_holds,
        (
            SELECT count(*) FROM fcon.set_aside_record AS set_aside
            WHERE set_aside.tenant_id = version.tenant_id AND set_aside.version_id = version.id
                AND set_aside.state IN ('open', 'retrying')
        ) AS open_set_aside,
        (
            SELECT count(*) FROM fcon.waiting_record AS waiting
            WHERE waiting.tenant_id = version.tenant_id AND waiting.version_id = version.id
                AND waiting.state = 'waiting'
        ) AS waiting_records,
        EXISTS (
            SELECT FROM fcon.snapshot_pin AS pin
            WHERE pin.tenant_id = version.tenant_id AND pin.dataset_id = version.dataset_id
                AND pin.commit_number >= version.commit_number
        ) AS is_pinned,
        slices.uncovered_slices, slices.busy_slices
    FROM (
        SELECT DISTINCT block.tenant_id, block.version_id FROM fcon.record_block AS block
        WHERE block.created_at >= %(starts)s AND block.created_at < %(ends)s
    ) AS in_day
    JOIN fcon.version AS version ON version.tenant_id = in_day.tenant_id AND version.id = in_day.version_id
    LEFT JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    LEFT JOIN fcon.catalog_definition AS code ON code.tenant_id = dataset.tenant_id
        AND code.package_version_id = dataset.package_version_id AND code.entry_id = dataset.id
    LEFT JOIN fcon.operator_setting AS chosen ON chosen.tenant_id = version.tenant_id
        AND chosen.entry_id = version.dataset_id AND chosen.setting = 'keep-records' AND chosen.value IS NOT NULL
    CROSS JOIN LATERAL (
        SELECT
            coalesce(array_agg(slice.id ORDER BY slice.id) FILTER (WHERE NOT slice.is_covered), '{}')
                AS uncovered_slices,
            coalesce(array_agg(slice.id ORDER BY slice.id) FILTER (WHERE NOT slice.is_covered AND slice.is_busy), '{}')
                AS busy_slices
        FROM (
            SELECT slice.id,
                EXISTS (
                    SELECT FROM fcon.snapshot_base AS base
                    WHERE base.tenant_id = version.tenant_id AND base.partition_id = slice.id
                        AND base.state = 'current' AND base.commit_number >= version.commit_number
                ) AS is_covered,
                EXISTS (
                    SELECT FROM fcon.delivery AS outstanding
                    WHERE outstanding.tenant_id = version.tenant_id AND outstanding.partition_id = slice.id
                        AND outstanding.state NOT IN ('applied', 'skipped', 'superseded', 'reversed', 'lost')
                ) OR EXISTS (
                    SELECT FROM fcon.delivery AS of_slice
                    LEFT JOIN fcon.hold AS hold ON hold.tenant_id = of_slice.tenant_id
                        AND hold.delivery_id = of_slice.id AND hold.state = 'waiting'
                    LEFT JOIN fcon.waiting_record AS waiting ON waiting.tenant_id = of_slice.tenant_id
                        AND waiting.delivery_id = of_slice.id AND waiting.state = 'waiting'
                    LEFT JOIN fcon.set_aside_record AS set_aside ON set_aside.tenant_id = of_slice.tenant_id
                        AND set_aside.delivery_id = of_slice.id AND set_aside.state IN ('open', 'retrying')
                    WHERE of_slice.tenant_id = version.tenant_id AND of_slice.partition_id = slice.id
                        AND coalesce(hold.id, waiting.id, set_aside.id) IS NOT NULL
                ) AS is_busy
            FROM unnest(version.partition_id || version.moved_from_partition_ids) AS slice (id)
        ) AS slice
    ) AS slices
    ORDER BY version.tenant_id, version.id
"""

# Each route with answers in the day, its keep-answers in force, and how many of its deliveries
# with answers there are being reversed: a reverse sends what the answers say was taken. Params:
# starts, ends.
_RETENTION_DAY_ROUTES = """
    SELECT routes.tenant_id, routes.entry_id,
        coalesce(chosen.value, code.definition -> 'settings' ->> 'keep-answers') AS keep, routes.waiting
    FROM (
        SELECT answer.tenant_id, delivery.route_id AS entry_id,
            count(*) FILTER (WHERE delivery.state = 'reversing') AS waiting
        FROM fcon.delivery_answer AS answer
        JOIN fcon.delivery AS delivery ON delivery.tenant_id = answer.tenant_id AND delivery.id = answer.delivery_id
        WHERE answer.created_at >= %(starts)s AND answer.created_at < %(ends)s
        GROUP BY answer.tenant_id, delivery.route_id
    ) AS routes
    LEFT JOIN fcon.catalog_entry AS route ON route.tenant_id = routes.tenant_id AND route.id = routes.entry_id
    LEFT JOIN fcon.catalog_definition AS code ON code.tenant_id = route.tenant_id
        AND code.package_version_id = route.package_version_id AND code.entry_id = route.id
    LEFT JOIN fcon.operator_setting AS chosen ON chosen.tenant_id = routes.tenant_id
        AND chosen.entry_id = routes.entry_id AND chosen.setting = 'keep-answers' AND chosen.value IS NOT NULL
    ORDER BY routes.tenant_id, routes.entry_id
"""

# Each dataset with events in the inbox's day, its keep-events in force, and how many of them
# still wait. Params: starts, ends.
_RETENTION_DAY_DATASETS = """
    SELECT datasets.tenant_id, datasets.entry_id,
        coalesce(chosen.value, code.definition -> 'settings' ->> 'keep-events') AS keep, datasets.waiting
    FROM (
        SELECT event.tenant_id, event.dataset_id AS entry_id,
            count(*) FILTER (WHERE event.state = 'waiting') AS waiting
        FROM fcon.inbox_event AS event
        WHERE event.created_at >= %(starts)s AND event.created_at < %(ends)s
        GROUP BY event.tenant_id, event.dataset_id
    ) AS datasets
    LEFT JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = datasets.tenant_id AND dataset.id = datasets.entry_id
    LEFT JOIN fcon.catalog_definition AS code ON code.tenant_id = dataset.tenant_id
        AND code.package_version_id = dataset.package_version_id AND code.entry_id = dataset.id
    LEFT JOIN fcon.operator_setting AS chosen ON chosen.tenant_id = datasets.tenant_id
        AND chosen.entry_id = datasets.entry_id AND chosen.setting = 'keep-events' AND chosen.value IS NOT NULL
    ORDER BY datasets.tenant_id, datasets.entry_id
"""

# Each entry of the catalog of `kind` (dataset or flow) with rows older than its keep time
# `setting` in force (`default` when none is set) as of `now`, with the time before which they go:
# a dataset's ids taken once (keep-events), a flow's task log lines (keep-logs; ADR 0037, not split
# by day). The keep time is a canonical length of time (`known_settings.Length`: a number, then s,
# m, h or d). Params: kind, setting, default, now.
_RETENTION_OLD_ROWS = """
    SELECT entries.tenant_id, entries.entry_id, entries.before
    FROM (
        SELECT kept.tenant_id, kept.entry_id, kept.kind,
            %(now)s::timestamptz - make_interval(secs => left(kept.keep, -1)::bigint
                * CASE right(kept.keep, 1) WHEN 's' THEN 1 WHEN 'm' THEN 60 WHEN 'h' THEN 3600 ELSE 86400 END)
                AS before
        FROM (
            SELECT entry.tenant_id, entry.id AS entry_id, entry.kind,
                coalesce(chosen.value, code.definition -> 'settings' ->> %(setting)s, %(default)s) AS keep
            FROM fcon.catalog_entry AS entry
            LEFT JOIN fcon.catalog_definition AS code ON code.tenant_id = entry.tenant_id
                AND code.package_version_id = entry.package_version_id AND code.entry_id = entry.id
            LEFT JOIN fcon.operator_setting AS chosen ON chosen.tenant_id = entry.tenant_id
                AND chosen.entry_id = entry.id AND chosen.setting = %(setting)s AND chosen.value IS NOT NULL
            WHERE entry.kind = %(kind)s
        ) AS kept
    ) AS entries
    WHERE EXISTS (
        SELECT FROM fcon.inbox_event_id AS taken
        WHERE entries.kind = 'dataset' AND taken.tenant_id = entries.tenant_id
            AND taken.dataset_id = entries.entry_id AND taken.created_at < entries.before
    ) OR EXISTS (
        SELECT FROM fcon.task AS task
        JOIN fcon.task_log_line AS line ON line.tenant_id = task.tenant_id AND line.task_id = task.id
        WHERE entries.kind = 'flow' AND task.tenant_id = entries.tenant_id AND task.flow_id = entries.entry_id
            AND line.created_at < entries.before
    )
    ORDER BY entries.tenant_id, entries.entry_id
"""

STATEMENTS: Mapping[AcrossTenants, LiteralString] = {
    "claim": _CLAIM,
    "expired_leases": _EXPIRED_LEASES,
    "missed_task_wakes": _MISSED_TASK_WAKES,
    "missed_run_wakes": _MISSED_RUN_WAKES,
    "ended_day_runs": _ENDED_DAY_RUNS,
    "scheduled_flows": _SCHEDULED_FLOWS,
    "connection_test_claim": _CONNECTION_TEST_CLAIM,
    "readiness_flows": _READINESS_FLOWS,
    "missing_seal_tasks": _MISSING_SEAL_TASKS,
    "retention_day_versions": _RETENTION_DAY_VERSIONS,
    "retention_day_routes": _RETENTION_DAY_ROUTES,
    "retention_day_datasets": _RETENTION_DAY_DATASETS,
    "retention_old_rows": _RETENTION_OLD_ROWS,
}
