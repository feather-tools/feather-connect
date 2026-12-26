"""What a side's card and form print in the cases the HTTP package's own choice never has (spec: sign-in-choice)."""

from datetime import UTC, datetime
from typing import Literal

import pytest
from choice_kit import connector

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2, SignInChoice
from fcon_server.connections.named import merged
from fcon_server.connections.shown_values import ShownSecret, ShownSetting, Source
from fcon_server.connections.sides_shown import ShownSide, shown_sides
from fcon_server.side_views import SideAsked, Typed, sides_part

AT = datetime(2026, 12, 26, 9, 12, 40, tzinfo=UTC)


class PlainSettings(fc.Settings):
    """A web API signed in to with client details alone: no scope, and no choice of how they are sent."""

    sign_in: Literal["client_details"]
    base_url: str
    token_url: str
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")


PLAIN = SignInChoice(
    kinds={
        "client_details": OAuth2(
            grant="client_credentials",
            token_url="token_url",
            client_id="client_id",
            client_secret="client_secret",
            base_url="base_url",
        )
    }
)


def sides(**values: str) -> tuple[ShownSide, ...]:
    """Both sides of a connection that only a dataset reads through, its read side holding `values`, no secret."""
    [named] = merged([("shop-flows.orders", {"source": connector("read", PlainSettings, PLAIN)})]).values()
    given = {f"read.{name}": value for name, value in values.items()}
    settings = [
        ShownSetting(name, given[name], Source.OPERATOR, "user:42", AT, 1)
        if name in given
        else ShownSetting(name, None, Source.NOT_SET, None, None, 0)
        for name in named.settings
    ]
    secrets = [ShownSecret(name, False, None, None, 0) for name in named.secrets]
    return shown_sides(named, settings, secrets)


def test_a_side_nothing_uses_says_so():
    [_, write] = sides_part(sides(), "/connections/shop-api", SideAsked()).cards

    assert write.waiting == "Nothing delivers through this side yet."


def test_a_kind_with_no_scope_and_one_way_to_send_its_details_asks_for_neither():
    form = sides_part(sides(), "/connections/shop-api", SideAsked("read")).form
    assert form is not None

    [kind] = form.kinds
    labels = [each.label for row in kind.rows for each in row]
    assert labels == ["Token address", "Client id", "Client secret"]


@pytest.mark.parametrize(
    ("is_changed", "posted"), [(False, 3), (True, 1)], ids=["refused-for-its-values", "changed-by-someone-else"]
)
def test_a_form_opened_again_posts_the_versions_first_read_until_a_change_is_shown(*, is_changed: bool, posted: int):
    """A change made since the page was read is refused at the next Save too, unless this answer shows it."""
    typed = Typed("client_details", {"version.client_id": "3"})

    form = sides_part(sides(client_id="feather"), "/x", SideAsked("read", typed, is_changed=is_changed)).form
    assert form is not None

    assert dict(form.versions)["version.client_id"] == posted


def test_an_oauth2_side_that_lacks_a_value_is_not_ready_and_names_no_state():
    [read, _] = sides_part(
        sides(sign_in="client_details", client_id="feather"), "/connections/shop-api", SideAsked()
    ).cards

    lines = [(row.label, row.value or row.badge) for row in read.rows]
    assert (read.badge, lines) == (
        "Not ready",
        [
            ("Signs in with", "OAuth2, client details"),
            ("Address", "Not set"),
            ("Token address", "Not set"),
            ("Client id", "feather"),
            ("Client secret", "Not set"),
        ],
    )
