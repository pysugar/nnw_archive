"""Optional local transport. Only PKM can create a receiver or acknowledge an import."""

from __future__ import annotations

import errno
import json
import os
import re
import socket
import stat
import time
from pathlib import Path
from uuid import uuid4

from .pkm_contract import CAPTURE, RECEIPT, CaptureError, unique_object

MAX_REQUEST = 4 * 1024 * 1024
MAX_RECEIPT = 4096
TIMEOUT = 10.0
REJECTIONS = {"vault_unavailable", "conflict", "too_large", "unsupported", "declined", "busy"}


def read_receipt(raw: bytes, request_id: str) -> dict[str, str]:
    """Only forward known receipt fields. Never echo a Vault path, error detail or URL."""
    invalid = CaptureError("unconfirmed", 502)
    if not raw.endswith(b"\n") or raw.count(b"\n") != 1 or len(raw) > MAX_RECEIPT:
        raise invalid
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise invalid from None
    if not isinstance(data, dict) or data.get("contract") != RECEIPT or data.get("request_id") != request_id:
        raise invalid
    if data.get("status") == "rejected":
        code = data.get("code")
        if isinstance(code, str) and code in REJECTIONS:
            raise CaptureError(code, 409)
        raise invalid
    if (data.get("status") not in ("created", "duplicate") or data.get("kind") not in ("bookmark", "note", "article")
            or not isinstance(data.get("item_id"), str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", data["item_id"])):
        raise invalid
    return {key: data[key] for key in ("contract", "request_id", "status", "kind", "item_id")}


class LocalReceiver:
    """PKM may register a private, user-owned socket. Never launch or discover a running app."""

    def __init__(self, directory: Path):
        self.path = directory / "pkm" / "capture-v1.sock"

    def available(self) -> bool:
        if not hasattr(socket, "AF_UNIX") or not hasattr(os, "getuid"):
            return False
        try:
            parent, entry = self.path.parent.lstat(), self.path.lstat()
        except OSError:
            return False
        return (stat.S_ISDIR(parent.st_mode) and not parent.st_mode & 0o077
                and stat.S_ISSOCK(entry.st_mode) and parent.st_uid == entry.st_uid == os.getuid())

    def submit(self, article: dict) -> dict[str, str]:
        request_id = uuid4().hex
        capture = {"contract": CAPTURE, "intent": "collect", "request_id": request_id, "article": article}
        raw = json.dumps(capture, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(raw) > MAX_REQUEST:
            raise CaptureError("too_large", 413)
        if not self.available():
            raise CaptureError("not_connected", 503)
        sent = False
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as pipe:
                pipe.settimeout(1)
                pipe.connect(os.fspath(self.path))
                deadline = time.monotonic() + TIMEOUT
                sent = True
                pipe.settimeout(TIMEOUT)
                pipe.sendall(raw)
                try:
                    pipe.shutdown(socket.SHUT_WR)
                except OSError as exc:
                    # A fast receiver can close after the LF but before our half-close on macOS.
                    # Still read and validate its buffered response. An empty reply remains unconfirmed.
                    if exc.errno != errno.ENOTCONN:
                        raise
                reply = bytearray()
                while len(reply) <= MAX_RECEIPT and b"\n" not in reply:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    pipe.settimeout(remaining)
                    chunk = pipe.recv(MAX_RECEIPT + 1 - len(reply))
                    if not chunk:
                        break
                    reply.extend(chunk)
                return read_receipt(bytes(reply), request_id)
        except OSError:
            # The receiver may have written the item before losing the connection.
            if sent:
                raise CaptureError("unconfirmed", 502) from None
            raise CaptureError("not_connected", 503) from None
