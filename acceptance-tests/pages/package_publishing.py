"""Publishing package versions into an environment's registry: the
package-registry scenarios (task 1.2).

The developer's project is the project commands' (pages/project_commands.py):
started with `fcon new flow orders-sync` in a folder named for the package
("shop-flows"), its version set in `pyproject.toml` ("1.3"), the libraries the
scenario names added from the developer's package index, then built with
`fcon build`, or `fcon build --bundle` to carry its libraries. Its lock then
names the developer's index as where each library comes from: "another
address" in the scenarios' words, as an environment never lists it.

An environment ("staging", "production") is the server commands' (pages/
server_commands.py): a server of the scenario's own on its own database. As
an administrator does on the server's machine, this page object lists the
team's own package index for it with `fcon registry indexes add` (with
`--username` and `--password`, the password one line of standard input, when
the scenario gives one); `fcon registry indexes list` shows them as a table
whose last column, PASSWORD, says "set" or "not set". The team's own index is a
package index of the scenario's (pages/package_index.py) serving
"tidy-dates 2.1" byte for byte as the developer's does; told to, it serves
other contents under the same file name, or it stops, so it can't be reached.

The developer publishes with `fcon publish <file> --env <name>`, through the
project commands' page object, with the environment's address and the token
the scenario gave (an operator's, when it gave none). Setup sends files to the
API itself (`PUT /api/v1/packages/<package>/<version>`, with its length and
`X-Fcon-Checksum`): an upload cut off halfway (half the body, then the
connection closed, waited for in the server's log), and the twenty versions a
token published in the last hour (copies of the file built, each with its own
version in its manifest). A file "for a newer flow library" is the file built,
its manifest's contract raised past any the server supports. On the dashboard, an operator publishes
the file built last (pages/package_pages.py); no command then answers.

What the registry holds is read from the environment's database
(`fcon.package`, `fcon.published_version`, `fcon.package_library`,
`fcon.published_version_library`, `fcon.stored_file` and its chunks): no command
lists it yet (a dashboard page is R7.7's). A registry holding as much as its
quota allows, and a day passing for the sweeper, are made through
support/engine_work.py: a stored file of the quota's size, written through the
store's helper; the sweeper's job, run once after the incomplete upload's times
were moved back a day. The audit log is read as pages/audit_log.py reads it.

Every command, flag, table and phrase the steps rely on lives here.
"""

import hashlib
import http.client
import json
import re
import shutil
import socket
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote, urlsplit

import psycopg
from pages import project_commands as pc
from pages.package_index import TIDY_DATES, TIDY_DATES_VERSION, PackageIndex, tidy_dates
from support import stack

# The commands, as an administrator and the developer run them.
REGISTRY, INDEXES, ADD, LIST = "registry", "indexes", "add", "list"
USERNAME_FLAG, PASSWORD_FLAG = "--username", "--password"
PUBLISH, ENV_FLAG, BUNDLE_FLAG = "publish", "--env", "--bundle"
DATABASE_SETTING = "FCON_DATABASE_URL"
INDEX_USERNAME = "ci-reader"
INDEX_PASSWORD = "index-password-for-this-scenario"
PASSWORD_SET = "set"  # the list's PASSWORD column for an index with one ("not set" without)

# The developer's project, and the library it uses unless the scenario names another.
FLOW = "orders-sync"
LIBRARY = "%s %s" % (TIDY_DATES, TIDY_DATES_VERSION)
PACKAGE = "shop-flows 1.3"  # the version whose file the earlier publishes copy
NEWER_CONTRACT = 99  # past any contract a server of this suite supports
API_PATH = "/api/v1/packages/%s/%s"
CHECKSUM_HEADER = "X-Fcon-Checksum"
CUT_OFF = "an upload of %s %s was cut off"  # the server's log line

# Exit codes of the server commands.
FINE, REFUSED = 0, 2

# What `fcon publish` says.
PUBLISHED = "published %s %s, checksum %s"
ALREADY = "%s %s is already published"
LIBRARY_LINE = "%s %s (%s)"
FETCHED, BUNDLED = "fetched", "bundled"
NOT_ITS_HASH = "%s %s does not match the hash its lock gives"
UNREACHABLE = "could not be reached"
WITH_ITS_LIBRARIES = "build the file with its libraries"
CONTRACT_REFUSED = 'is not supported by "%s"'
UPGRADE_OR_OLDER = "Upgrade the server, or build with an older flow library"
OTHER_CHECKSUM = "%s %s is already published with another checksum"
RAISE_THE_VERSION = "Raise the version"
RATE = "the token may publish %d versions an hour"
QUOTA_USED_UP = ("the registry's quota of", "is used up", "an administrator can raise it")
NEEDS_AN_OPERATOR = "only an operator or above may publish package versions"

PUBLISHED_STATE = "published"
REFUSED_STATE = "refused"  # published, and its install refused: still kept
VERSION_TABLE = "fcon.published_version"

_VERSION_LINE = re.compile(r'^version = ".*"$', re.MULTILINE)
_CHANGED_FLOW = '\n\n# Changed after the first build: the package file differs.\nCHANGED = "after the first build"\n'

_VERSION_ROW = """
    SELECT v.id, v.state, v.checksum FROM fcon.published_version AS v
    JOIN fcon.package AS p ON p.tenant_id = v.tenant_id AND p.id = v.package_id
    WHERE p.name = %(package)s AND v.version = %(version)s
"""
_VERSIONS = """
    SELECT p.name, v.version, v.state FROM fcon.published_version AS v
    JOIN fcon.package AS p ON p.tenant_id = v.tenant_id AND p.id = v.package_id
"""
_STORED = "SELECT is_complete, size FROM fcon.stored_file WHERE sha256 = %(sha256)s"
_CHUNKS = "SELECT count(*) FROM fcon.stored_file_chunk WHERE sha256 = %(sha256)s"
_LIBRARY_KEPT = """
    SELECT l.filename, f.is_complete FROM fcon.published_version_library AS vl
    JOIN fcon.published_version AS v ON v.tenant_id = vl.tenant_id AND v.id = vl.version_id
    JOIN fcon.package AS p ON p.tenant_id = v.tenant_id AND p.id = v.package_id
    JOIN fcon.package_library AS l ON l.tenant_id = vl.tenant_id AND l.sha256 = vl.library_sha256
    JOIN fcon.stored_file AS f ON f.tenant_id = l.tenant_id AND f.sha256 = l.sha256
    WHERE p.name = %(package)s AND v.version = %(version)s AND l.name = %(library)s AND l.version = %(library_version)s
"""
_TOKEN_ID = "SELECT id FROM fcon.api_token WHERE name = %(name)s"
_PACKAGE_ID = "SELECT id FROM fcon.package WHERE name = %(name)s"
# A day and an hour earlier: the incomplete versions and files, as the sweeper finds them a day on.
_A_DAY_EARLIER = (
    """
    UPDATE fcon.published_version
    SET created_at = created_at - interval '25 hours', updated_at = updated_at - interval '25 hours'
    WHERE state = 'incomplete' RETURNING 1
    """,
    """
    UPDATE fcon.stored_file
    SET created_at = created_at - interval '25 hours', updated_at = updated_at - interval '25 hours'
    WHERE NOT is_complete RETURNING 1
    """,
)


def split(package_version):
    """ "shop-flows 1.3" -> ("shop-flows", "1.3")."""
    package, version = package_version.rsplit(" ", 1)
    return package, version


def checksum_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def rewritten(path, target, **fields):
    """A copy of the package file at `path` written to `target`, its manifest's `fields` changed."""
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as copy:
        for member in source.infolist():
            data = source.read(member)
            if member.filename == pc.MANIFEST:
                data = (json.dumps({**json.loads(data), **fields}, sort_keys=True, indent=2) + "\n").encode()
            copy.writestr(member, data)
    return target


class PackagePublishing:
    """The developer's package files, the environment's registry and package indexes, and `fcon publish`."""

    def __init__(self, world, project, server, audit_log, server_log):
        self.world = world
        self.project = project  # pages/project_commands.py: the developer's project and its commands
        self.server = server  # pages/server_commands.py: the environment, its tokens and settings
        self.audit_log = audit_log
        self.server_log = server_log
        self.team_index = None  # the team's own package index, which the environment lists
        self.listed = set()  # the environments the team's index is listed for
        self.built = None  # (package, version) built last
        self.file = None  # the package file built last
        self.cut_off = None  # the checksum of the file whose upload was cut off
        self.answer = None  # `fcon publish`'s
        self.listing = None  # what `fcon registry indexes list` printed
        self._marks = (0, 0)  # how much the developer's and the team's index were asked before the publish
        self._folder = None

    # -- the package indexes ---------------------------------------------------------

    def _team(self):
        if self.team_index is None:
            self.team_index = PackageIndex("the team's own index")
            self.team_index.serve_wheels(TIDY_DATES, [tidy_dates()])
        return self.team_index

    def _developers(self):
        return self.project.index.started()

    def serves_other_contents(self, environment, library):
        """The environment's index serves the library under its file name, with other contents."""
        self.environment(environment)
        assert library == LIBRARY, library
        self._team().serve_wheels(TIDY_DATES, [tidy_dates(other_contents=True)])
        self.world.screen.note("the team's own index serves %s with other contents" % library)

    def reaches_no_index(self, environment):
        """The environment lists the team's own index, which can't be reached: stopped."""
        self.environment(environment)
        self._team().stop()
        self.world.screen.note("the team's own index at %s is stopped" % self._team().url)

    # -- the environment, as an administrator sets it ------------------------------

    def _admin(self, arguments, stdin_text=None):
        """`fcon <arguments>` on the server's machine, on the environment's database, with its secrets key."""
        settings = {DATABASE_SETTING: self.world.scenario_database, stack.ENCRYPTION_KEY_SETTING: stack.ENCRYPTION_KEY}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings, stdin_text=stdin_text))
        self.world.screen.command("fcon " + " ".join(arguments), out + err, code)
        if code != 0 or timed_out:
            raise AssertionError("an administrator's command failed: fcon %s, exit %s, timed out %s:\n%s%s"
                                 % (" ".join(arguments), code, timed_out, out, err))  # fmt: skip
        return out + err

    def environment(self, name, protected=False, password=None):
        """The environment started, the team's own index listed for it (with a username and `password`,
        when given) as its only index."""
        self.server.start(name, protected)
        if name in self.listed:
            return
        arguments = [REGISTRY, INDEXES, ADD, self._team().url]
        if password is not None:
            arguments += [USERNAME_FLAG, INDEX_USERNAME, PASSWORD_FLAG]
        self._admin(arguments, stdin_text=None if password is None else password + "\n")
        self.listed.add(name)

    def with_publishing_token(self, environment, token, protected=False, user=None):
        """The environment started, and a publishing token `token` made and used."""
        self.environment(environment, protected)
        self.server.own_publishing_token(token, user)

    def with_viewers_token(self, environment):
        self.environment(environment)
        self.server.own_token("viewer", "viewer")

    def _ready(self, environment):
        """The environment, and an operator's token when the scenario gave none."""
        self.environment(environment)
        if not self.server.has_token():
            self.server.own_token("operator", "operator")

    def look_at_indexes(self, environment):
        """`fcon registry indexes list`, as an administrator."""
        self.environment(environment)
        self.listing = self._admin([REGISTRY, INDEXES, LIST])

    # -- the developer's project -----------------------------------------------------

    def _scratch(self):
        if self._folder is None:
            self._folder = Path(tempfile.mkdtemp(prefix="fcon-package-files-"))
        return self._folder

    def build(self, package_version, libraries=(), bundle=False):
        """The project of `package_version` ("shop-flows 1.3"), using `libraries` ("tidy-dates 2.1"),
        built with `fcon build` (`--bundle` when `bundle`): the package file's path."""
        package, version = split(package_version)
        if self.project.folder is None or self.project.folder.name != package:
            self.project.started_flow(package, FLOW)
        path = self.project.folder / "pyproject.toml"
        path.write_text(_VERSION_LINE.sub('version = "%s"' % version, path.read_text(encoding="utf-8"), count=1),
                        encoding="utf-8")  # fmt: skip
        for library in libraries:
            self.project.use_library(*split(library))
        answer = self.project.build(*([BUNDLE_FLAG] if bundle else []))
        assert answer.exit_code == pc.FINE, answer
        self.built, self.file = (package, version), self.project.package_file(package, version)
        return self.file

    def build_for_newer_flow_library(self, package_version):
        """The project built, then its file's manifest saying a contract past any the server supports."""
        built = self.build(package_version)
        newer = rewritten(built, self._scratch() / built.name, contract=NEWER_CONTRACT)
        shutil.move(newer, built)
        self.world.screen.note("%s's manifest says contract %d" % (built.name, NEWER_CONTRACT))

    def change_and_build_again(self, package_version):
        """The flow's code changed and the project built again under the same version."""
        with (self.project.folder / pc.FLOW_MODULE).open("a", encoding="utf-8") as module:
            module.write(_CHANGED_FLOW)
        self.build(package_version)

    def lock_names_developers_index(self, library):
        """Why the lock of the file built does not name the developer's index as where `library` comes from."""
        name, version = split(library)
        with zipfile.ZipFile(self.file) as archive:
            lock = archive.read(pc.LOCK).decode("utf-8")
        address = self._developers().base
        if address not in lock or self._team().base in lock:
            return "the lock does not name only %s for %s:\n%s" % (address, library, lock)
        return (
            None if '"%s"' % name in lock and '"%s"' % version in lock else "no %s in the lock:\n%s" % (library, lock)
        )

    def _ensure_built(self, package_version):
        if self.built != split(package_version):
            self.build(package_version, libraries=[LIBRARY])

    # -- publishing --------------------------------------------------------------------

    def publish(self, environment, package_version=None):
        """`fcon publish <the file built last> --env <environment>` (the file of `package_version`, built
        with "tidy-dates 2.1" first when it is not the one built last)."""
        if package_version is not None:
            self._ensure_built(package_version)
        self._ready(environment)
        self._marks = (self._developers().mark(), self._team().mark())
        self.answer = self.project.fcon(PUBLISH, str(self.file), ENV_FLAG, environment,
                                        settings=dict(self.server.settings))  # fmt: skip
        return self.answer

    def _address(self):
        parts = urlsplit(self.world.base_url)
        return parts.hostname, parts.port

    def _put(self, path, package, version):
        """The whole file at `path` sent to the API with the token in use: (status, body)."""
        data = Path(path).read_bytes()
        headers = {"Authorization": "Bearer %s" % self.server.token_in_use(), CHECKSUM_HEADER: checksum_of(path),
                   "Content-Type": "application/octet-stream", "Content-Length": str(len(data))}  # fmt: skip
        connection = http.client.HTTPConnection(*self._address(), timeout=stack.COMMAND_TIMEOUT_S)
        try:
            connection.request("PUT", API_PATH % (quote(package), quote(version)), body=data, headers=headers)
            answer = connection.getresponse()
            return answer.status, answer.read().decode("utf-8", errors="replace")
        finally:
            connection.close()

    def published_earlier(self, environment, token, count):
        """The publishing token `token` has published `count` versions of shop-flows in the last hour,
        each a copy of the file built with its own version ("0.0.<n>")."""
        self.with_publishing_token(environment, token)
        self._ensure_built(PACKAGE)
        package, _ = self.built
        for number in range(1, count + 1):
            version = "0.0.%d" % number
            copy = rewritten(self.file, self._scratch() / ("%s-%s.fcon" % (package, version)), version=version)
            status, body = self._put(copy, package, version)
            assert status == 200, "publishing %s %s answered %s: %s" % (package, version, status, body)
        self.world.screen.note("%s published %d versions of %s through the API" % (token, count, package))

    def upload_cut_off(self, environment, package_version):
        """Half the file sent to the API, then the connection closed; waited for until the server logs it."""
        self._ensure_built(package_version)
        self._ready(environment)
        package, version = self.built
        data = self.file.read_bytes()
        head = ("PUT %s HTTP/1.1\r\nHost: %s:%d\r\nAuthorization: Bearer %s\r\n%s: %s\r\n"
                "Content-Type: application/octet-stream\r\nContent-Length: %d\r\n\r\n"
                % (API_PATH % (quote(package), quote(version)), *self._address(), self.server.token_in_use(),
                   CHECKSUM_HEADER, checksum_of(self.file), len(data)))  # fmt: skip
        with socket.create_connection(self._address(), timeout=30) as connection:
            connection.sendall(head.encode("ascii") + data[: len(data) // 2])
        self.cut_off = checksum_of(self.file)
        logged, why = self.server_log.says_within([CUT_OFF % (package, version)])
        assert logged, why
        self.world.screen.note("half of %s sent, then the connection closed" % self.file.name)

    def a_day_later(self):
        """The incomplete upload's times moved back a day, then the sweeper's job run once."""
        moved = 0
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            for query in _A_DAY_EARLIER:
                moved += len(connection.execute(query).fetchall())
        assert moved, "nothing was left incomplete to move back a day"
        self.server.engine("sweep-uploads", {})
        self.world.screen.note("a day later: %d incomplete rows moved back, the sweeper run once" % moved)

    def fill_registry(self, environment):
        """The environment's registry holds as much as its quota allows."""
        self._ready(environment)
        filled = self.server.engine("fill-registry", {})
        self.world.screen.note("the registry holds %s bytes more: its quota of %s is reached"
                               % (filled["added_bytes"], filled["quota_bytes"]))  # fmt: skip

    # -- what came back ------------------------------------------------------------------

    def _ended(self, code, *phrases):
        """Why the latest command did not exit with `code`, saying each phrase, if it did not."""
        answer = self.answer
        missing = [phrase for phrase in phrases if phrase not in answer.output]
        if answer.exit_code != code or missing or "Traceback" in answer.output:
            return "expected exit %d saying %r: %r" % (code, missing, answer)
        return None

    def published(self):
        """Why `fcon publish` did not say the file built last is published, if it did not."""
        package, version = self.built
        return self._ended(FINE, PUBLISHED % (package, version, checksum_of(self.file)))

    def published_if_by_command(self):
        """As `published`, when the scenario published with the command; on the dashboard, no command answered."""
        return None if self.answer is None else self.published()

    def already_published(self, package_version):
        return self._ended(FINE, ALREADY % split(package_version))

    def refused(self, *phrases):
        return self._ended(REFUSED, *phrases)

    def library_line(self, library, source):
        """Why the answer has no line saying `library` was kept from `source`, if it has none."""
        return self._ended(FINE, LIBRARY_LINE % (*split(library), source))

    def _query(self, sql, values):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(sql, values).fetchall()

    def keeps_version(self, package_version, checksum=None):
        """Why the registry does not keep `package_version` published (its install refused or not asked for), its
        file complete (with `checksum`), if so."""
        package, version = split(package_version)
        rows = self._query(_VERSION_ROW, {"package": package, "version": version})
        if [row[1] for row in rows] not in ([PUBLISHED_STATE], [REFUSED_STATE]):
            return "the registry holds %s as %r" % (package_version, rows)
        kept = rows[0][2]
        if checksum is not None and kept != checksum:
            return "%s is kept with the checksum %s, not %s" % (package_version, kept, checksum)
        stored = self._query(_STORED, {"sha256": kept})
        return None if stored and stored[0][0] else "its file %s is not stored whole: %r" % (kept, stored)

    def keeps_no_version(self):
        """Why the registry holds a version, whole or not, if it does."""
        rows = self._query(_VERSIONS, {})
        return "the registry holds %r" % rows if rows else None

    def keeps_built_version(self):
        """Why the registry does not keep the version built last, with the file's checksum, if so."""
        return self.keeps_version("%s %s" % self.built, checksum_of(self.file))

    def keeps_library(self, library, package_version=None):
        """Why the registry does not keep `library` for the version (the one built last), stored whole, if so."""
        package, version = split(package_version) if package_version else self.built
        name, library_version = split(library)
        rows = self._query(_LIBRARY_KEPT, {"package": package, "version": version, "library": name,
                                           "library_version": library_version})  # fmt: skip
        if not rows or not all(complete for _, complete in rows):
            return "the registry keeps %r of %s for %s %s" % (rows, library, package, version)
        return None

    def fetched_from_team_index(self, library):
        """Why `library`'s wheel was not fetched from the team's own index during the publish, if it was not."""
        filename, _ = tidy_dates()
        asked = self._team().asked(self._marks[1])
        if self._team().file_path(filename) not in asked:
            return "the team's own index was asked only %r" % asked
        return self.library_line(library, FETCHED)

    def nothing_fetched_from_developers_index(self):
        asked = self._developers().asked(self._marks[0])
        return None if not asked else "the other address was asked %r during the publish" % asked

    def keeps_nothing_of(self, package_version, checksum):
        """Why the registry still holds something of the file `checksum` or of `package_version`, if it does."""
        package, version = split(package_version)
        problems = []
        rows = self._query(_VERSION_ROW, {"package": package, "version": version})
        if rows:
            problems.append("%s is held as %r" % (package_version, rows))
        stored = self._query(_STORED, {"sha256": checksum})
        if stored:
            problems.append("its file %s is stored: %r" % (checksum, stored))
        chunks = self._query(_CHUNKS, {"sha256": checksum})[0][0]
        if chunks:
            problems.append("%d chunks of its file are stored" % chunks)
        return "; ".join(problems) or None

    def keeps_nothing_of_built(self):
        return self.keeps_nothing_of("%s %s" % self.built, checksum_of(self.file))

    def keeps_nothing_of_cut_off(self):
        return self.keeps_nothing_of("%s %s" % self.built, self.cut_off)

    def audit_problems(self, package_version, token):
        """Why the audit log does not record the publish of `package_version`, with the checksum of the file
        built, by the token `token`, if it does not."""
        package, version = split(package_version)
        token_ids = self._query(_TOKEN_ID, {"name": token})
        package_ids = self._query(_PACKAGE_ID, {"name": package})
        if len(token_ids) != 1 or len(package_ids) != 1:
            return "the token %s is %r and the package %s is %r" % (token, token_ids, package, package_ids)
        return self.audit_log.publish_problems(str(package_ids[0][0]), version, checksum_of(self.file),
                                               "token:%s" % token_ids[0][0])  # fmt: skip

    def index_listed_with_password_set(self):
        """Why the list does not show the team's own index with its password as set, and never the password."""
        output = self.listing
        if INDEX_PASSWORD in output:
            return "the list shows the password: %s" % output
        rows = [re.split(r"\s{2,}", line.strip()) for line in output.splitlines() if self._team().url in line]
        if [row[-1] for row in rows] != [PASSWORD_SET]:
            return "the list does not show %s with its password set:\n%s" % (self._team().url, output)
        return None

    def close(self):
        if self.team_index is not None:
            self.team_index.stop()
        if self._folder is not None:
            shutil.rmtree(self._folder, ignore_errors=True)
