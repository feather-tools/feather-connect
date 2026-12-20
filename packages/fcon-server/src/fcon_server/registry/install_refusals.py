"""Refusals of installing, withdrawing and uninstalling a version (package-install, spec and design decisions 3 to 7).

`InstallRefusedError` is a version refused by an install's check: its load check, its
environment, or its own state (withdrawn). It is the outcome the version keeps, and what
`fcon install` says. `VersionActionRefusedError` is a command refused before it changed anything:
no such version, one being installed, one in use. Both name what is wrong and how to fix it, in
plain sentences; the API answers them in its form (`fcon_server.api.errors`).
"""

from typing import Literal

type InstallCheck = Literal[
    "load",  # the package's code, loaded in a process of its own, and its answer
    "environment",  # the version's file and libraries, read from the registry and unpacked
    "withdrawn",  # the version is withdrawn
]
type Action = Literal["install", "withdraw", "uninstall"]
type Reason = Literal[
    "not-found",  # no published version of that number
    "installing",  # the version is being installed
    "not-installed",  # uninstalling a version that is not installed
    "in-use",  # unfinished work uses the version
]


class InstallRefusedError(Exception):
    """A version refused by the install's `check`: `problem` says what is wrong and `fix` what to do."""

    def __init__(self, check: InstallCheck, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.check: InstallCheck = check
        self.problem = problem
        self.fix = fix


class VersionActionRefusedError(Exception):
    """A command (`action`) refused for `reason` before it changed anything; str() gives the problem."""

    def __init__(self, action: Action, reason: Reason, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.action: Action = action
        self.reason: Reason = reason
        self.problem = problem
        self.fix = fix
