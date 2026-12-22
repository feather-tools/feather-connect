"""A refused publish (package-registry, spec: A refused file names the check it failed).

Every refusal names the check that failed, what is wrong and how to fix it, in plain sentences:
the command prints them, and the API answers them with a status that fits the check
(`fcon_server.api.errors`). The checks are the package file's own (`fcon_sdk.package_file`) and
the registry's: the limits, a version taken, an index out of reach.
"""

from typing import Literal

type Check = Literal[
    "size",  # the file is over its cap
    "checksum",  # the bytes that arrived are not the file the checksum names
    "description",  # the name, version or summary
    "contract",  # the flow library's version
    "lock",  # the lock, or a library it pins
    "file",  # not a package file
    "quota",  # the registry's quota is used up
    "rate",  # the token's or user's publishes an hour
    "version",  # the version is published with another checksum
    "index",  # a package index could not be reached
]


class PublishRefusedError(Exception):
    """A publish refused by `check`: `problem` says what is wrong and `fix` what to do; str() gives the problem."""

    def __init__(self, check: Check, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.check: Check = check
        self.problem = problem
        self.fix = fix
