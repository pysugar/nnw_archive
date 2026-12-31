"""Local PKM article CLI v1. Only the CLI owns Vault access, networking and deduplication."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .pkm_contract import MAX_MARKDOWN, CaptureError, unique_object

REQUEST = "pkm.article.capture.v1"
RECEIPT = "pkm.article.receipt.v1"
USAGE = {"invalid_request", "unsupported_contract", "invalid_url"}
FAILURES = {"privacy_blocked", "vault_unavailable", "storage_error", "conflict", "internal_error",
            "capture_failed", "timeout", "interrupted"}
HEX_ID = re.compile("[a-f0-9]{32}")
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
MAX_REPLY = 16 * 1024
CLEANUP_SECONDS = 5
EXTRA_SECONDS = 20


def parse_receipt(raw: bytes, exit_code: int, request_id: str, kind: str) -> dict:
    """Fail closed on ambiguous output, including mismatches between exit, receipt and input mode."""
    bad = CaptureError("unconfirmed", 502)
    if (type(exit_code) is not int or kind not in ("url", "markdown")
            or not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id)
            or not isinstance(raw, bytes) or len(raw) > MAX_REPLY
            or not raw.endswith(b"\n") or raw.count(b"\n") != 1):
        raise bad
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise bad from None
    base = {"contract", "request_id", "status"}
    if not isinstance(data, dict) or data.get("contract") != RECEIPT or data.get("request_id") != request_id:
        raise bad
    if data.get("status") == "error":
        code = data.get("code")
        if (set(data) != base | {"code", "error", "retryable"} or not isinstance(code, str)
                or not isinstance(data["error"], str) or not data["error"].strip()
                or type(data["retryable"]) is not bool
                or not ((exit_code == 2 and code in USAGE) or (exit_code == 1 and code in FAILURES))):
            raise bad
        if code == "capture_failed" and (kind != "url" or not data["retryable"]):
            raise bad
        raise CaptureError(code, 409)
    fields = {"id", "version", "duplicate", "fetched", "provider", "images", "missing_images"}
    if exit_code != 0 or data.get("status") != "saved" or set(data) != base | fields | {"path", "sha256"}:
        raise bad
    if any(not isinstance(data[k], str) or not HEX_ID.fullmatch(data[k]) for k in ("id", "version")):
        raise bad
    if (type(data["duplicate"]) is not bool or type(data["fetched"]) is not bool
            or data["path"] != f"Articles/{data['id']}/{data['version']}/source.md"
            or not isinstance(data["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", data["sha256"])
            or type(data["images"]) is not int or not 0 <= data["images"] <= 200
            or (data["missing_images"] is not None
                and (type(data["missing_images"]) is not int or data["missing_images"] < 0))):
        raise bad
    if kind == "markdown":
        if data["provider"] != "markdown" or data["fetched"]:
            raise bad
    elif data["provider"] not in ("web", "pdf", "x") or not (data["fetched"] or data["duplicate"]):
        raise bad
    # Neither the CLI's diagnostic text nor its filesystem paths belong in a browser or log.
    return {key: data[key] for key in fields}


@dataclass(frozen=True)
class ArticleCLI:
    executable: Path
    vault: Path
    state_dir: Path | None = None
    timeout: int = 180
    # v1 cannot distinguish 0.1.1's local faults from a genuine source failure.
    allow_fallback: bool = False

    @classmethod
    def from_environment(cls) -> ArticleCLI:
        def path(name, default):
            raw = os.environ.get(name, default)
            if raw is None:
                return None
            try:
                return Path(raw).expanduser()
            except RuntimeError:
                return Path(".")

        seconds = os.environ.get("NNW_PKM_TIMEOUT", "180")
        opt_in = os.environ.get("NNW_PKM_ALLOW_FALLBACK") == "1"
        return cls(path("NNW_PKM_CLI", "~/.local/bin/pkm"),
                   path("NNW_PKM_VAULT", os.environ.get("PKM_VAULT", "/opt/pkm/vault")),
                   path("NNW_PKM_STATE_DIR", os.environ.get("PKM_STATE_DIR")),
                   int(seconds) if re.fullmatch("[0-9]{1,3}", seconds) else 0,
                   allow_fallback=opt_in and bool(os.environ.get("NNW_PKM_CLI")))

    def problem(self) -> str | None:
        if (not self.executable.is_absolute() or not self.vault.is_absolute()
                or (self.state_dir is not None and not self.state_dir.is_absolute())
                or type(self.timeout) is not int or not 1 <= self.timeout <= 240):
            return "cli_config"
        try:
            if not self.executable.is_file() or not os.access(self.executable, os.X_OK):
                return "cli_unavailable"
        except OSError:
            return "cli_unavailable"
        return None

    def fetch(self, url: str) -> dict:
        return self._invoke({"type": "url", "url": url})

    def archive(self, title: str, markdown: str, url: str | None) -> dict:
        if (not isinstance(title, str) or not title.strip() or re.search(r"[\r\n\x00]", title)
                or not isinstance(markdown, str) or not markdown.strip() or "\0" in markdown):
            raise CaptureError("invalid_request", 400)
        if len(markdown.encode()) > MAX_MARKDOWN:
            raise CaptureError("too_large", 413)
        body = {"type": "markdown", "title": title, "markdown": markdown}
        if url:
            body["url"] = url
        return self._invoke(body)

    def _invoke(self, body: dict) -> dict:
        if problem := self.problem():
            raise CaptureError(problem, 503)
        request_id = uuid4().hex
        raw = json.dumps({"contract": REQUEST, "request_id": request_id, **body}, ensure_ascii=False).encode()
        args = [str(self.executable), "articles", "add", "--stdin", "--vault", str(self.vault),
                "--timeout", str(self.timeout)]
        if self.state_dir:
            args.extend(["--state-dir", str(self.state_dir)])
        # Do not pass the reader's Python path, gateway credentials or model settings.
        env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "TZ") if k in os.environ}
        env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
        try:
            child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env)
        except OSError:
            raise CaptureError("cli_unavailable", 503) from None
        with child:
            try:
                out, _ = child.communicate(raw, timeout=self.timeout + EXTRA_SECONDS)
            except (subprocess.TimeoutExpired, OSError) as exc:
                # PKM handles SIGTERM and cleans up its converter. A late reply cannot authorize a retry.
                child.terminate()
                try:
                    child.wait(timeout=CLEANUP_SECONDS)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                code = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "unconfirmed"
                raise CaptureError(code, 502) from None
        return parse_receipt(out, child.returncode, request_id, body["type"])
