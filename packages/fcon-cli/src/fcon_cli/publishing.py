"""`fcon publish <file> --env <name>`: sends a package file to an environment's registry (package-registry, decision 3).

A server command (`fcon_cli.server_commands`): it checks the zip's directory and reads the file's
manifest and lock with the flow library (`fcon_sdk.package_file`), so a file the server would refuse for its description or
lock is refused here, naming the check, before a byte is sent; then it computes the file's
SHA-256 and puts the file, read from disk as it goes, to `PUT /api/v1/packages/<package>/<version>`
(`fcon_cli.api_client.put_file`) with the checksum in `X-Fcon-Checksum`, and prints what the
server kept. The server checks everything again; its refusal is a finding with its problem and fix.
"""

import zipfile
from pathlib import Path
from typing import cast
from urllib.parse import quote

from fcon_cli.api_client import put_file
from fcon_cli.environments import Environment
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_sdk.package_file import PackageFileError, check_central_directory, read_lock, read_manifest, sha256_of

WAIT_S = 900.0  # seconds: the server fetches the libraries before it answers (design, Risks: up to 15 minutes)
_BUILD_IT = "Give the file fcon build wrote: dist/<package>-<version>.fcon"


def _described(file: Path, where: str) -> tuple[str, str]:
    """The package and version the file's manifest gives, once its manifest and lock read as a registry reads them.

    Raises `UsedWronglyError`: `publish-<check>` for a file the registry would refuse,
    `file-unreadable` for one that cannot be read.
    """
    try:
        with file.open("rb") as opened:
            check_central_directory(opened)  # before zipfile reads the whole directory into memory
            with zipfile.ZipFile(opened) as archive:
                manifest = read_manifest(archive)
                read_lock(archive)
    except PackageFileError as err:
        raise UsedWronglyError(f"publish-{err.check}", where, err.problem, err.fix) from None
    except zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError, NotImplementedError, RuntimeError:
        raise UsedWronglyError("publish-file", where, f"{where} is not a package file", _BUILD_IT) from None
    except OSError as err:
        raise UsedWronglyError(
            "file-unreadable", where, f"cannot read {where}: {err.strerror or 'not readable'}", _BUILD_IT
        ) from None
    return manifest.package, manifest.version


def publish(env: Environment, report: Report, file: Path, where: str) -> tuple[str, str]:
    """`fcon publish`: the file at `file`, named `where` as the user gave it, published to `env`; says what was kept.

    Gives the package and version published, for `fcon publish --install`.

    The answer is checked for its shape: a key missing or of another type raises `KeyError` or
    `TypeError`, which the server commands say is an unexpected answer.
    """
    package, version = _described(file, where)
    checksum = sha256_of(file)
    with file.open("rb") as body:
        answer = put_file(
            env,
            f"/api/v1/packages/{quote(package, safe='')}/{quote(version, safe='')}",
            body,
            {"X-Fcon-Checksum": checksum},
            timeout_s=WAIT_S,
        )
    listed = answer["libraries"]
    if not isinstance(listed, list) or not all(isinstance(each, dict) for each in cast(list[object], listed)):
        raise TypeError("the libraries are not a list of objects")
    libraries = cast(list[dict[str, object]], listed)
    report.data = {key: answer[key] for key in ("package", "version", "checksum", "already")} | {"libraries": libraries}
    kept = f"{answer['package']} {answer['version']}"
    if answer["already"]:
        report.lines.append(f"{kept} is already published, checksum {answer['checksum']}")
    else:
        report.lines.append(f"published {kept}, checksum {answer['checksum']}")
    report.lines += [f"  {each['name']} {each['version']} ({each['source']})" for each in libraries]
    return package, version
