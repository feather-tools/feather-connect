"""A list of the API's, page by page: each page asked for once, its records found, until the last (design decision 5).

`RecordList` is what a flow says of a list: its path, where the records are in an answer, their key
and how pages follow. `pages_from` makes the calls. It never takes an answer it doesn't understand
for the end, and never goes on for ever: a page asked for before, a page that gives an earlier
one's records again (even as the last, but for a counted list's last given again), a page whose
records have no key, and `PAGES_WITHOUT_NEW` pages in a row that bring nothing new each fail the read.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from fcon_connector_http.answers import NO_CONTENT, Answer, answer_in, key_in, says_more, value_at
from fcon_connector_http.calls import Api, Request
from fcon_connector_http.pages import OnePage, Pages
from fcon_connector_http.refusals import NOT_FOUND, is_not_there, is_success, refused_call
from fcon_sdk.changes import Fail, Record
from fcon_sdk.errors import FlowCodeError

type FindRecords = Callable[[Answer], Iterable[Record]]

PAGES_WITHOUT_NEW = 20  # pages in a row that may bring no new record while the API says there are more


@dataclass(frozen=True)
class RecordList:
    """A list as a flow describes it, at `path`; `records` is a dotted place, a function, or None for the answer itself."""

    path: str
    key: str
    records: str | FindRecords | None
    pages: Pages

    def pages_from(self, api: Api, params: Mapping[str, object]) -> Iterator[Answer]:
        """The answer of each page, its records found, until the last; of a counted list, until one with none or the last again.

        Raises `Fail` for a page that can't be read or brings nothing new, and `Retry` for one that may pass.
        """
        request: Request | None = self.pages.start(Request(api.url(self.path), params))
        asked: set[str] = set()
        keys: set[str] = set()
        given: list[frozenset[str]] = []  # the keys of each page
        earlier: set[frozenset[str]] = set()  # the keys of each page before the last, to find one given again
        before: Answer | None = None
        without_new = 0
        while request is not None:
            asked.add(request.address)
            answer = self._page(api, request, len(asked))
            given.append(self._keys_of(answer, len(asked)))
            is_last_again = self._is_last_again(given)
            following = None if is_last_again else self.pages.next(request, answer)
            without_new = 0 if given[-1] - keys else without_new + 1
            if following is None:
                if not is_last_again:
                    self._refuse_given_again(given, earlier)
                self._refuse_more(answer, before)
            elif following.address in asked:
                raise Fail(f"{self.pages.again} came back a second time, reading {self.path}")
            else:
                self._refuse_nothing_new(given, earlier, without_new)
            keys |= given[-1]
            earlier.add(given[-1])
            yield answer
            request, before = following, answer

    def first_page(self, api: Api, params: Mapping[str, object]) -> tuple[Record, ...]:
        """The records of the list's first page alone; raises `Fail` for an empty one that others follow: it proves nothing."""
        pages = self.pages_from(api, params)
        first = next(pages).records
        if not first and next(pages, None) is not None:
            raise Fail(f"page 1 of {self.path} is empty, and more pages follow")
        return first

    def _page(self, api: Api, request: Request, number: int) -> Answer:
        """The answer of one page, its records found.

        A page past the first of a counted list that the API says is not there is one with no records.
        Any other refusal, or a passing error, names the page and the status.
        """
        what = f"page {number} of {self.path}"
        answer = api.read(request.address, what)
        if number > 1 and self.pages.is_counted and is_not_there(answer, what):
            return Answer(answer.status, answer.headers, None)
        if not is_success(answer):
            raise refused_call(answer, what)
        read = answer_in(answer, self.path)
        return replace(read, records=self._found(read))

    def _is_last_again(self, given: Sequence[frozenset[str]]) -> bool:
        """Whether the API gave the last page of a counted list again, as some do for any later number.

        Only from the third page on: a second like the first may be an API that ignores the page asked for.
        """
        return self.pages.is_counted and len(given) > 2 and given[-1] == given[-2]

    def _found(self, answer: Answer) -> tuple[Record, ...]:
        """The records in an answer, none for "no content" or null at their place; raises `Fail` when there is no list of them."""
        if answer.status == NO_CONTENT:
            return ()
        if callable(self.records):
            given = cast(object, self.records(answer))  # the flow's code may not be type-checked
            is_list = isinstance(given, Iterable) and not isinstance(given, str | Mapping)
        else:
            body = cast(object, answer.body)
            given = body if self.records is None else value_at(body, self.records)
            if given is None:
                return ()
            is_list = isinstance(given, list)
        if not is_list:
            raise Fail(self._no_list())
        found = tuple(cast(Iterable[object], given))
        if not all(isinstance(record, Mapping) for record in found):
            raise Fail(f"the answer of {self.path} holds a record that is not an object")
        return cast(tuple[Record, ...], found)

    def _no_list(self) -> str:
        """Why an answer has no list of records, by where the flow says it is."""
        if callable(self.records):
            return f"the flow's function gave no list of records for the answer of {self.path}"
        if self.records is None:
            return f"the answer of {self.path} is not a list: say where in it the records are"
        return f'the answer of {self.path} has no list at "{self.records}"'

    def _keys_of(self, answer: Answer, number: int) -> frozenset[str]:
        """The keys of a page's records; raises `Fail` when it has records and none has a key: `key=` is hardly right."""
        keys = frozenset(key for record in answer.records if (key := key_in(record, self.key)) is not None)
        if answer.records and not keys:
            raise Fail(f'no record on page {number} of {self.path} has the field "{self.key}": check key=')
        return keys

    def _refuse_nothing_new(
        self, given: Sequence[frozenset[str]], earlier: set[frozenset[str]], without_new: int
    ) -> None:
        """Raises `Fail` for a page that gives the records of an `earlier` one again, or the last of too many with no new one."""
        self._refuse_given_again(given, earlier)
        if without_new >= PAGES_WITHOUT_NEW:
            raise Fail(
                f"{without_new} pages of {self.path} in a row brought no record not read before, and the list goes on"
            )

    def _refuse_given_again(self, given: Sequence[frozenset[str]], earlier: set[frozenset[str]]) -> None:
        """Raises `Fail` for a page that gives the records of an `earlier` one again: the API is not moving on."""
        if given[-1] and given[-1] in earlier:
            raise Fail(f"page {len(given)} of {self.path} gave the same records as an earlier one")

    def _refuse_more(self, last: Answer, before: Answer | None) -> None:
        """Raises `Fail` when the last page the flow's way finds says there is another.

        In a counted list, the page before it may say so too, unless the last was given, empty: some
        APIs say "more" of every full page, and their empty page is the end.
        """
        is_given_empty = last.status not in NOT_FOUND and not last.records
        ends = (last, before) if self.pages.is_counted and before is not None and not is_given_empty else (last,)
        if self.pages.finds_all or not any(says_more(answer) for answer in ends):
            return
        if isinstance(self.pages, OnePage):
            raise Fail(f"the answer of {self.path} has more pages, and the flow names no way they follow")
        raise Fail(
            f"the answer of {self.path} has more pages, and the way the flow names did not find the next: "
            "check its pages="
        )


def checked_records(records: Any) -> str | FindRecords | None:  # Any: the flow's code may not be type-checked
    """Where the flow says the records are; raises `FlowCodeError` for neither a place nor a function."""
    if records is None or callable(records) or (isinstance(records, str) and records):
        return cast(str | FindRecords | None, records)
    raise FlowCodeError(
        "bad-records",
        "records",
        f"{records!r} is no place in an answer",
        'Give a dotted place such as "data.orders", a function of the answer, or leave it out for an answer that is the list.',
    )
