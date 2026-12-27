"""A dataset's settings in force, as a worker's task reads them: the operator's, else the code's, else the product's defaults."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from fcon_server.catalog.known_settings import Kind, length_of, setting_named
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Chosen:
    """A dataset's settings chosen, the code's with the operator's over them."""

    chosen: dict[str, str]


_SETTINGS = """
    SELECT coalesce(code.definition -> 'settings', '{}'::jsonb) || coalesce(operator.chosen, '{}'::jsonb) AS chosen
    FROM fcon.catalog_entry AS dataset
    JOIN fcon.catalog_definition AS code
        ON code.tenant_id = dataset.tenant_id AND code.package_version_id = dataset.package_version_id
            AND code.entry_id = dataset.id
    LEFT JOIN LATERAL (
        SELECT jsonb_object_agg(setting.setting, setting.value) AS chosen
        FROM fcon.operator_setting AS setting
        WHERE setting.tenant_id = %(tenant_id)s AND setting.entry_id = dataset.id AND setting.value IS NOT NULL
    ) AS operator ON true
    WHERE dataset.tenant_id = %(tenant_id)s AND code.tenant_id = %(tenant_id)s AND dataset.id = %(dataset_id)s
"""


def dataset_settings(tx: Transaction, dataset_id: UUID) -> Callable[[str], str]:
    """The dataset's settings in force, given by name, such as `look-back`, as the setting spells its value."""
    found = tx.fetch_one(_Chosen, _SETTINGS, {"dataset_id": dataset_id})
    chosen_values = {} if found is None else found.chosen

    def value(name: str) -> str:
        """The value in force of the setting `name`."""
        return chosen_values.get(name, setting_named(Kind.DATASET, name).default)

    return value


@dataclass(frozen=True)
class FetchSettings:
    """The dataset's fetch settings in force: keys per batch, tries of crashes, the time limit, how long to retry.

    `retry_for` stays as the setting spells it, such as `7d`, for the reason of a record set aside.
    """

    batch_size: int
    tries: int
    time_limit: timedelta
    retry_for: str


def fetch_settings(tx: Transaction, dataset_id: UUID) -> FetchSettings:
    """The dataset's fetch settings in force: the operator's, else the code's, else the product's defaults."""
    value = dataset_settings(tx, dataset_id)
    return FetchSettings(
        int(value("fetch-batch-size")),
        int(value("fetch-tries")),
        length_of(value("fetch-time-limit")),
        value("retry-for"),
    )
