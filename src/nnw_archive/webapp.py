"""Flask web UI for the NetNewsWire archive."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Lock

from flask import Flask, jsonify, make_response, render_template, request
from werkzeug.exceptions import HTTPException

from . import core
from .pkm_api import api as pkm_api
from .pkm_cli import ArticleCLI
from .pkm_contract import revision
from .pkm_jobs import CaptureJobs
from .pkm_receiver import LocalReceiver


def int_arg(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(request.args.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def bool_arg(name: str) -> bool | None:
    value = request.args.get(name)
    return core.bool_from_param(value)


def create_app(archive_db: Path, *, pkm_transport: str | None = None, pkm_cli: ArticleCLI | None = None) -> Flask:
    app = Flask(__name__)
    app.config["ARCHIVE_DB"] = archive_db
    transport = os.environ.get("NNW_PKM_TRANSPORT", "cli") if pkm_transport is None else pkm_transport
    if transport == "socket":
        app.extensions["pkm_receiver"] = LocalReceiver(archive_db.parent)
        app.extensions["pkm_capture_lock"] = Lock()
    elif transport == "cli":
        app.extensions["pkm_jobs"] = CaptureJobs(archive_db, pkm_cli or ArticleCLI.from_environment())
    app.register_blueprint(pkm_api)

    @app.errorhandler(Exception)
    def handle_error(exc: Exception):
        if isinstance(exc, HTTPException):
            return jsonify({"error": exc.description}), exc.code
        if isinstance(exc, ValueError):
            return jsonify({"error": str(exc)}), 400
        core.logger.exception("Web request failed")
        return jsonify({"error": str(exc)}), 500

    @app.route("/")
    def index():
        response = make_response(render_template("index.html", pkm_cli=transport != "socket"))
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.route("/api/stats")
    def api_stats():
        return jsonify(core.get_stats(app.config["ARCHIVE_DB"]))

    @app.route("/api/feeds")
    def api_feeds():
        return jsonify(core.list_feeds(app.config["ARCHIVE_DB"]))

    @app.route("/api/search")
    def api_search():
        result = core.search_articles_page(
            app.config["ARCHIVE_DB"],
            q=request.args.get("q", ""),
            feed_id=request.args.get("feed_id") or None,
            folder=request.args.get("folder") or None,
            starred=bool_arg("starred"),
            unread=bool_arg("unread"),
            retained=bool_arg("retained"),
            title_only=bool_arg("title_only") is True,
            order=request.args.get("order", "newest"),
            locate=request.args.get("locate") or None,
            date_from=request.args.get("from") or None,
            date_to=request.args.get("to") or None,
            page=int_arg("page", 1, minimum=1, maximum=100000),
            page_size=int_arg("page_size", 50, minimum=10, maximum=200),
        )
        return jsonify(result)

    @app.route("/api/articles/<path:article_id>")
    def api_article(article_id: str):
        article = core.get_article(app.config["ARCHIVE_DB"], article_id)
        if article is None:
            return jsonify({"error": "article not found"}), 404
        article["pkm_revision"] = revision(article)
        return jsonify(article)

    return app


def run_server(archive_db: Path, *, host: str = "127.0.0.1", port: int = 8765, debug: bool = False) -> None:
    if not archive_db.is_file():
        raise FileNotFoundError("Archive database not found. Run nnw_archive sync first.")
    app = create_app(archive_db)
    app.run(host=host, port=port, debug=debug)
