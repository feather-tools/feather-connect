"""The search before a create: whether the API has a record already (design decision 6, `SearchFirst`).

Only a clear answer counts. The record is there when exactly one of those found has its key in the
field the flow names; it is not there for the API's "not found", null or an empty list. Anything
else sets the record aside: taken for "not there", it would make a second one.
"""

from collections.abc import Mapping
from typing import cast

from fcon_connector_http.answers import MISSING, answer_in, says_more, text_of, value_at
from fcon_connector_http.calls import KEY, Api, filled
from fcon_connector_http.refusals import SetAside, is_not_there, is_success, refused_write
from fcon_connector_http.repeats import SearchFirst
from fcon_sdk.changes import Record


def found_first(search: SearchFirst, api: Api, key: str, key_field: str) -> Record | None:
    """The record the API has with `key` in the search's field, else `key_field`; None when it has none.

    Raises `SetAside` for an answer that doesn't say, and `Fail` for one about the call itself.
    """
    what, field = f"GET {search.find}", search.key or key_field
    answer = api.get(api.url(filled(search.find, KEY, key)))
    if is_not_there(answer, what):
        return None
    if not is_success(answer):
        raise refused_write(answer, what, names_the_record=True)
    read = answer_in(answer, search.find)
    given = read.body if search.records is None else value_at(read.body, search.records)
    is_empty = given is None or given == []
    if says_more(read):  # what another page holds is not known: another with the key, or the only one
        raise SetAside(
            f"the search {what} gave {'an empty' if is_empty else 'one'} page and says there are more: "
            "give one that finds one record"
        )
    if is_empty:
        return None
    if given is MISSING:
        raise SetAside(f'the answer of the search {what} has no records at "{search.records}": check records=')
    records = cast(list[object], given) if isinstance(given, list) else [given]
    found = [cast(Record, each) for each in records if _has(each, field, key)]
    if len(found) != 1:
        raise SetAside(
            f'the search {what} found {len(found) or "no"} records with its key in "{field}", and {len(records)} in '
            "all, so it is not known which is this one: check records= and key= of SearchFirst"
        )
    return found[0]


def _has(record: object, field: str, key: str) -> bool:
    """Whether what a search found is a record with `key` in its `field`."""
    return isinstance(record, Mapping) and text_of(value_at(cast(Record, record), field)) == key
