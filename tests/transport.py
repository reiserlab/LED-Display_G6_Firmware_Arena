"""The host link (README.md, "Host link") and the serial port, for the tests and the scripts.

One frame, both directions:

    F5 | N u16 LE | request | opcode | body (N - 1 bytes) | CRC-16/CCITT-FALSE u16 LE over bytes 1..3+N

On the wire every byte behind the F5 is escaped (F5 as F6 01, F6 as F6 02), so an F5 is always the
start of a frame. N and the check sum are counted before that.

A command's body is its arguments. A reply's body is a status byte (0 = done) and the payload,
and it carries the request number and the opcode of its command. Request number 0 is a frame
the controller sends by itself: debug text, which the functions here collect as `diag_lines`.

Every result is (status, echo, payload_bytes, diag_lines), echo being the reply's opcode.
"""

import binascii
import os
import random
import re
import struct
import time

try:
    import serial
except ImportError:
    serial = None

from .commands import (GET_PATTERN_BLOCK_CMD, SET_PATTERN_FILENAME_CMD, UPLOAD_BEGIN_CMD,
                       UPLOAD_CANCEL_CMD, UPLOAD_CHUNK_CMD, UPLOAD_COMMIT_CMD)

# Set to "1" by tests/conftest.py for a host-only run (`--host-only`, pixi run
# test-host): no transport of this module opens, whoever constructs it. It is an
# environment variable so that a program started by a test inherits it.
HOST_ONLY_ENV = "ARENA_HOST_ONLY"

MARKER = 0xF5
COMMAND_N_MAX = 8125      # a 16-level frame of 40 panels
REPLY_N_MAX = 4110        # a block read of 4096 bytes
_BAD_ESCAPE = re.compile(rb"\xF6(?![\x01\x02]|\Z)")
UPLOAD_STAGING = 0        # upload targets besides the pattern indexes 1..n
UPLOAD_FIRMWARE = 0xFF02
CHUNK = 4096


def _refuse_in_host_only_run(what):
    if os.environ.get(HOST_ONLY_ENV) == "1":
        raise RuntimeError(f"host tests only (--host-only): {what} is not opened")


def encode_frame(request: int, opcode: int, body: bytes = b"") -> bytes:
    core = struct.pack("<HBB", 1 + len(body), request, opcode) + bytes(body)
    core += struct.pack("<H", binascii.crc_hqx(core, 0xFFFF))
    return bytes([MARKER]) + core.replace(b"\xF6", b"\xF6\x02").replace(b"\xF5", b"\xF6\x01")


_request = random.randrange(255)


def next_request() -> int:
    """1 to 255, from a random start: a reply to an earlier program does not fit."""
    global _request
    _request = _request % 255 + 1
    return _request


def build_frame(cmd: int, params: bytes = b"") -> bytes:
    """A command as the next request."""
    return encode_frame(next_request(), cmd, params)


def _decode(part: bytes, n_max: int):
    """What stands behind one marker: (request, opcode, body) of a good frame, None when it is
    none, or False when bytes are missing."""
    bad = _BAD_ESCAPE.search(part)
    if bad:
        part = part[:bad.start()]
    elif part.endswith(b"\xF6"):
        part = part[:-1]                      # the other half of the escape is missing
    core = part.replace(b"\xF6\x01", b"\xF5").replace(b"\xF6\x02", b"\xF6")
    n = int.from_bytes(core[:2], "little")
    if len(core) >= 2 and not 1 <= n <= n_max:
        return None
    if len(core) < 2 or len(core) < n + 5:
        return None if bad else False
    if binascii.crc_hqx(core[:n + 3], 0xFFFF) != core[n + 3] | core[n + 4] << 8:
        return None
    return core[2], core[3], core[4:n + 3]


def split_frames(buf: bytes, n_max: int = REPLY_N_MAX):
    """([(request, opcode, body), ...], rest): the good frames in buf, and the start of an
    incomplete one at its end. Bytes that are no frame are skipped."""
    parts = bytes(buf).split(b"\xF5")[1:]     # an F5 is always the start of a frame
    decoded = [_decode(p, n_max) for p in parts]
    rest = b"\xF5" + parts[-1] if decoded and decoded[-1] is False else b""
    return [f for f in decoded if f], rest


def parse_response(buf: bytes) -> tuple:
    """(status, echo, payload, diag_lines) of the first reply in buf.
    ValueError when there is no whole reply in it yet."""
    diag_lines = []
    for request, opcode, body in split_frames(buf)[0]:
        if request == 0:
            diag_lines.append(body.decode("utf-8", errors="replace"))
        elif body:
            return body[0], opcode, body[1:], diag_lines
    raise ValueError("no whole reply yet")


class Transport:
    """What a controller connection offers on top of _send() and _next_reply()."""

    def _send(self, data: bytes):
        raise NotImplementedError

    def _next_reply(self, timeout: float, request: int = None) -> tuple:
        """The next reply (request, status, echo, payload, diag_lines), or the one to `request`:
        others are dropped then. RuntimeError when the time is up."""
        raise NotImplementedError

    def exchange(self, frame: bytes, timeout: float = 1.0) -> tuple:
        """Send one built frame: (status, echo, payload, diag_lines) of its reply."""
        request, opcode, _ = split_frames(frame, COMMAND_N_MAX)[0][0]
        self._send(frame)
        _, status, echo, payload, diag = self._next_reply(timeout, request=request)
        if echo != opcode:
            raise RuntimeError(f"reply to 0x{opcode:02X} names opcode 0x{echo:02X}")
        return status, echo, payload, diag

    def command(self, cmd: int, params: bytes = b"", timeout: float = 1.0) -> tuple:
        return self.exchange(build_frame(cmd, params), timeout)

    def upload_file(self, idx: int, data: bytes, timeout: float = 30.0, chunk: int = CHUNK) -> tuple:
        """Store `data`: idx 0 = the staging file (rename_file(0, name) makes it a pattern),
        1..n = replace that pattern, UPLOAD_FIRMWARE = the panel firmware image.

        Returns the reply that ended it: the commit's (its payload is the CRC-32), or the first
        one with a status other than 0; that upload is then given up.
        """
        deadline = time.monotonic() + timeout
        crc = binascii.crc32(data)
        r = self.command(UPLOAD_BEGIN_CMD, struct.pack("<HII", idx, len(data), crc), 5.0)
        if r[0]:
            return r
        chunk = min(chunk, struct.unpack("<H", r[2])[0])
        done = False
        try:
            for at in range(0, len(data), chunk):
                if time.monotonic() > deadline:
                    raise RuntimeError(f"upload timeout ({timeout}s) at {at} of {len(data)} bytes")
                r = self.command(UPLOAD_CHUNK_CMD, struct.pack("<I", at) + data[at:at + chunk], 5.0)
                if r[0]:
                    return r
            r = self.command(UPLOAD_COMMIT_CMD, timeout=10.0)
            done = r[0] == 0
        finally:
            if not done:                      # an open upload keeps other commands out for 30 s
                try:
                    self.command(UPLOAD_CANCEL_CMD, timeout=5.0)
                except (RuntimeError, OSError):
                    pass                      # the first error is the one to report
        if done and struct.unpack("<I", r[2])[0] != crc:
            raise RuntimeError("the commit names another CRC-32")
        return r

    def rename_file(self, idx: int, new_name: str, timeout: float = 5.0) -> tuple:
        """Name the staging file (idx 0) or rename a pattern; the payload is its new index u16."""
        name = new_name.encode("ascii")
        return self.command(SET_PATTERN_FILENAME_CMD, struct.pack("<HB", idx, len(name)) + name, timeout)

    def read_block(self, idx: int, offset: int, length: int = CHUNK, timeout: float = 5.0) -> tuple:
        """One GET_PATTERN_BLOCK: (status, echo, payload, diag_lines), the payload as sent."""
        return self.command(GET_PATTERN_BLOCK_CMD, struct.pack("<HIH", idx, offset, length), timeout)

    def download_file(self, idx: int, timeout: float = 30.0, block: int = CHUNK) -> tuple:
        """A whole file in block reads: (status, echo, file_bytes, diag_lines). idx 0xFF00 and
        0xFF01 are the two manifests."""
        deadline = time.monotonic() + timeout
        data, first = bytearray(), None
        while True:
            st, echo, p, diag = self.read_block(idx, len(data), block)
            if st:
                return st, echo, b"", diag
            size, offset, generation, index = struct.unpack_from("<IIHH", p)
            if (offset, index) != (len(data), idx):
                raise RuntimeError(f"block read: asked for {idx} at {len(data)}, got {index} at {offset}")
            first = first or (size, generation)
            if (size, generation) != first:
                raise RuntimeError("the pattern list changed during the download")
            data += p[12:]
            if len(data) >= size:
                return 0, echo, bytes(data), diag
            if len(p) == 12:
                raise RuntimeError(f"block read: no bytes at {len(data)} of {size}")
            if time.monotonic() > deadline:
                raise RuntimeError(f"download timeout ({timeout}s) at {len(data)} of {size} bytes")


class SerialTransport(Transport):
    """The controller's USB serial port."""

    def __init__(self, port: str, baud: int = 115200, settle: float = 0.3):
        self.port = port
        self.baud = baud
        self.settle = settle
        self._ser = None
        self._buf = b""          # the start of a frame
        self._frames = []        # whole ones not asked for yet

    def open(self):
        _refuse_in_host_only_run(f"serial port {self.port}")
        self._ser = serial.Serial(self.port, baudrate=self.baud, timeout=0.2, write_timeout=5.0)
        time.sleep(self.settle)
        self.drop_input()

    def drop_input(self):
        """Forget what came so far. Reads until 20 ms bring nothing (at most 1 s): macOS holds up
        to 1 MB outside the buffer that reset_input_buffer() empties."""
        self._ser.reset_input_buffer()
        self._ser.timeout = 0.02
        end = time.monotonic() + 1.0
        while time.monotonic() < end and self._ser.read(max(1, self._ser.in_waiting)):
            pass
        self._buf, self._frames = b"", []

    def close(self):
        if self._ser:
            ser, self._ser = self._ser, None
            try:
                ser.close()
            except OSError:
                pass   # the CDC node is gone (controller reset)

    def _send(self, data: bytes):
        # No flush(): it has no time limit, and the controller stops reading while a reply waits.
        self._ser.write(data)

    def _next_reply(self, timeout: float, request: int = None) -> tuple:
        deadline = time.monotonic() + timeout
        diag = []
        while True:
            frames, self._buf = split_frames(self._buf)
            self._frames += frames
            while self._frames:
                number, opcode, body = self._frames.pop(0)
                if number == 0:
                    diag.append(body.decode("utf-8", errors="replace"))
                elif body and request in (None, number):
                    return number, body[0], opcode, body[1:], diag
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError(f"serial response timeout ({timeout}s)")
            self._ser.timeout = min(0.2, max(0.001, left))
            self._buf += self._ser.read(max(1, self._ser.in_waiting))
