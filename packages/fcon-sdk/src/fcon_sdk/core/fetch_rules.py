"""What a source that can't fetch one record by its key may not do (newest-version-wins, design decision 6).

Without `fetch` nothing can settle a copy the hub isn't sure of, so pushed data is never compared
with a full list on a schedule: `fcon check` refuses such a flow (`comparisons_without_fetch`),
and the hub's plan of one published earlier, or given a schedule by an operator, fails for good
with the same words (`comparison_without_fetch`), while its events go on. A dataset read in full
by such a source keeps what its list no longer has, so `fcon check` warns of it
(`full_reads_without_fetch`, decision 7).
"""

from collections.abc import Sequence

from fcon_sdk.change_detection import Events, Full
from fcon_sdk.connectors import implements
from fcon_sdk.declarations import Dataset, Flow
from fcon_sdk.errors import FlowCodeError


def comparison_without_fetch(flow: str, dataset: str) -> FlowCodeError:
    """The refusal of the flow `flow`, which compares the pushed dataset `dataset` on a schedule without `fetch`."""
    return FlowCodeError(
        "comparison-without-fetch",
        f"flow {flow}",
        f"the flow {flow} compares the pushed dataset {dataset} on a schedule, and its source can't fetch a record by"
        " its key",
        "Add fetch(ctx, keys) to the source, or take the flow's schedule away.",
    )


def comparisons_without_fetch(flows: Sequence[Flow]) -> list[FlowCodeError]:
    """The refusal of each flow with a schedule over a pushed dataset whose source lists its records but can't fetch one."""
    refused: list[FlowCodeError] = []
    for flow in flows:
        source = flow.dataset.first_source
        if (
            flow.schedule is not None
            and isinstance(flow.dataset.change, Events)
            and implements(source, "list_all")
            and not implements(source, "fetch")
        ):
            refused.append(comparison_without_fetch(flow.name, flow.dataset.name))
    return refused


def full_reads_without_fetch(datasets: Sequence[Dataset]) -> list[FlowCodeError]:
    """A warning for each dataset read in full whose source can't fetch a record by its key: it never deletes."""
    return [
        FlowCodeError(
            "full-read-without-fetch",
            f"dataset {dataset.name}",
            f"a record a full read of {dataset.name} no longer finds is kept, as its source can't fetch a record by"
            " its key",
            "Add fetch(ctx, keys) to the source, so the hub can ask for a record the list left out and delete it.",
        )
        for dataset in datasets
        if isinstance(dataset.change, Full) and not implements(dataset.first_source, "fetch")
    ]
