"""An upload as a browser sends it, message by message, for the tests of the gate and of publishing on the Packages page.

`form_parts`: the body of a multipart form, its fields and files in order. `Arriving`: a `receive`
giving a body's messages and counting those taken, then a disconnect or silence. `answer_to`:
what an app answers a request made by hand, where the test client would send the body whole.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from fastapi.testclient import TestClient
from starlette.types import Message

BOUNDARY = "a-browser-boundary"
FORM_TYPE = f"multipart/form-data; boundary={BOUNDARY}"


@dataclass(frozen=True)
class AFile:
    """A file of a form: the name the browser gives it, and its bytes."""

    name: str
    data: bytes


def form_parts(fields: Sequence[tuple[str, str | AFile]], *, ends: bool = True) -> bytes:
    """The body of a multipart form with `fields` in order, without its last line when it does not end."""
    body = b""
    for name, value in fields:
        about, data = f'name="{name}"', value.encode() if isinstance(value, str) else value.data
        if isinstance(value, AFile):
            about += f'; filename="{value.name}"\r\nContent-Type: application/octet-stream'
        body += f"--{BOUNDARY}\r\nContent-Disposition: form-data; {about}\r\n\r\n".encode() + data + b"\r\n"
    return body + (f"--{BOUNDARY}--\r\n".encode() if ends else b"")


@dataclass
class Arriving:
    """A request's body arriving in `chunks`; after them it is whole, unless it is `cut_off` or goes `silent`."""

    chunks: Sequence[bytes]
    cut_off: bool = False
    silent: bool = False
    taken: int = 0

    async def __call__(self) -> Message:
        """The next message: a chunk, or what comes after the last."""
        at, self.taken = self.taken, self.taken + 1
        if at < len(self.chunks):
            is_last = at == len(self.chunks) - 1 and not (self.cut_off or self.silent)
            return {"type": "http.request", "body": self.chunks[at], "more_body": not is_last}
        if self.silent:
            await asyncio.Event().wait()
        return {"type": "http.disconnect"}


@dataclass
class Answered:
    """An answer sent by hand: its status, its headers and its body."""

    status: int = 0
    headers: dict[str, str] = field(default_factory=dict[str, str])
    text: str = ""


def answer_to(client: TestClient, path: str, arriving: Arriving, content_type: str = FORM_TYPE) -> Answered:
    """What the client's app answers a POST of `arriving` to `path`, with the client's cookies."""
    cookies = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
    headers = [(b"host", b"testserver"), (b"cookie", cookies.encode()), (b"content-type", content_type.encode())]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    answered = Answered()

    async def send(message: Message) -> None:
        """Keeps what the app answers."""
        if message["type"] == "http.response.start":
            answered.status = message["status"]
            answered.headers = {name.decode(): value.decode() for name, value in message["headers"]}
        else:
            answered.text += message.get("body", b"").decode()

    asyncio.run(client.app(scope, arriving, send))  # pyright: ignore[reportArgumentType]  # an ASGI call by hand
    return answered
