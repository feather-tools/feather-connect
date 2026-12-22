"""The publish's checks of its address and its manifest (package-registry, spec: A refused file names its check).

Pure: the publish service (`publishing`) calls them with the address's package, version and
checksum, and with the manifest it read. Each raises a `PublishRefusedError` naming its check.
"""

import re

from fcon_sdk import SUPPORTED_CONTRACTS
from fcon_sdk.package_file import Manifest
from fcon_server.registry.refusals import PublishRefusedError

_PACKAGE = re.compile(r"[a-z][a-z0-9-]{0,63}")  # as the table's check, and the manifest's
_VERSION = re.compile(r"[A-Za-z0-9.!+_-]{1,64}")  # the manifest's own check is PEP 440's
_SHA256 = re.compile(r"[0-9a-f]{64}")


def check_address(package: str, version: str, checksum: str) -> None:
    """Refuses an address naming a package or version a registry could not keep, or a checksum not 64 hex digits."""
    if not _PACKAGE.fullmatch(package) or not _VERSION.fullmatch(version):
        raise PublishRefusedError(
            "description",
            "the address's package name or version is not one a registry keeps",
            "Publish the file with fcon publish, which takes both from the file.",
        )
    if not _SHA256.fullmatch(checksum):
        raise PublishRefusedError(
            "checksum", "the checksum is not 64 lower-case hex digits", "Send the file's SHA-256, as fcon publish does."
        )


def check_described(manifest: Manifest, package: str, version: str, environment: str) -> None:
    """Refuses a file whose manifest is not the address's package and version, or targets a contract not supported."""
    if (manifest.package, manifest.version) != (package, version):
        raise PublishRefusedError(
            "description",
            f"the file is {manifest.package} {manifest.version}, and the address says {package} {version}",
            "Publish the file with fcon publish, which takes the address from the file.",
        )
    if manifest.contract not in SUPPORTED_CONTRACTS:
        supported = " and ".join(str(each) for each in SUPPORTED_CONTRACTS)
        raise PublishRefusedError(
            "contract",
            f'the flow library\'s version (contract {manifest.contract}) is not supported by "{environment}",'
            f" which supports contract {supported}",
            "Upgrade the server, or build with an older flow library.",
        )
