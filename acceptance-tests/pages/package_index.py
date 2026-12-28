"""A package index of the scenario's own, and the libraries it serves: the
package-registry scenarios (task 1.1).

A package index is a folder of wheels served over the simple repository API:
a library's page at `<index>/<name>/` lists its files, as PEP 691 JSON when
asked for it, else as PEP 503 HTML, each with its address (`/files/<file>`)
and its SHA-256. This one is a small HTTP server on 127.0.0.1, on a port of its
own, in a thread of the scenario's. It notes every path asked of it, so a
scenario can say what was fetched from it; it can be told to serve a library
with other contents under the same file name; and it can be stopped, after
which its address refuses every connection (an index that can't be reached).
It answers with `Cache-Control: no-cache`, so uv asks it again rather than
trusting what it kept from another scenario's index on the same port.

The wheels are made here, byte for byte the same each time (the same contents,
times and order), so two indexes serving "tidy-dates 2.1" serve one file:

- "tidy-dates 2.1", a pure library (`py3-none-any`): one module.
- "fast-sums 1.0", a library with a ready-made build for Linux on x86-64
  only (`cp314-cp314-manylinux_2_17_x86_64`), none for ARM processors.
- the flow library "fcon-sdk", the command line "fcon-cli" and the server
  "fcon-server", as placeholders of version 0.0.0 with no dependencies. A
  new project names them, so uv must find them to lock it, and a scenario
  never asks the published index. Only the lock needs them: `fcon build` checks and imports the
  project with the workspace's own flow library, and the package file's lock
  leaves the flow library out (the contract version covers it).

The developer's package index (`DevelopersIndex`) is the one a developer's
project locks its libraries from, the address its lock then names: `fcon
build` runs `uv lock`, so every scenario that builds a project points it there
(`lock_from_it`), in the project's own `pyproject.toml`, as a team points its
projects at its own index. An environment's index is another one, of the
package-registry scenarios' own (pages/package_publishing.py).

Every library name, version, file name and module text the steps rely on
lives here.
"""

import base64
import hashlib
import html
import io
import json
import re
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The libraries of the scenarios, as "name version".
TIDY_DATES, TIDY_DATES_VERSION = "tidy-dates", "2.1"
FAST_SUMS, FAST_SUMS_VERSION = "fast-sums", "1.0"
FLOW_LIBRARY, COMMAND_LINE, SERVER, PLACEHOLDER_VERSION = "fcon-sdk", "fcon-cli", "fcon-server", "0.0.0"

PURE = "py3-none-any"
X86_64_ONLY = "cp314-cp314-manylinux_2_17_x86_64"
JSON_PAGE = "application/vnd.pypi.simple.v1+json"  # PEP 691
HTML_PAGE = "application/vnd.pypi.simple.v1+html"  # PEP 503, as PEP 691 names it
SIMPLE, FILES = "/simple/", "/files/"

_WHEN = (2026, 12, 1, 0, 0, 0)  # every member's time, so a wheel's bytes never change


def project_name(name):
    """A library's name as an index's address takes it (PEP 503): "Tidy_Dates" -> "tidy-dates"."""
    out, dash = [], False
    for character in name.lower():
        if character in "-_.":
            dash = True
            continue
        if dash and out:
            out.append("-")
        dash = False
        out.append(character)
    return "".join(out)


def _record_hash(data):
    """A wheel's RECORD hash of `data`: sha256=<URL-safe base64, unpadded>."""
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def wheel(name, version, tag=PURE, module_text="", extras=()):
    """A wheel of `name` `version`, tagged `tag`, holding one module whose text is `module_text`:
    (its file name, its bytes). `extras` are extras it offers, each with nothing to install."""
    distribution = name.replace("-", "_")
    info = "%s-%s.dist-info" % (distribution, version)
    metadata = "Metadata-Version: 2.1\nName: %s\nVersion: %s\nRequires-Python: >=3.9\n" % (name, version)
    metadata += "".join("Provides-Extra: %s\n" % extra for extra in extras)
    pure = tag == PURE
    members = [
        ("%s/__init__.py" % distribution, ('"""%s %s, for the acceptance scenarios."""\n%s' % (name, version, module_text))),
        ("%s/METADATA" % info, metadata),
        ("%s/WHEEL" % info, "Wheel-Version: 1.0\nGenerator: fcon-acceptance\nRoot-Is-Purelib: %s\nTag: %s\n"
                            % ("true" if pure else "false", tag)),
    ]  # fmt: skip
    record = "".join("%s,%s,%d\n" % (path, _record_hash(text.encode()), len(text.encode())) for path, text in members)
    members.append(("%s/RECORD" % info, record + "%s/RECORD,,\n" % info))
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in members:
            member = zipfile.ZipInfo(path, date_time=_WHEN)
            member.compress_type = zipfile.ZIP_DEFLATED
            member.external_attr = 0o644 << 16
            archive.writestr(member, text)
    return "%s-%s-%s.whl" % (distribution, version, tag), data.getvalue()


def tidy_dates(other_contents=False):
    """The wheel of "tidy-dates 2.1": (its file name, its bytes); with `other_contents`, a file of the same
    name whose code differs."""
    code = "def tidy(day):\n    return day.isoformat()\n"
    if other_contents:
        code += "\nSOMETHING_ELSE = True\n"
    return wheel(TIDY_DATES, TIDY_DATES_VERSION, module_text=code)


def fast_sums():
    """The wheel of "fast-sums 1.0", built for Linux on x86-64 only: (its file name, its bytes)."""
    return wheel(
        FAST_SUMS, FAST_SUMS_VERSION, tag=X86_64_ONLY, module_text="def total(values):\n    return sum(values)\n"
    )


def placeholders():
    """The product's packages a new project names, as placeholders: [(name, (file name, bytes))]."""
    return [
        (FLOW_LIBRARY, wheel(FLOW_LIBRARY, PLACEHOLDER_VERSION, extras=("testing",))),
        (COMMAND_LINE, wheel(COMMAND_LINE, PLACEHOLDER_VERSION)),
        (SERVER, wheel(SERVER, PLACEHOLDER_VERSION)),
    ]


def sha256(data):
    """The SHA-256 of `data`, as 64 lower-case hex digits."""
    return hashlib.sha256(data).hexdigest()


class PackageIndex:
    """A package index on 127.0.0.1, serving the wheels it is given, noting every path asked."""

    def __init__(self, label):
        self.label = label  # how the scenario calls it: "the team's own index", "another address"
        self._files = {}  # project name -> {file name: bytes}
        self._asked = []  # every path asked, in order
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, name="index-%d" % self.port, daemon=True)
        self._thread.start()
        self.running = True

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    @property
    def url(self):
        """The simple API's address, as a package index is listed: http://127.0.0.1:<port>/simple/."""
        return self.base + SIMPLE

    def serve(self, name, filename, data):
        """From now on the index lists `filename` of the library `name`, with `data` as its bytes."""
        with self._lock:
            self._files.setdefault(project_name(name), {})[filename] = data

    def serve_wheels(self, name, wheels):
        for filename, data in wheels:
            self.serve(name, filename, data)

    def asked(self, since=0):
        """The paths asked of the index, oldest first, from the `since`-th on."""
        with self._lock:
            return list(self._asked[since:])

    def mark(self):
        """How many paths were asked so far: give it to asked() to read only what came after."""
        with self._lock:
            return len(self._asked)

    def file_path(self, filename):
        """The path a file is fetched at."""
        return FILES + filename

    def stop(self):
        """The index stops: its address refuses every connection from now on."""
        if self.running:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)
            self.running = False

    close = stop

    # -- the HTTP side -------------------------------------------------------------

    def _page(self, project, accept):
        """A library's page: (content type, body), or None when the index has no such library."""
        with self._lock:
            files = dict(self._files.get(project, {}))
        if not files:
            return None
        listed = [(filename, self.base + FILES + filename, sha256(data)) for filename, data in sorted(files.items())]
        if JSON_PAGE in accept:
            body = {
                "meta": {"api-version": "1.0"},
                "name": project,
                "files": [{"filename": name, "url": url, "hashes": {"sha256": digest}} for name, url, digest in listed],
            }
            return JSON_PAGE, json.dumps(body).encode()
        anchors = "".join(
            '<a href="%s#sha256=%s">%s</a><br>\n' % (html.escape(url), digest, html.escape(name))
            for name, url, digest in listed
        )
        page = "<!DOCTYPE html><html><body><h1>%s</h1>\n%s</body></html>\n" % (html.escape(project), anchors)
        return HTML_PAGE, page.encode()

    def _file(self, filename):
        with self._lock:
            for files in self._files.values():
                if filename in files:
                    return files[filename]
        return None

    def _answer(self, path, accept):
        """(status, content type, body) for a GET of `path`."""
        if path.startswith(SIMPLE):
            project = path[len(SIMPLE) :].strip("/")
            page = self._page(project_name(project), accept) if project and "/" not in project else None
            return (404, "text/plain", b"not found\n") if page is None else (200, page[0], page[1])
        if path.startswith(FILES):
            data = self._file(path[len(FILES) :])
            return (404, "text/plain", b"not found\n") if data is None else (200, "application/octet-stream", data)
        return 404, "text/plain", b"not found\n"

    def _handler(self):
        index = self

        class Handler(BaseHTTPRequestHandler):
            def _respond(self, send_body):
                path = self.path.split("?", 1)[0].split("#", 1)[0]
                with index._lock:
                    index._asked.append(path)
                status, content_type, body = index._answer(path, self.headers.get("Accept", ""))
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                if send_body:
                    self.wfile.write(body)

            def do_GET(self):  # noqa: N802 - the standard library's name
                self._respond(send_body=True)

            def do_HEAD(self):  # noqa: N802 - the standard library's name
                self._respond(send_body=False)

            def log_message(self, format, *args):  # noqa: A002 - the standard library's signature
                pass  # the paths are noted; the run's output stays quiet

        return Handler


# What a project's pyproject.toml gets, so uv locks its libraries from the developer's index.
_UV_CONFIG = """
# Where uv finds the libraries this project uses: the developer's package index (the acceptance suite's).
[[tool.uv.index]]
name = "%(name)s"
url = "%(url)s"
explicit = true

[tool.uv.sources]
%(sources)s
"""
_INDEX_NAME = "developers-index"
# The part of a new project's pyproject.toml that names the published index (fcon new writes it): from
# its comment to the next table after its sources. The developer's index takes its place.
_PUBLISHED_INDEX = re.compile(r"# Feather Connect's own packages come from.*?\n(?=\[build-system\])", re.DOTALL)
_DEPENDENCIES = re.compile(r"^dependencies = \[(.*)\]$", re.MULTILINE)


class DevelopersIndex:
    """The package index a developer's projects lock their libraries from: the placeholders of the
    product's packages, "tidy-dates 2.1" and "fast-sums 1.0"; started when first needed."""

    def __init__(self):
        self.index = None

    def started(self):
        if self.index is None:
            self.index = PackageIndex("the developer's package index")
            for name, placeholder in placeholders():
                self.index.serve_wheels(name, [placeholder])
            self.index.serve_wheels(TIDY_DATES, [tidy_dates()])
            self.index.serve_wheels(FAST_SUMS, [fast_sums()])
        return self.index

    def lock_from_it(self, folder, uses=()):
        """The project in `folder` locks its libraries from this index, and uses the libraries `uses`
        ("name==version") besides the ones it names; its pyproject.toml is changed once for each."""
        index = self.started()
        path = folder / "pyproject.toml"
        text = path.read_text(encoding="utf-8")
        found = _DEPENDENCIES.search(text)
        assert found, "no dependencies line in %s:\n%s" % (path, text)
        named = [each.strip() for each in found.group(1).split(",") if each.strip()]
        named += ['"%s"' % each for each in uses if '"%s"' % each not in named]
        text = text[: found.start()] + "dependencies = [%s]" % ", ".join(named) + text[found.end() :]
        if _INDEX_NAME not in text:
            text = _PUBLISHED_INDEX.sub("", text)
            sources = "".join(
                '%s = { index = "%s" }\n' % (name, _INDEX_NAME)
                for name in (FLOW_LIBRARY, COMMAND_LINE, SERVER, TIDY_DATES, FAST_SUMS)
            )
            text += _UV_CONFIG % {"name": _INDEX_NAME, "url": index.url, "sources": sources}
        path.write_text(text, encoding="utf-8")

    def close(self):
        if self.index is not None:
            self.index.stop()
