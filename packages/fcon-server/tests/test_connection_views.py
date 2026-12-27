"""What the Connections pages print (connection-pages, design decisions 2 and 4).

The list's counts and last test; a setting's source; a secret's state; which form a row opens,
with the version it read; the notice after a change; never a secret's value.
"""

from dataclasses import replace
from datetime import UTC, datetime

from fcon_sdk.boundary.self_check import CheckLine
from fcon_server.connection_views import (
    Asked,
    SignInLine,
    connection_view,
    list_view,
)
from fcon_server.connections.shown_values import ShownSecret, ShownSetting, Source
from fcon_server.connections.sign_in_shown import ShownSignIn
from fcon_server.connections.viewing import LastTest, ShownConnection
from fcon_server.run_views import Who

WHO = Who("staging", "olive", "operator")
AT = datetime(2026, 12, 14, 9, 0, 12, tzinfo=UTC)
ADDRESS = "https://erp.example.test/api"


def a_setting(
    name: str = "base_address",
    value: str | None = ADDRESS,
    source: Source = Source.CODE,
    version: int = 0,
    *,
    has_default: bool = True,
) -> ShownSetting:
    by, at = ("user:42", AT) if source is Source.OPERATOR else (None, None)
    return ShownSetting(name, value, source, by, at, version, has_default)


def a_connection(
    settings: tuple[ShownSetting, ...] = (a_setting(),),
    secrets: tuple[ShownSecret, ...] = (ShownSecret("erp-api-key", False, None, None, 0),),
    last_test: LastTest | None = None,
    *,
    is_in_code: bool = True,
) -> ShownConnection:
    users = ("shop-flows.prices",) if is_in_code else ()
    return ShownConnection("erp-prices", users, is_in_code, settings, secrets, last_test)


# -- the list --------------------------------------------------------------------------


def test_the_list_counts_what_is_set() -> None:
    shown = a_connection((a_setting(), a_setting("client_id", None, Source.NOT_SET)))

    line = list_view(WHO, [shown]).lines[0]

    assert (line.settings, line.secrets) == ("1 of 2 set", "0 of 1 set")


def test_the_list_links_each_connection_to_its_page() -> None:
    line = list_view(WHO, [a_connection()]).lines[0]

    assert (line.name, line.href, line.used_by) == ("erp-prices", "/connections/erp-prices", "shop-flows.prices")


def test_a_connection_never_tested_says_so() -> None:
    assert list_view(WHO, [a_connection()]).lines[0].last_test == "No test yet"


def test_a_passed_test_says_ok_and_when() -> None:
    shown = a_connection(last_test=LastTest(True, None, "user:42", AT))

    assert list_view(WHO, [shown]).lines[0].last_test == "OK 2026-12-14 09:00:12 UTC"


def test_a_failed_test_says_when_and_why() -> None:
    shown = a_connection(last_test=LastTest(False, "the ERP refused the key", "user:42", AT))

    assert list_view(WHO, [shown]).lines[0].last_test == "Failed 2026-12-14 09:00:12 UTC: the ERP refused the key"


def test_a_connection_the_code_no_longer_names_is_flagged_in_the_list() -> None:
    assert list_view(WHO, [a_connection(is_in_code=False)]).lines[0].used_by == "no longer in the code"


def test_an_empty_list_has_no_line() -> None:
    assert list_view(WHO, []).lines == ()


def test_the_sidebar_marks_connections_as_the_page_shown() -> None:
    groups = list_view(WHO, []).shell.groups

    assert [item.text for group in groups for item in group.items if item.is_current] == ["Connections"]


# -- a connection's settings ----------------------------------------------------------------


def test_a_value_from_the_code_says_code() -> None:
    line = connection_view(WHO, a_connection(), Asked()).settings[0]

    assert (line.value, line.source) == (ADDRESS, "code")


def test_an_operator_s_value_says_who_and_when() -> None:
    shown = a_connection((a_setting(source=Source.OPERATOR, version=1),))

    assert connection_view(WHO, shown, Asked()).settings[0].source == "operator: user:42, 2026-12-14 09:00:12 UTC"


def test_a_setting_without_a_value_says_not_set() -> None:
    line = connection_view(WHO, a_connection((a_setting(value=None, source=Source.NOT_SET),)), Asked()).settings[0]

    assert (line.value, line.source) == ("", "not set")


def test_each_setting_has_an_edit_link_to_its_form() -> None:
    assert (
        connection_view(WHO, a_connection(), Asked()).settings[0].edit_href
        == "/connections/erp-prices?edit=base_address"
    )


def test_no_edit_form_is_open_unless_asked() -> None:
    assert connection_view(WHO, a_connection(), Asked()).settings[0].editing is None


def test_the_edit_form_asked_for_posts_the_version_read() -> None:
    shown = a_connection((a_setting(source=Source.OPERATOR, version=3),))

    form = connection_view(WHO, shown, Asked(edit="base_address")).settings[0].editing

    assert form is not None
    assert (form.action, form.version, form.value) == ("/connections/erp-prices/settings/base_address", 3, ADDRESS)


def test_an_edit_form_opened_again_keeps_what_was_typed_and_the_version_first_read() -> None:
    shown = a_connection((a_setting(source=Source.OPERATOR, version=3),))

    form = (
        connection_view(WHO, shown, Asked(edit="base_address", typed="https://x.example.test", version=2))
        .settings[0]
        .editing
    )

    assert form is not None and (form.value, form.version) == ("https://x.example.test", 2)


def test_only_an_operator_s_value_can_be_cleared() -> None:
    from_code = connection_view(WHO, a_connection(), Asked()).settings[0]
    from_operator = connection_view(WHO, a_connection((a_setting(source=Source.OPERATOR, version=4),)), Asked())

    clear = from_operator.settings[0].clear
    assert from_code.clear is None
    assert clear is not None and (clear.action, clear.version) == ("/connections/erp-prices/settings/base_address", 4)


# -- a connection's secrets -----------------------------------------------------------------


def test_a_secret_never_set_says_not_set_with_a_set_link() -> None:
    line = connection_view(WHO, a_connection(), Asked()).secrets[0]

    assert (line.state, line.changed, line.open.text) == ("Not set", "", "Set")
    assert line.open.href == "/connections/erp-prices?secret=erp-api-key"


def test_a_set_secret_says_who_and_when_with_a_replace_link() -> None:
    shown = a_connection(secrets=(ShownSecret("erp-api-key", True, "user:42", AT, 1),))

    line = connection_view(WHO, shown, Asked()).secrets[0]

    assert (line.state, line.changed, line.open.text) == ("Set", "user:42, 2026-12-14 09:00:12 UTC", "Replace")


def test_the_secret_form_asked_for_posts_the_version_read() -> None:
    shown = a_connection(secrets=(ShownSecret("erp-api-key", True, "user:42", AT, 2),))

    form = connection_view(WHO, shown, Asked(secret="erp-api-key")).secrets[0].editing

    assert form is not None and (form.action, form.version) == ("/connections/erp-prices/secrets/erp-api-key", 2)


# -- the page around them ----------------------------------------------------------------------


def test_the_page_says_which_value_was_changed() -> None:
    assert (
        connection_view(WHO, a_connection(), Asked(changed="base_address")).notice
        == "Saved the change to base_address."
    )


def test_a_change_notice_names_only_a_value_of_the_connection() -> None:
    assert connection_view(WHO, a_connection(), Asked(changed="Call 555 now")).notice is None


def test_a_refusal_is_shown_as_said() -> None:
    assert connection_view(WHO, a_connection(), Asked(), refused="no reason").alert == "no reason"


def test_a_connection_the_code_no_longer_names_says_so() -> None:
    assert connection_view(WHO, a_connection(is_in_code=False), Asked()).used_by == "no longer in the code"


def test_the_page_is_under_connections_in_the_crumbs() -> None:
    crumbs = connection_view(WHO, a_connection(), Asked()).shell.crumbs

    assert [(crumb.text, crumb.href) for crumb in crumbs] == [
        ("Connections", "/connections"),
        ("erp-prices", "/connections/erp-prices"),
    ]


def test_an_open_form_s_cancel_leads_back_to_the_page() -> None:
    shown = a_connection(secrets=(ShownSecret("erp-api-key", True, "user:42", AT, 2),))

    view = connection_view(WHO, shown, Asked(edit="base_address", secret="erp-api-key"))

    editing, secret = view.settings[0].editing, view.secrets[0].editing
    assert editing is not None and secret is not None
    assert (editing.cancel_href, secret.cancel_href) == ("/connections/erp-prices", "/connections/erp-prices")


def test_each_clear_form_s_reason_has_an_id_of_its_own() -> None:
    settings = (a_setting(source=Source.OPERATOR), a_setting("client_id", "c-1", Source.OPERATOR))

    clears = [line.clear for line in connection_view(WHO, a_connection(settings), Asked()).settings]

    assert [each.reason_id for each in clears if each is not None] == [
        "clear-reason-base_address",
        "clear-reason-client_id",
    ]


def test_a_set_secret_s_badge_differs_from_an_unset_one() -> None:
    secrets = (ShownSecret("erp-api-key", True, "user:42", AT, 1), ShownSecret("erp-write-key", False, None, None, 0))

    badges = [line.badge for line in connection_view(WHO, a_connection(secrets=secrets), Asked()).secrets]

    assert badges == ["secret-set", "secret-not-set"]


def test_an_operator_s_value_without_a_code_default_cannot_be_cleared() -> None:
    required = a_setting("client_id", "trial-client", Source.OPERATOR, 1, has_default=False)

    assert connection_view(WHO, a_connection((required,)), Asked()).settings[0].clear is None


def test_the_page_says_each_line_of_the_last_test() -> None:
    lines = (
        CheckLine("side", "read", "failed", "the ERP refused the key"),
        CheckLine("stream", "invoices", "not_tried", "the read side could not sign in"),
        CheckLine("side", "write", "ok"),
    )
    shown = a_connection(last_test=LastTest(False, "read side: the ERP refused the key", "user:42", AT, lines))

    assert connection_view(WHO, shown, Asked()).test_lines == (
        "read side: failed, the ERP refused the key",
        "stream invoices: not tried, the read side could not sign in",
        "write side: ok, signed in",
    )


def test_a_connection_never_tested_shows_no_line() -> None:
    assert connection_view(WHO, a_connection(), Asked()).test_lines == ()


def test_the_page_says_where_each_sides_sign_in_stands() -> None:
    sign_ins = (ShownSignIn("read", "signed_in", AT), ShownSignIn("write", "failed", AT, "the client is not accepted"))
    shown = replace(a_connection(), sign_ins=sign_ins)

    assert connection_view(WHO, shown, Asked()).sign_ins == (
        SignInLine("read", "Read side", "signed in until 2026-12-14 09:00:12 UTC"),
        SignInLine("write", "Write side", "sign-in failed at 2026-12-14 09:00:12 UTC: the client is not accepted"),
    )


def test_a_connection_that_does_not_sign_in_shows_no_sign_in_line() -> None:
    assert connection_view(WHO, a_connection(), Asked()).sign_ins == ()
