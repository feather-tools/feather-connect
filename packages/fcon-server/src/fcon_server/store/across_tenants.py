"""The only statements that run across tenants (engine-core design decision 2, ADR 0030), by name.

The engine's claim, the sweeper's scans, the scheduler's scan of scheduled flows (ADR 0035), the
leader's scan of the flows that wait for their data (events-and-readiness, decision 6), the
leader's scan of the budgets whose waiters are due (call-budgets, decision 8) and a
worker's claim of a connection's test (run-actions, design decision 3) serve every tenant, so they
can't be scoped to one; so do the sweeper's scans of registry uploads left incomplete
(package-registry, design decision 8), and a worker's claim of an install, the sweeper's scan of
answered installs and a worker's check of its cache of environments (package-install, design
decisions 2, 3 and 8); and the scan of what is not sealed under the current key, which is every
tenant's (reseal-secrets, design decision 2, ADR 0051).
`Transaction.fetch_across_tenants` runs a statement named here and refuses anything else; each
row it gives carries its tenant, and every later statement runs in a context built from it.
Their callers are in `fcon_server.engine`, the readiness check's in `fcon_server.events`, the
budget wake's in `fcon_server.budgets`, the test's claim in `fcon_server.worker`, and the sealed
rows' in `fcon_server.resealing`.
"""

from collections.abc import Mapping
from typing import Literal, LiteralString

type AcrossTenants = Literal[
    "claim",
    "expired_leases",
    "missed_run_wakes",
    "ended_day_runs",
    "scheduled_flows",
    "connection_test_claim",
    "readiness_flows",
    "missing_seal_tasks",
    "missed_delivery_wakes",
    "children_waiting_for_parents",
    "due_budget_waits",
    "incomplete_versions",
    "incomplete_files",
    "install_claim",
    "answered_installs",
    "kept_environments",
    "sealed_under_another_key",
]

# The engine's claim (`fcon_server.engine.claims`, design decision 6). Each (tenant, flow)'s
# claimable tasks (queued, "not before" passed, the task each waits for done, and for a seal task
# every read of its run and slice ended: the seal task's barrier, #42 round 3; per slice, #94) get their place in
# the flow: their rank, by priority then age, after the flow's claimed tasks. Places past the cap
# are left out, and the rest are taken by priority, then place, then age, so every flow's oldest
# task comes before any flow's second. The first free one is locked with SKIP LOCKED, so two
# claims never take the same one; it is rechecked as still queued once locked.
# Of one flow's tasks of a priority, those started by hand go first, then an event's, the poll's and
# the comparison's (ADR 0056). Two rules keep each from shutting the others out. A turn: the task of a
# trigger that has waited longest, when that is `turn_after` or more and none of its trigger was claimed
# since then, goes before the order; of two such turns, the trigger claimed longest ago goes first, so
# tasks longer than a minute, which leave both due at every claim, can't keep one waiting. A kept place: the tasks not `urgent` (by hand or an event's) are
# ranked among themselves, after those claimed, and take at most all but one of the flow's places (all of
# one); the others are left out before the places are given, so they never hide an urgent task. With
# `only_urgent`, they are left out altogether. It is set claimed
# with the caller's new token and a lease by the database's clock (ADR 0029).
# A worker's claim takes read and deliver tasks only of the package versions it hosts, given as
# two lists of equal length, `packages` and `versions`, the package being the task's flow's
# (engine-workers, decision 5); both null, any task. Plan and seal tasks run no package code, so
# any worker takes them, one hosting nothing included (engine-tasks, decision 1); but a hosted
# seal task, of a pushed slice, runs in its package's host, so it is taken as a read task is
# (events-and-readiness, decision 3). It takes only the `kinds` it runs, null for every kind. With
# `hosted_tenant`, its hosted versions are of that tenant only: two tenants may hold the same package
# and number with other code (package-switch, decision 2).
# Params: claim_token, lease, cap_per_flow, now, engine, packages, versions, hosted_tenant, kinds, urgent,
# only_urgent, turn_after.
_CLAIM = """
    WITH claimed_per_flow AS (
        SELECT tenant_id, flow_id, count(*) AS claimed,
            count(*) FILTER (WHERE trigger <> ALL(%(urgent)s::text[])) AS claimed_scheduled
        FROM fcon.task WHERE state = 'claimed'
        GROUP BY tenant_id, flow_id
    ),
    claimable AS (
        SELECT task.tenant_id, task.id, task.flow_id, task.created_at, task.not_before, task.trigger,
            CASE task.priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END AS priority_rank,
            CASE task.trigger WHEN 'manual' THEN 0 WHEN 'event' THEN 1 WHEN 'poll' THEN 2 ELSE 3 END AS trigger_rank,
            task.trigger = ANY(%(urgent)s::text[]) AS is_urgent
        FROM fcon.task AS task
        WHERE task.state = 'queued' AND task.not_before <= statement_timestamp()
            AND (NOT %(only_urgent)s OR task.trigger = ANY(%(urgent)s::text[]))
            AND (%(kinds)s::text[] IS NULL OR task.kind = ANY(%(kinds)s::text[]))
            AND (
                %(packages)s::text[] IS NULL
                OR (task.kind IN ('plan', 'seal') AND NOT task.is_hosted)
                OR (
                    (%(hosted_tenant)s::text IS NULL OR task.tenant_id = %(hosted_tenant)s::text)
                    AND EXISTS (
                        SELECT FROM fcon.catalog_entry AS flow
                        WHERE flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
                            AND (flow.package, task.package_version) IN (
                                SELECT * FROM unnest(%(packages)s::text[], %(versions)s::text[])
                            )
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
    waited AS (
        SELECT claimable.*, row_number() OVER (
            PARTITION BY tenant_id, flow_id, trigger ORDER BY priority_rank, not_before, created_at, id
        ) AS place_in_trigger
        FROM claimable
    ),
    served AS (
        SELECT waited.*, CASE WHEN place_in_trigger = 1 THEN (
            SELECT coalesce(max(sooner.last_claimed_at), '-infinity')
            FROM fcon.task AS sooner
            WHERE sooner.tenant_id = waited.tenant_id AND sooner.flow_id = waited.flow_id
                AND sooner.trigger = waited.trigger AND sooner.last_claimed_at IS NOT NULL
        ) END AS last_served
        FROM waited
    ),
    in_turn AS (
        SELECT served.*, CASE
            WHEN greatest(not_before, last_served) <= statement_timestamp() - %(turn_after)s THEN last_served
        END AS turn_due_since
        FROM served
    ),
    of_its_sort AS (
        SELECT in_turn.*, coalesce(busy.claimed, 0) AS claimed,
            coalesce(busy.claimed_scheduled, 0) + row_number() OVER (
                PARTITION BY in_turn.tenant_id, in_turn.flow_id, in_turn.is_urgent
                ORDER BY priority_rank, turn_due_since NULLS LAST, trigger_rank, created_at, id
            ) AS place_if_scheduled
        FROM in_turn
        LEFT JOIN claimed_per_flow AS busy ON busy.tenant_id = in_turn.tenant_id AND busy.flow_id = in_turn.flow_id
    ),
    placed AS (
        SELECT tenant_id, id, created_at, priority_rank, claimed + row_number() OVER (
            PARTITION BY tenant_id, flow_id
            ORDER BY priority_rank, turn_due_since NULLS LAST, trigger_rank, created_at, id
        ) AS place_in_flow
        FROM of_its_sort
        WHERE is_urgent OR place_if_scheduled <= greatest(%(cap_per_flow)s - 1, 1)
    ),
    chosen AS (
        SELECT task.tenant_id, task.id
        FROM fcon.task AS task
        JOIN placed ON placed.tenant_id = task.tenant_id AND placed.id = task.id
        WHERE task.state = 'queued' AND placed.place_in_flow <= %(cap_per_flow)s
        ORDER BY placed.priority_rank, placed.place_in_flow, placed.created_at, placed.id
        LIMIT 1
        FOR UPDATE OF task SKIP LOCKED
    )
    UPDATE fcon.task AS task
    SET state = 'claimed', claim_token = %(claim_token)s, claim_count = task.claim_count + 1,
        lease_ends_at = statement_timestamp() + %(lease)s, last_claimed_at = statement_timestamp(),
        updated_at = %(now)s, updated_by = %(engine)s, row_version = task.row_version + 1
    FROM chosen
    WHERE task.tenant_id = chosen.tenant_id AND task.id = chosen.id
    RETURNING task.tenant_id, task.id, task.kind, task.run_id, task.flow_id, task.package_version,
        task.partition_id, task.delivery_id, task.claim_token, task.claim_count,
        task.tries_spent, task.lease_ends_at, statement_timestamp() AS claimed_at, task.is_hosted,
        task.trigger
"""

# The sweeper's scan for claimed tasks whose lease ended by the database's clock (ADR 0029):
# their worker died or lost touch (`fcon_server.engine.sweeper`). With the token each claim holds,
# so the reclaim leaves a task claimed again since. Params: none.
_EXPIRED_LEASES = """
    SELECT tenant_id, id, kind, run_id, claim_token
    FROM fcon.task
    WHERE state = 'claimed' AND lease_ends_at < statement_timestamp()
"""

# The sweeper's scan for the plan task of each flow's (and slice's, and kind's: polls and
# comparisons queue apart) oldest queued run still waiting for its predecessor run (the overlap
# queue), when no run of its flow, slice and kind is running or queued before it:
# the earlier run's end missed waking it. Params: none.
_MISSED_RUN_WAKES = """
    SELECT plan.tenant_id, plan.id, plan.kind, plan.run_id
    FROM fcon.task AS plan
    JOIN fcon.run AS run ON run.tenant_id = plan.tenant_id AND run.id = plan.run_id
    WHERE plan.kind = 'plan' AND plan.state = 'waiting' AND plan.waiting_reason = 'predecessor'
        AND run.state = 'queued'
        AND NOT EXISTS (
            SELECT FROM fcon.run AS earlier
            WHERE earlier.tenant_id = run.tenant_id AND earlier.flow_id = run.flow_id
                AND earlier.slice IS NOT DISTINCT FROM run.slice AND earlier.is_comparison = run.is_comparison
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
# A flow whose dataset declares a full comparison (its definition at the flow's package version has
# `compare`) gives a comparison entry too, `is_comparison`, whose schedule is the dataset's
# `full-comparison-schedule` in force, the operator's else the code's, in place of the flow's; the
# flow's other settings apply to it, and it is there whatever the flow's own schedule
# (several-triggers, design decision 2).
# A flow that waits for its data (its definition's `ready`) is never an entry, whatever its schedule.
# Params: none.
_SCHEDULED_FLOWS = """
    WITH flow AS (
        SELECT flow.tenant_id, flow.id AS flow_id, flow.package_version_id, version.version AS package_version,
            code.definition,
            -- Later wins: the code's flow settings, the operator's
            coalesce(code.definition -> 'settings', '{}'::jsonb) AS code_settings,
            coalesce(operator.chosen, '{}'::jsonb) AS operator_settings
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
        -- A flow that waits for its data runs when its period is ready, never on a schedule (review D19).
        WHERE flow.kind = 'flow' AND flow.is_in_code AND jsonb_typeof(code.definition -> 'ready') IS DISTINCT FROM 'object'
    ),
    entry AS (
        SELECT flow.tenant_id, flow.flow_id, flow.package_version,
            -- The table gives each store's default; an operator's overrides it (the owner, 13-Dec-2026).
            flow.code_settings
                || CASE WHEN jsonb_typeof(row_.value -> 'schedule') = 'string'
                    THEN jsonb_build_object('schedule', row_.value -> 'schedule') ELSE '{}'::jsonb END
                || flow.operator_settings AS chosen,
            row_.value -> 'values' AS slice, false AS is_comparison, row_.ordinality
        FROM flow
        LEFT JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(flow.definition -> 'slices') = 'array' THEN flow.definition -> 'slices' END
        ) WITH ORDINALITY AS row_ (value, ordinality) ON true
        UNION ALL
        SELECT flow.tenant_id, flow.flow_id, flow.package_version,
            flow.code_settings || flow.operator_settings || jsonb_build_object(
                'schedule', coalesce(comparison.value, dataset_code.definition -> 'settings' ->> 'full-comparison-schedule')
            ) AS chosen,
            NULL AS slice, true AS is_comparison, NULL AS ordinality
        FROM flow
        JOIN fcon.catalog_entry AS dataset
            ON dataset.tenant_id = flow.tenant_id AND dataset.kind = 'dataset'
                AND dataset.name = flow.definition ->> 'dataset'
        JOIN fcon.catalog_definition AS dataset_code
            ON dataset_code.tenant_id = flow.tenant_id AND dataset_code.package_version_id = flow.package_version_id
                AND dataset_code.entry_id = dataset.id
        LEFT JOIN fcon.operator_setting AS comparison
            ON comparison.tenant_id = flow.tenant_id AND comparison.entry_id = dataset.id
                AND comparison.setting = 'full-comparison-schedule' AND comparison.value IS NOT NULL
        WHERE jsonb_typeof(dataset_code.definition -> 'compare') = 'object'
    )
    SELECT tenant_id, flow_id, package_version, chosen, slice, is_comparison
    FROM entry
    WHERE coalesce(chosen ->> 'schedule', 'none') <> 'none'
    ORDER BY tenant_id, flow_id, is_comparison, ordinality
"""

# A worker's claim of a connection's test asked for on its page (run-actions, design decision 3):
# the oldest request for a package version the worker hosts (two lists of equal length, `packages`
# and `versions`), of `hosted_tenant`, the worker's own, only: two tenants may hold the same package
# and number with other code, and a test runs the code with its tenant's secrets (package-switch,
# decision 2); queued, or claimed by a worker whose lease, by the database's clock (ADR 0029), ran
# out. Locked with SKIP LOCKED, so two workers never take the same one; set claimed with the
# caller's new token and a lease. A worker's own move, as the engine's claim: no audit record. The
# open requests' unique index, partial, holds only the rows this scans.
# Params: packages, versions, hosted_tenant, claim_token, lease, now, actor.
_CONNECTION_TEST_CLAIM = """
    WITH chosen AS (
        SELECT tenant_id, id
        FROM fcon.connection_test_request
        WHERE state <> 'done' AND (state = 'queued' OR lease_ends_at < statement_timestamp())
            AND tenant_id = %(hosted_tenant)s::text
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

# The sweeper's scan for the child routes with records waiting for their parent (deliveries, decision 8):
# each route still in the code once (one that left keeps its records until it comes back, which
# replaces them). `fcon_server.delivery.parents.expire_waiting_children` sets aside, in the route's
# tenant, those past its wait limit. Params: none.
_CHILDREN_WAITING_FOR_PARENTS = """
    SELECT DISTINCT waiting.tenant_id, waiting.route_id
    FROM fcon.waiting_record AS waiting
    JOIN fcon.catalog_entry AS route ON route.tenant_id = waiting.tenant_id AND route.id = waiting.route_id
    WHERE waiting.waits_for = 'parent' AND waiting.state = 'waiting' AND route.is_in_code
"""

# The sweeper's scan for pushed slices with events ready to seal and no event seal open
# (events-and-readiness, task 3.5): a flow switched on again, or a seal task lost. A comparison's seal
# never takes events (newest-version-wins, decision 5). Each slice once, with its dataset's full
# name. Params: none.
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
                AND task.is_hosted AND task.state IN ('queued', 'waiting', 'claimed')
        )
"""

# The sweeper's safety net for a delivery's missed wake-up (#202 group 3, #254): a deliver task parked for its
# predecessor for half a minute or more, whose delivery nothing holds up now, by `order.start`'s rule (an
# earlier one of its route and slice not done, or another applying; one applying waits for none but another).
# Params: `now`, the store's clock.
_MISSED_DELIVERY_WAKES = """
    SELECT task.tenant_id, task.id, task.row_version
    FROM fcon.task AS task
    JOIN fcon.delivery AS delivery ON delivery.tenant_id = task.tenant_id AND delivery.id = task.delivery_id
    WHERE task.kind = 'deliver' AND task.state = 'waiting' AND task.waiting_reason = 'predecessor'
        AND task.updated_at <= %(now)s - interval '30 seconds'
        AND NOT EXISTS (
            SELECT FROM fcon.delivery AS ahead
            WHERE ahead.tenant_id = delivery.tenant_id AND ahead.route_id = delivery.route_id
                AND ahead.partition_id = delivery.partition_id AND ahead.id <> delivery.id
                AND (
                    ((ahead.commit_number, ahead.id) < (delivery.commit_number, delivery.id)
                        AND ahead.state NOT IN ('applied', 'skipped', 'superseded', 'reversed', 'lost')
                        AND delivery.state <> 'applying')
                    OR ahead.state = 'applying'
                )
        )
"""

# The leader's tick's scan for budgets with a waiter whose window has ended (call-budgets, design
# decision 8): each tenant's budget once. `fcon_server.budgets.waits` wakes each budget's due waiters
# in that tenant, rechecking each as still due. Params: none.
_DUE_BUDGET_WAITS = """
    SELECT DISTINCT tenant_id, waits_for_budget AS budget
    FROM fcon.task
    WHERE state = 'waiting' AND waiting_reason = 'budget' AND not_before <= statement_timestamp()
"""

# The sweeper's scans for registry uploads left incomplete for more than a day, by the database's
# clock (package-registry, design decision 8): versions, with their package's name, and files no
# version names. Each reads the partial index of its incomplete rows. Params: none.
_INCOMPLETE_VERSIONS = """
    SELECT version.tenant_id, version.id, package.name AS package, version.version
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.state = 'incomplete' AND version.updated_at < statement_timestamp() - interval '1 day'
"""
_INCOMPLETE_FILES = """
    SELECT file.tenant_id, file.sha256
    FROM fcon.stored_file AS file
    WHERE NOT file.is_complete AND file.updated_at < statement_timestamp() - interval '1 day'
        AND NOT EXISTS (
            SELECT FROM fcon.published_version AS version
            WHERE version.tenant_id = file.tenant_id AND version.checksum = file.sha256
        )
"""

# A worker's claim of an install (package-install, design decision 2): any worker takes the oldest
# open request of any tenant, queued or claimed by a worker whose lease ran out, locked with SKIP
# LOCKED so two claims never take the same; it gets the caller's token, a lease by the database's
# clock (ADR 0029) and one more try. Params: claim_token, lease, now, actor.
_INSTALL_CLAIM = """
    WITH chosen AS (
        SELECT tenant_id, id
        FROM fcon.install_request
        WHERE state <> 'done' AND (state = 'queued' OR (state = 'claimed' AND lease_ends_at < statement_timestamp()))
        ORDER BY created_at, id
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    UPDATE fcon.install_request AS request
    SET state = 'claimed', claim_token = %(claim_token)s, lease_ends_at = statement_timestamp() + %(lease)s,
        tries = request.tries + 1, updated_at = %(now)s, updated_by = %(actor)s, row_version = request.row_version + 1
    FROM chosen
    WHERE request.tenant_id = chosen.tenant_id AND request.id = chosen.id
    RETURNING request.tenant_id, request.id, request.version_id, request.tries, request.claim_token, request.row_version
"""

# The sweeper's scan of installs a worker answered and no one has finished yet (package-install,
# design decision 3): read from the partial index of open requests. Params: none.
_ANSWERED_INSTALLS = """
    SELECT tenant_id, id FROM fcon.install_request WHERE state <> 'done' AND state = 'answered'
"""

# A worker's check of its cache (package-install, design decision 8): for each version whose file
# has one of `checksums`, in any tenant, whether it is installed, and whether an open install or an
# unfinished task of its version (queued, claimed or waiting) needs it. Params: checksums.
_KEPT_ENVIRONMENTS = """
    SELECT version.tenant_id, version.checksum, version.installed_at IS NOT NULL AS is_installed,
        (
            EXISTS (
                SELECT FROM fcon.install_request AS request
                WHERE request.tenant_id = version.tenant_id AND request.version_id = version.id
                    AND request.state <> 'done'
            )
            OR EXISTS (
                SELECT FROM fcon.task AS task
                JOIN fcon.catalog_entry AS flow ON flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
                WHERE task.tenant_id = version.tenant_id AND task.state IN ('queued', 'claimed', 'waiting')
                    AND task.package_version = version.version AND flow.package = package.name
            )
        ) AS is_needed
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.checksum = ANY(%(checksums)s::text[])
"""

# The rows holding a value sealed, or a refresh token hashed, under another key than the current one
# (`fcon_server.resealing`): their table and id, never what they hold. Params: key_id.
_SEALED_UNDER_ANOTHER_KEY = """
    SELECT tenant_id, 'connection_secret' AS kind, id FROM fcon.connection_secret WHERE key_id <> %(key_id)s
    UNION ALL
    SELECT tenant_id, 'connection_token', id FROM fcon.connection_token
    WHERE access_key_id <> %(key_id)s OR refresh_key_id <> %(key_id)s OR refresh_hash_key_id <> %(key_id)s
    UNION ALL
    SELECT tenant_id, 'package_index', id FROM fcon.package_index WHERE password_key_id <> %(key_id)s
    ORDER BY tenant_id, kind, id
"""

STATEMENTS: Mapping[AcrossTenants, LiteralString] = {
    "claim": _CLAIM,
    "expired_leases": _EXPIRED_LEASES,
    "missed_run_wakes": _MISSED_RUN_WAKES,
    "ended_day_runs": _ENDED_DAY_RUNS,
    "scheduled_flows": _SCHEDULED_FLOWS,
    "connection_test_claim": _CONNECTION_TEST_CLAIM,
    "readiness_flows": _READINESS_FLOWS,
    "missing_seal_tasks": _MISSING_SEAL_TASKS,
    "missed_delivery_wakes": _MISSED_DELIVERY_WAKES,
    "children_waiting_for_parents": _CHILDREN_WAITING_FOR_PARENTS,
    "due_budget_waits": _DUE_BUDGET_WAITS,
    "incomplete_versions": _INCOMPLETE_VERSIONS,
    "incomplete_files": _INCOMPLETE_FILES,
    "install_claim": _INSTALL_CLAIM,
    "answered_installs": _ANSWERED_INSTALLS,
    "kept_environments": _KEPT_ENVIRONMENTS,
    "sealed_under_another_key": _SEALED_UNDER_ANOTHER_KEY,
}
