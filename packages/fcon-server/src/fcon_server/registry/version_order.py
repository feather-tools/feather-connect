"""Python's order of package versions: an install that names none, and going back (package-install, decision 6; package-switch, 5).

PEP 440's public versions, as the package file's manifest is checked to have them
(`fcon_sdk.package_file`): `[N!]N(.N)*[{a|b|rc}N][.postN][.devN]`. `packaging` is not a
dependency, so the order is spelled out here: epoch, release (trailing zeros ignored),
pre-release, post-release, development release. A *trial version* has a pre-release or a
development part ("1.4rc1", "1.4.dev2"); an install takes one only when asked for.
"""

import re
from collections.abc import Iterable

_VERSION = re.compile(
    r"(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?:(?P<pre>a|b|rc)(?P<pre_n>[0-9]+))?(?:\.post(?P<post>[0-9]+))?(?:\.dev(?P<dev>[0-9]+))?"
)
_PRE_RANK = {"a": 0, "b": 1, "rc": 2}
_BEFORE_ALL, _AFTER_ALL = -1, 1 << 64  # stand-ins for a missing part, before or after every number

type VersionKey = tuple[int, tuple[int, ...], tuple[int, int], int, int]


def _key(version: str) -> VersionKey | None:
    """The version's place in PEP 440's order, or None for a version Python does not accept."""
    found = _VERSION.fullmatch(version)
    if found is None:
        return None
    release = tuple(int(part) for part in found["release"].split("."))
    while len(release) > 1 and release[-1] == 0:
        release = release[:-1]
    if found["pre"] is not None:
        pre = (_PRE_RANK[found["pre"]], int(found["pre_n"]))
    elif found["post"] is None and found["dev"] is not None:
        pre = (_BEFORE_ALL, 0)  # "1.0.dev1" comes before "1.0a1"
    else:
        pre = (_AFTER_ALL, 0)  # a release comes after its pre-releases
    post = _BEFORE_ALL if found["post"] is None else int(found["post"])
    dev = _AFTER_ALL if found["dev"] is None else int(found["dev"])
    return (int(found["epoch"] or 0), release, pre, post, dev)


def is_trial(version: str) -> bool:
    """Whether the version is a trial version: it has a pre-release or a development part."""
    found = _VERSION.fullmatch(version)
    return found is not None and (found["pre"] is not None or found["dev"] is not None)


def newest(versions: Iterable[str], *, trial: bool) -> str | None:
    """The newest of `versions` by PEP 440, trial versions only when `trial`; None when none is left."""
    keyed = [(key, version) for version in versions if (key := _key(version)) is not None]
    candidates = [(key, version) for key, version in keyed if trial or not is_trial(version)]
    return max(candidates)[1] if candidates else None


def is_older(version: str, than: str) -> bool:
    """Whether `version` comes before `than` by PEP 440; False when either is not a version Python accepts."""
    mine, theirs = _key(version), _key(than)
    return mine is not None and theirs is not None and mine < theirs
