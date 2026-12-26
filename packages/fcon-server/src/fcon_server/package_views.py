"""What the Packages pages print: the packages, a package with its versions, and a switch to confirm (packages-flows-workers-pages).

Each view function takes what the registry's services read (`registry.switching`,
`registry.package_versions`, `registry.switch_preview`) and gives a frozen dataclass of texts,
addresses and forms, so the templates only print. A package's state is in the words of
`fcon packages` (`registry.state_words`, design decision 5); the list cuts a failed switch's
error to one line, the package's page shows it whole. The forms post the version of the package's
state row the page read (decision 2). A package's page refreshes itself while an install or a
switch is in progress (decision 4), unless it answers a refusal or asks a reason, which a refresh
would take away. The list opens a form to publish a package file (publish-page-and-roles), and a
package's page says that a version was just published only when it lists that version. The refresh is no one's use, so a page left open is still signed out for
idleness; and with no worker running nothing moves until one starts, so the page stops
refreshing and says how to start one (nothing waits forever; the owner, 23-Dec-2026).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

from fcon_server.administration_forms import ADD_FIELD, YES
from fcon_server.connection_views import connection_path
from fcon_server.flow_views import flow_path
from fcon_server.registry.going_live import MOST_FAILED_STARTS
from fcon_server.registry.limits import shown_bytes
from fcon_server.registry.package_versions import PackagePage, VersionRow
from fcon_server.registry.state_words import StateWords, state_words
from fcon_server.registry.switch_preview import FlowChange, SwitchPreview
from fcon_server.registry.switch_readiness import Problem
from fcon_server.registry.switching import FAILED, NONE, SWITCHING, PackageShown
from fcon_server.run_views import (
    BEFORE_FIELD,
    PACKAGES_PATH,
    ActionForm,
    Link,
    Shell,
    Who,
    address,
    sentence,
    shell,
    when,
)
from fcon_server.users.rights import Action
from fcon_server.users.sessions import REFRESHED_FIELD

PUBLISHED_FIELD, ALREADY_FIELD = "published", "already"  # the version just published, or found published already
TARGET_FIELD = "target"  # what Cancel the switch posts beside the version read: the switch's version
REFRESH_S = 5  # how often a page with something in progress refreshes itself
LONGEST_ERROR = 120  # characters of a failed switch's error in the list
CHECKSUM_SHOWN = 12  # characters of a checksum in sight; the whole is its title
START_A_WORKER = "No worker is running: start one with fcon worker, then reload this page."
_BADGES = {"withdrawn": "level-warning", "switching": "state-running", "failed": "state-failed"}
_VERSION_BADGES = {
    "installing": "state-running",
    "installed": "state-succeeded",
    "refused": "state-failed",
    "withdrawn": "level-warning",
}


def package_path(package: str, before: str = "") -> str:
    """A package's page, at the versions older than `before` when given."""
    return address(f"{PACKAGES_PATH}/{quote(package, safe='')}", ((BEFORE_FIELD, before),))


def published_path(package: str, version: str, *, already: bool) -> str:
    """A package's page, saying that the version is published, or was `already`."""
    return address(package_path(package), ((ALREADY_FIELD if already else PUBLISHED_FIELD, version),))


def version_path(package: str, version: str, action: str) -> str:
    """Where a version is installed (`install`), or its switch confirmed (`switch`)."""
    return f"{package_path(package)}/versions/{quote(version, safe='')}/{action}"


def cancel_path(package: str) -> str:
    """Where a package's Cancel the switch posts."""
    return f"{package_path(package)}/cancel-switch"


@dataclass(frozen=True)
class Badge:
    """A word in a badge: its text and its style."""

    text: str
    style: str


# -- the packages ------------------------------------------------------------------------------


@dataclass(frozen=True)
class PackageLine:
    """A package as the list shows it: its switched-on version, its state's badges, a failed switch's error on one line."""

    name: str
    href: str
    switched_on: str
    states: tuple[Badge, ...]
    error: str | None


@dataclass(frozen=True)
class PublishForm:
    """The form to publish a package file: the most a file may have, as a person reads it, and whether Install it now is ticked."""

    most: str
    installs: bool
    action: str = PACKAGES_PATH
    cancel_href: str = PACKAGES_PATH


def publish_form(most_bytes: int, *, installs: bool = False) -> PublishForm:
    """The form to publish a file of at most `most_bytes`, Install it now ticked when `installs`."""
    return PublishForm(shown_bytes(most_bytes), installs)


@dataclass(frozen=True)
class PackagesView:
    """The Packages page: one line per package, and the form to publish one when it is open, else its button's address.

    `add_href` is None for someone who may not publish.
    """

    shell: Shell
    lines: tuple[PackageLine, ...]
    add_href: str | None
    publishing: PublishForm | None
    alert: str | None
    empty: str = "No package yet. Packages appear here once a version of one is published."


def _words(package: PackageShown) -> tuple[StateWords, ...]:
    """The package's state, in words."""
    return state_words(
        state=package.state,
        target=package.target,
        last_error=package.last_error,
        live_withdrawn=package.live_withdrawn,
    )


def one_line(error: str) -> str:
    """An error's first line, or the last of a traceback, which says what went wrong; cut to `LONGEST_ERROR` characters."""
    lines = error.strip().splitlines() or [""]
    first = lines[-1].strip() if lines[0].startswith("Traceback") else lines[0]
    return first if len(first) <= LONGEST_ERROR else f"{first[: LONGEST_ERROR - 1].rstrip()}…"


def packages_view(
    who: Who, packages: Sequence[PackageShown], publishing: PublishForm | None = None, alert: str | None = None
) -> PackagesView:
    """The Packages page for `who`, with the form to publish when it is open, and a refusal's text if any."""
    lines: list[PackageLine] = []
    for each in packages:
        words = _words(each)
        errors = [one_line(word.error) for word in words if word.error]
        badges = tuple(Badge(word.text, _BADGES[word.kind]) for word in words)
        lines.append(
            PackageLine(
                each.package, package_path(each.package), each.live or "none", badges, errors[0] if errors else None
            )
        )
    return PackagesView(
        shell=shell(who, current=PACKAGES_PATH, heading="Packages", path=PACKAGES_PATH),
        lines=tuple(lines),
        add_href=address(PACKAGES_PATH, ((ADD_FIELD, YES),)) if who.may(Action.PUBLISH) else None,
        publishing=publishing,
        alert=alert,
    )


# -- a package ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class SwitchPanel:
    """A switch in progress or failed, above the versions: what it says, its failed starts or what still serves, and its forms."""

    text: str
    then: str | None
    has_failed: bool
    actions: tuple[ActionForm, ...]


@dataclass(frozen=True)
class VersionLine:
    """A version as its package's page lists it, with why its last install was refused and what can be done with it.

    An install is one press (`install`); a switch is confirmed first, on a page of its own (`switch`).
    """

    version: str
    badges: tuple[Badge, ...]
    problem: str | None
    fix: str | None
    published_at: str
    published_by: str
    install: ActionForm | None
    switch: Link | None


@dataclass(frozen=True)
class PackageView:
    """A package's page: what is switched on, its switch, its versions, and what is in progress.

    `refresh` is the `meta` refresh's content while something is in progress, or None.
    """

    shell: Shell
    switched_on: str
    withdrawn: str | None
    checksum: str | None
    checksum_shown: str
    switch: str
    panel: SwitchPanel | None
    versions: tuple[VersionLine, ...]
    older: Link | None
    newest: Link | None
    notice: str | None
    alert: str | None
    refresh: str | None


def _serving(live: str | None) -> str:
    """What serves meanwhile, as `fcon switch` says it."""
    return f"{live} serves" if live else "nothing serves"


def _failed_starts(package: PackageShown) -> str | None:
    """How many starts of a switch in progress have failed, and why the last did; None when none has."""
    if not package.failed_starts:
        return None
    return sentence(f"{package.failed_starts} of {MOST_FAILED_STARTS} starts failed, the last: {package.last_error}")


def _panel(who: Who, page: PackagePage) -> SwitchPanel | None:
    """The switch in progress, with Cancel, or the failed one, with Try again too; None for neither."""
    package = page.package
    if package.state == NONE or package.target is None:
        return None
    cancel = ActionForm(
        cancel_path(package.package),
        "Cancel the switch",
        version=page.read_version,
        asks_reason=who.protected,
        fields=((TARGET_FIELD, package.target),),
        is_quiet=True,
        reason_id="cancel-reason",
    )
    if package.state == FAILED:
        error = sentence(f"failed to switch to {package.target}: {package.last_error}")
        still = f"{package.live} still serves." if package.live else None
        again = ActionForm(
            version_path(package.package, package.target, "switch"),
            "Try again",
            version=page.read_version,
            asks_reason=who.protected,
            reason_id="try-again-reason",
        )
        return SwitchPanel(error, still, has_failed=True, actions=(again, cancel))
    waits = f"{_serving(package.live)} until a worker has started {package.target}"
    how = "waiting for a worker" if package.waiting_for_worker else waits
    then = [START_A_WORKER] if package.waiting_for_worker else []
    failed = _failed_starts(package)
    then += [failed] if failed else []
    return SwitchPanel(
        f"Switching to {package.target}: {how}.", " ".join(then) or None, has_failed=False, actions=(cancel,)
    )


def _install_form(package: str, version: VersionRow, before: str) -> ActionForm | None:
    """Install, for a version published or refused and not installed, coming back to the versions shown."""
    if version.is_installed or version.state not in ("published", "refused"):
        return None
    return ActionForm(
        version_path(package, version.version, "install"),
        "Install again" if version.state == "refused" else "Install",
        about=version.version,
        fields=((BEFORE_FIELD, before),) if before else (),
        is_quiet=True,
    )


def _version_line(who: Who, page: PackagePage, version: VersionRow, before: str) -> VersionLine:
    """A version's row for `who`: Install, or Switch for an installed one neither on nor on its way."""
    package = page.package
    badges = [Badge(version.state, _VERSION_BADGES.get(version.state, ""))]
    if version.is_on:
        badges.append(Badge("switched on", "is-on"))
    is_target = package.state != NONE and package.target == version.version
    may_switch = who.may(Action.SWITCH_VERSIONS) and version.state == "installed" and not version.is_on
    return VersionLine(
        version=version.version,
        badges=tuple(badges),
        problem=None
        if version.refused_problem is None
        else sentence(f"{version.refused_check} check: {version.refused_problem}"),
        fix=version.refused_fix,
        published_at=when(version.published_at),
        published_by=version.published_by,
        install=_install_form(package.package, version, before) if who.may(Action.INSTALL_VERSIONS) else None,
        switch=Link(f"Switch to {version.version}", version_path(package.package, version.version, "switch"))
        if may_switch and not is_target
        else None,
    )


def _installing(page: PackagePage, *, refreshes: bool) -> str | None:
    """The line saying what is being installed, and how the page shows the outcome or, with no worker, how to start one."""
    if not page.installing:
        return None
    installing = f"Installing {page.package.package} {', '.join(page.installing)}"
    if page.is_without_worker:
        return f"{installing}: waiting for a worker. {START_A_WORKER}"
    then = "This page updates itself until it is done." if refreshes else "Reload to see whether it is done."
    return f"{installing}. {then}"


@dataclass(frozen=True)
class PackageAsked:
    """What a package's page is asked to show besides the package.

    The versions older than `before` (empty for the newest), a refusal's text (`alert`), and the
    version its address says was just `published`, or was found published `already`.
    """

    before: str = ""
    alert: str | None = None
    published: str = ""
    already: str = ""


def _publish_notice(page: PackagePage, asked: PackageAsked) -> str | None:
    """That a version was just published, or was already; only for one the page lists, as anyone can type an address."""
    listed = {each.version for each in page.versions}
    if asked.published in listed:
        return f"{page.package.package} {asked.published} is published."
    if asked.already in listed:
        return f"{page.package.package} {asked.already} was published already: nothing was published twice."
    return None


def package_view(who: Who, page: PackagePage, asked: PackageAsked) -> PackageView:
    """A package's page for `who`, as `asked`."""
    before, alert = asked.before, asked.alert
    package = page.package
    path, words = package_path(package.package), _words(package)
    panel = _panel(who, page)
    in_progress = (bool(page.installing) or package.state == SWITCHING) and not page.is_without_worker
    refreshes = in_progress and alert is None and not (panel is not None and who.protected)
    notices = (_publish_notice(page, asked), _installing(page, refreshes=refreshes))
    here = address(path, ((BEFORE_FIELD, before), (REFRESHED_FIELD, "1")))  # a refresh that is no one's use
    return PackageView(
        shell=shell(
            who,
            current=PACKAGES_PATH,
            heading=package.package,
            path=path,
            crumbs=(Link("Packages", PACKAGES_PATH), Link(package.package, path)),
            fields=((BEFORE_FIELD, before),),
        ),
        switched_on=package.live or "none",
        withdrawn=next((each.text for each in words if each.kind == "withdrawn"), None),
        checksum=package.checksum,
        checksum_shown="–" if package.checksum is None else f"{package.checksum[:CHECKSUM_SHOWN]}…",
        switch=next((each.text for each in words if each.kind != "withdrawn"), "none in progress"),
        panel=panel,
        versions=tuple(_version_line(who, page, each, before) for each in page.versions),
        older=None
        if page.older is None
        else Link("Older versions", address(path, ((BEFORE_FIELD, page.older.text()),))),
        newest=Link("Newest versions", path) if before else None,
        notice=" ".join(each for each in notices if each) or None,
        alert=alert,
        refresh=f"{REFRESH_S}; url={here}" if refreshes else None,
    )


# -- a switch to confirm -----------------------------------------------------------------------


@dataclass(frozen=True)
class ChangeLine:
    """What the switch does to a flow: its badge, and what follows."""

    flow: str
    badge: Badge
    then: str


@dataclass(frozen=True)
class ProblemLine:
    """What stops the switch: the problem, what to do when it is no command, and the page where it is fixed."""

    text: str
    fix: str | None
    link: Link


@dataclass(frozen=True)
class SwitchView:
    """The confirmation of a switch: what serves meanwhile, what each flow becomes, and Switch; or what stops it."""

    shell: Shell
    intro: tuple[str, ...]
    changes: tuple[ChangeLine, ...]
    problems_heading: str
    problems: tuple[ProblemLine, ...]
    form: ActionForm | None
    back: Link
    alert: str | None


def _change_line(change: FlowChange) -> ChangeLine:
    """A flow's row: added, dropped, renamed or staying, and whether it is then on."""
    on = "on" if change.is_on else "off"
    if change.change == "added":
        return ChangeLine(change.name, Badge("added", "is-on"), f"starts switched {on}")
    if change.change == "dropped":
        return ChangeLine(
            change.name, Badge("dropped", "state-failed"), "stops, and its work not yet started is cancelled"
        )
    if change.change == "renamed":
        return ChangeLine(change.name, Badge("renamed", ""), f"from {change.was}, {on}")
    return ChangeLine(change.name, Badge("stays", ""), on)


def _problem_line(package: str, problem: Problem) -> ProblemLine:
    """A problem's line, leading to the connection, the flow or the package where it is fixed."""
    link = Link(f"Open {package}", package_path(package))
    if problem.connection is not None:
        link = Link(f"Open {problem.connection}", connection_path(problem.connection))
    elif problem.flow is not None:
        link = Link(f"Open {problem.flow}", flow_path(problem.flow))
    return ProblemLine(f"{problem.problem}.", None if problem.is_command else problem.fix, link)


def _intro(preview: SwitchPreview) -> tuple[str, ...]:
    """What the confirmation says before the flows."""
    package, version, live = preview.package, preview.version, preview.live
    if preview.already is not None:
        return (f"{package} {version} is already {'switched on' if preview.already == 'on' else preview.already}.",)
    if preview.problems:
        stays = f"{live} stays switched on" if live else f"No version of {package} is switched on"
        other = "" if preview.replaces is None else f", and the switch to {preview.replaces} stays as it is"
        return (f"{stays}{other}.",)
    said = [
        f"{live} keeps serving until a worker has started {version}. Runs already started finish on {live}."
        if live
        else f"No version of {package} is switched on yet. {version} serves once a worker has started it."
    ]
    if preview.replaces is not None:
        said.append(f"This takes the place of the switch to {preview.replaces}.")
    return tuple(said)


def switch_view(who: Who, preview: SwitchPreview, alert: str | None = None) -> SwitchView:
    """The confirmation of a switch for `who`, with a refusal's text if any."""
    package, version = preview.package, preview.version
    path = version_path(package, version, "switch")
    can_switch = preview.already is None and not preview.problems and who.may(Action.SWITCH_VERSIONS)
    keep = f"Keep {preview.live}" if can_switch and preview.live else f"Back to {package}"
    return SwitchView(
        shell=shell(
            who,
            current=PACKAGES_PATH,
            heading=f"Switch {package} to {version}?",
            path=path,
            crumbs=(
                Link("Packages", PACKAGES_PATH),
                Link(package, package_path(package)),
                Link(f"Switch to {version}", path),
            ),
        ),
        intro=_intro(preview),
        changes=() if preview.problems else tuple(_change_line(each) for each in preview.flows),
        problems_heading=f"{package} {version} can't be switched on yet:",
        problems=tuple(_problem_line(package, each) for each in preview.problems),
        form=ActionForm(path, f"Switch to {version}", version=preview.read_version, asks_reason=who.protected)
        if can_switch
        else None,
        back=Link(keep, package_path(package)),
        alert=alert,
    )
