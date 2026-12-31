"""One short-lived worker per reader. No persistent queue, sidecar database or restart replay."""

from __future__ import annotations

import sqlite3
import threading
from collections import deque
from pathlib import Path
from uuid import uuid4

from . import core
from .pkm_cli import ArticleCLI
from .pkm_contract import (
    MAX_MARKDOWN,
    CaptureError,
    article_content,
    original_url,
    revision,
    single_line,
)
from .pkm_quality import quality

MAX_ACTIVE = 8
HISTORY = 32
ACTIVE = {"queued", "fetching", "archiving"}
UNCERTAIN = {"unconfirmed", "timeout", "interrupted"}


def checked_row(database: Path, article_id: str, expected: str) -> dict:
    try:
        row = core.get_article(database, article_id)
    except (OSError, sqlite3.Error):
        raise CaptureError("archive_unavailable", 503) from None
    if not row:
        raise CaptureError("not_found", 404)
    if revision(row) != expected:
        raise CaptureError("article_changed", 409)
    return row


class CaptureJobs:
    def __init__(self, database: Path, cli: ArticleCLI):
        self.database = database
        self.cli = cli
        self._lock = threading.Lock()
        self._recent = {}
        self._queue = deque()
        self._running = False

    def recent(self) -> list[dict]:
        with self._lock:
            return [job.copy() for job in reversed(self._recent.values())]

    def start(self, row: dict, expected: str, *, manual: bool) -> dict:
        with self._lock:
            previous = self._recent.get(expected)
            if previous and previous["status"] in ACTIVE:
                return previous.copy()
            # A separate user click is valid only for this exact inconclusive attempt.
            if manual and (not previous or previous["status"] != "review" or previous.get("quality") != "uncertain"):
                raise CaptureError("review_required", 409)
            if problem := self.cli.problem():
                raise CaptureError(problem, 503)
            if sum(j["status"] in ACTIVE for j in self._recent.values()) >= MAX_ACTIVE:
                raise CaptureError("busy", 409)
            job = {"job_id": uuid4().hex, "article_id": row["articleID"], "revision": expected,
                   "title": (single_line(row.get("title")) or "无标题文章")[:120], "status": "queued",
                   "mode": "manual" if manual else "url" if original_url(row) else "archive"}
            self._recent.pop(expected, None)
            self._recent[expected] = job
            if len(self._recent) > HISTORY:
                oldest = next(key for key, task in self._recent.items() if task["status"] not in ACTIVE)
                del self._recent[oldest]
            self._queue.append(job)
            if not self._running:
                worker = threading.Thread(target=self._work, name="nnw-pkm", daemon=True)
                try:
                    worker.start()
                except RuntimeError:
                    # Never leave a rejected job queued to be run by a later click.
                    self._queue.pop()
                    del self._recent[expected]
                    if previous:
                        self._recent[expected] = previous
                    raise CaptureError("busy", 409) from None
                self._running = True
            return job.copy()

    def _update(self, job, **fields):
        with self._lock:
            job.update(fields)

    def _work(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._running = False
                    return
                job = self._queue.popleft()
            try:
                self._collect(job)
            except CaptureError as exc:
                status = "unconfirmed" if exc.code in UNCERTAIN else "failed"
                self._update(job, status=status, error=exc.code)
            except Exception:  # noqa: BLE001 - isolate one failed job without revealing private diagnostics.
                # Do not log arbitrary CLI diagnostics, article text or paths. Keep draining the queue.
                core.logger.warning("PKM capture could not be verified (job %s)", job["job_id"])
                self._update(job, status="unconfirmed", error="unconfirmed")

    def _collect(self, job: dict):
        def reread():
            return checked_row(self.database, job["article_id"], job["revision"])

        row = reread()
        url = original_url(row)
        manual = job["mode"] == "manual"
        if url and not manual:
            self._update(job, status="fetching")
            try:
                receipt = self.cli.fetch(url)
            except CaptureError as exc:
                if exc.code != "capture_failed":
                    raise
                if self.cli.allow_fallback is not True:
                    # The same v1 receipt can represent a local failure on an older CLI.
                    raise CaptureError("fallback_disabled", 409) from None
            else:
                self._update(job, status="saved", **receipt)
                return
            # A sync can change the RSS item during a slow fetch. Never write a stale fallback.
            row = reread()
        elif not url and any(row.get(k) not in (None, "") for k in ("url", "externalURL")):
            # Rejected URLs are not an invitation to silently change the requested operation.
            raise CaptureError("invalid_url", 400)

        mode = "manual" if manual else "fallback" if url else "archive"
        content = article_content(row, url)
        if len(content["markdown"].encode()) > MAX_MARKDOWN and content["source"] != "summary":
            raise CaptureError("too_large", 413)
        assessment = quality(content, row.get("summary"), row.get("contentHTML"))
        if assessment != ("uncertain" if manual else "full"):
            status = "review" if assessment == "uncertain" and not manual else "failed"
            self._update(job, status=status, mode=mode, quality=assessment,
                         error="capture_failed" if url else "no_url")
            return
        # HTML conversion and classification may overlap a feed sync.
        reread()
        self._update(job, status="archiving", mode=mode, quality=assessment)
        title = single_line(row.get("title")) or "无标题文章"
        if manual:
            title += "（归档内容，完整性未确认）"
        receipt = self.cli.archive(title, content["markdown"], url)
        self._update(job, status="saved", **receipt)
