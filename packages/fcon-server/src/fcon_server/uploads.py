"""Receiving a form with one file, as it arrives (publish-page-and-roles, design decisions 2 and 3).

`UploadForm` reads a request's multipart form through Starlette's parser, which keeps the file in a
temporary file: in memory up to 1 MB, then on disk, in the folder `TMPDIR` names. It never waits or
fills the disk without end: an upload that sends nothing for `STALLED_AFTER_S`, or takes longer than
`LONGEST_S` in all, is ended, and one over its most bytes is no longer kept. What still arrives of a refused upload is thrown away, up to
`THROWN_AWAY_BYTES`, because a browser shows no answer to a form it is still sending. The Packages page
calls it, decides who may send a file, and publishes it.
"""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from typing import BinaryIO

from fastapi import Request
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

logger = logging.getLogger("fcon.registry")

FILE_FIELD = "file"
STALLED_AFTER_S = 60.0  # an upload that sends nothing for this long is ended (design decision 3)
LONGEST_S = 3_600.0  # an upload arriving a little at a time is ended too (design decision 3)
FORM_BYTES = 64_000  # what a form may have besides its file: the lines around it and the other fields
THROWN_AWAY_BYTES = 1_000_000_000  # how much more of a refused upload is read, so that the browser shows why
_MOST_FIELDS = 5
_LONGEST_FIELD = 1_000


class UploadRefusedError(Exception):
    """An upload that gives no file, answered with `status`; its text says what to do."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status


class UploadTooLargeError(Exception):
    """An upload over its most bytes: `size` is what it declares, or what had arrived if that is more."""

    def __init__(self, size: int) -> None:
        super().__init__(f"{size} bytes")
        self.size = size


class _WholeFormParser(MultiPartParser):
    """Starlette's parser, which refuses a form that stops before its last line, so its file is closed too."""

    def __init__(self, headers: Headers, stream: AsyncGenerator[bytes]) -> None:
        super().__init__(
            headers, self._until_its_end(stream), max_files=1, max_fields=_MOST_FIELDS, max_part_size=_LONGEST_FIELD
        )
        self._has_ended = False

    def on_end(self) -> None:
        """Notes the form's last line."""
        super().on_end()
        self._has_ended = True

    async def _until_its_end(self, stream: AsyncGenerator[bytes]) -> AsyncGenerator[bytes]:
        """The stream, which must hold the form's last line."""
        async for chunk in stream:
            yield chunk
        if not self._has_ended:
            raise MultiPartException("the form stops before its last line")


class UploadForm:
    """A request's form with one file of at most `most_bytes`; `close` it when the request ends, whatever happens."""

    def __init__(self, request: Request, most_bytes: int) -> None:
        self._declared = request.headers.get("content-length", "")
        self._says_its_type = "content-type" in request.headers
        self._ends_at = time.monotonic() + LONGEST_S
        self._stream = request.stream()
        self._parser = _WholeFormParser(request.headers, self._arriving(most_bytes + FORM_BYTES))

    async def receive(self) -> tuple[BinaryIO, int]:
        """The file once it has all arrived, at its start, and its size.

        Raises `UploadRefusedError` or `UploadTooLargeError`, once the rest is thrown away, and
        `ClientDisconnect` for a sender who went away; nothing is then kept.
        """
        try:
            if not self._says_its_type:
                raise MultiPartException("the request does not say what it sends")
            await self._parser.parse()
        except MultiPartException:
            await self.throw_away()
            raise UploadRefusedError(400, "The form did not arrive whole: publish the file again.") from None
        except UploadRefusedError, UploadTooLargeError:
            await self.throw_away()
            raise
        except OSError:
            logger.exception("an uploaded file could not be kept while it arrived: is the disk TMPDIR names full?")
            await self.throw_away()
            raise UploadRefusedError(
                507, "The server has no room to receive the file: ask an administrator to free disk space on it."
            ) from None
        file = next((value for name, value in self._parser.items if name == FILE_FIELD), None)
        if not isinstance(file, UploadFile) or not file.size:
            raise UploadRefusedError(400, "Choose the package file: fcon build --bundle writes it in dist/.")
        return file.file, file.size

    def field(self, name: str) -> str:
        """The text of the field `name`, or "" when the form has none, or none had arrived."""
        return next((value for each, value in self._parser.items if each == name and isinstance(value, str)), "")

    async def throw_away(self) -> None:
        """Reads what still arrives and keeps none of it: at most `THROWN_AWAY_BYTES`, then no more."""
        try:
            async for _ in self._arriving(THROWN_AWAY_BYTES):
                pass
        except UploadRefusedError, UploadTooLargeError, ClientDisconnect:
            return  # enough was read: the answer closes the connection

    async def close(self) -> None:
        """Deletes the temporary file; the parser has deleted one that did not arrive whole."""
        for _, value in self._parser.items:
            if isinstance(value, UploadFile):
                await value.close()

    async def _arriving(self, most: int) -> AsyncGenerator[bytes]:
        """The request's bytes as they arrive, at most `most`; refuses more, and a sender who stopped or takes too long."""
        arrived = 0
        while True:
            try:
                async with asyncio.timeout(min(STALLED_AFTER_S, self._ends_at - time.monotonic())):
                    chunk = await anext(self._stream, None)
            except TimeoutError:
                raise UploadRefusedError(
                    408, "The upload stopped arriving, or took over an hour: publish the file again."
                ) from None
            if chunk is None:
                return
            arrived += len(chunk)
            if arrived > most:
                raise UploadTooLargeError(max(arrived, int(self._declared) if self._declared.isdecimal() else 0))
            yield chunk
