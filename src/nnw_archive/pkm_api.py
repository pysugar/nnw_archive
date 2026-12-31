"""Local article export and explicit one-click handoff. No archive or Vault writes."""

from __future__ import annotations

import json
import re
import threading

from flask import Blueprint, current_app, jsonify, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from . import core
from .pkm_cli import REQUEST
from .pkm_contract import (
    ARTICLE,
    CAPTURE,
    MAX_ID,
    MAX_MARKDOWN,
    CaptureError,
    project,
    unique_object,
)
from .pkm_jobs import checked_row
from .pkm_receiver import MAX_REQUEST

api = Blueprint("pkm", __name__, url_prefix="/api/integrations/pkm/v1")
LOCAL_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?")


def _error(code: str, status: int):
    return jsonify({"error": code}), status


@api.before_request
def local_only():
    # No CORS or forwarded origin. Restrict registration and transfer to this local UI.
    host = LOCAL_HOST.fullmatch(request.host)
    if (request.remote_addr not in {"127.0.0.1", "::1"} or not host
            or request.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin")):
        return _error("forbidden", 403)
    port = host[1] or ("443" if request.is_secure else "80")
    if not 0 < int(port) <= 65535 or port != request.environ.get("SERVER_PORT"):
        return _error("forbidden", 403)
    origin = request.headers.get("Origin")
    if origin is not None and origin != request.host_url.rstrip("/"):
        return _error("forbidden", 403)
    if request.method == "POST" and (not origin or request.headers.get("X-NNW-Capture") != "1"):
        return _error("forbidden", 403)
    return None


@api.after_request
def response_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _valid_id(value) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= MAX_ID and bool(value.strip())
            and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value))


def _article(article_id: str):
    return core.get_article(current_app.config["ARCHIVE_DB"], article_id)


@api.get("")
def capabilities():
    info = {"article": ARTICLE}
    if receiver := current_app.extensions.get("pkm_receiver"):
        return jsonify(**info, transport="socket", capture=CAPTURE, max_capture_bytes=MAX_REQUEST,
                       connected=receiver.available())
    jobs = current_app.extensions.get("pkm_jobs")
    error = jobs.cli.problem() if jobs else "cli_config"
    return jsonify(**info, transport="cli", capture=REQUEST, max_capture_bytes=MAX_MARKDOWN,
                   connected=error is None, error=error,
                   allow_fallback=error is None and jobs.cli.allow_fallback is True)


@api.get("/captures")
def captures():
    jobs = current_app.extensions.get("pkm_jobs")
    if jobs is None:
        return _error("cli_config", 503)
    return jsonify(jobs=jobs.recent())


@api.get("/article")
def export_article():
    values = request.args.getlist("article_id")
    if set(request.args) != {"article_id"} or len(values) != 1 or not _valid_id(values[0]):
        return _error("invalid_request", 400)
    row = _article(values[0])
    if row is None:
        return _error("not_found", 404)
    return jsonify(project(row, request.host_url.rstrip("/")))


@api.post("/capture", defaults={"manual": False})
@api.post("/capture/archive", defaults={"manual": True})
def capture(manual: bool):
    if request.mimetype != "application/json":
        return _error("expected_json", 415)
    request.max_content_length = 32 * 1024
    try:
        body = json.loads(request.get_data().decode("utf-8"), object_pairs_hook=unique_object)
    except RequestEntityTooLarge:
        return _error("too_large", 413)
    except (BadRequest, ValueError, RecursionError):
        return _error("invalid_request", 400)
    if (request.args or not isinstance(body, dict) or set(body) != {"article_id", "revision"}
            or not _valid_id(body["article_id"]) or not isinstance(body["revision"], str)
            or not re.fullmatch("[a-f0-9]{64}", body["revision"])):
        return _error("invalid_request", 400)

    try:
        row = checked_row(current_app.config["ARCHIVE_DB"], body["article_id"], body["revision"])
        if jobs := current_app.extensions.get("pkm_jobs"):
            return jsonify(jobs.start(row, body["revision"], manual=manual)), 202
        receiver = current_app.extensions.get("pkm_receiver")
        if manual or receiver is None:
            return _error("cli_config", 503)
        if not receiver.available():
            return _error("not_connected", 503)
        lock: threading.Lock = current_app.extensions["pkm_capture_lock"]
        if not lock.acquire(blocking=False):
            return _error("busy", 409)
        try:
            return jsonify(receiver.submit(project(row, request.host_url.rstrip("/"))))
        finally:
            lock.release()
    except CaptureError as exc:
        return _error(exc.code, exc.status)
