#!/usr/bin/env python3
"""Core data layer for the NetNewsWire archive tool.

This tool reads NetNewsWire's SQLite database through the SQLite backup API and
merges articles into a separate append-friendly archive database. It never
writes to the NetNewsWire source database.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import html
import html.parser
import json
import logging
import math
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
TOOL_NAME = "nnw_archive"
NATIVE_SOURCE_DB = Path(
    "~/Library/Containers/com.ranchero.NetNewsWire-Evergreen/Data/Library/"
    "Application Support/NetNewsWire/Accounts/OnMyMac/DB.sqlite3"
).expanduser()
FALLBACK_SOURCE_DB_NAME = "netnewswire.sqlite3"
DEFAULT_SOURCE_DB = NATIVE_SOURCE_DB
DEFAULT_LABEL = "local.netnewswire-archive.sync"
ARCHIVE_SCHEMA_VERSION = "3"
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"

logger = logging.getLogger(TOOL_NAME)
logger.addHandler(logging.NullHandler())

ARTICLE_COLUMNS = [
    "articleID",
    "feedID",
    "uniqueID",
    "title",
    "contentHTML",
    "contentText",
    "markdown",
    "url",
    "externalURL",
    "summary",
    "imageURL",
    "bannerImageURL",
    "datePublished",
    "dateModified",
    "searchRowID",
]
OPTIONAL_ARTICLE_COLUMNS = ["attachments", "thumbnailURL"]
ARTICLE_HASH_COLUMNS = [column for column in ARTICLE_COLUMNS if column != "searchRowID"]
STATUS_COLUMNS = ["articleID", "read", "starred", "dateArrived"]
AUTHOR_COLUMNS = ["authorID", "name", "url", "avatarURL", "emailAddress"]
AUTHOR_LOOKUP_COLUMNS = ["authorID", "articleID"]

REQUIRED_SOURCE_COLUMNS = {
    "articles": set(ARTICLE_COLUMNS),
    "statuses": set(STATUS_COLUMNS),
}
OPTIONAL_SOURCE_COLUMNS = {
    "authors": set(AUTHOR_COLUMNS),
    "authorsLookup": set(AUTHOR_LOOKUP_COLUMNS),
}
SOURCE_SCHEMA_TABLES = tuple(REQUIRED_SOURCE_COLUMNS | OPTIONAL_SOURCE_COLUMNS)


@dataclass
class SyncResult:
    archive_db: str
    source_db: str
    run_id: int
    source_schema_hash: str
    articles_seen: int = 0
    articles_inserted: int = 0
    articles_updated: int = 0
    statuses_seen: int = 0
    statuses_updated: int = 0
    authors_seen: int = 0
    authors_upserted: int = 0
    author_links_seen: int = 0
    author_links_upserted: int = 0
    feeds_seen: int = 0
    feeds_updated: int = 0
    source_deleted_marked: int = 0


def utc_now_iso() -> str:
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    return now.isoformat().replace("+00:00", "Z")


def default_state_dir() -> Path:
    xdg_state = os.environ.get("XDG_STATE_HOME")
    if xdg_state:
        return Path(xdg_state) / "netnewswire-archive"
    return Path.home() / ".local" / "state" / "netnewswire-archive"


def default_log_path(data_dir: Path | None = None) -> Path:
    return (data_dir or default_state_dir()).expanduser() / "nnw_archive.log"


def setup_logging(
    *,
    data_dir: Path | None = None,
    verbose: bool = False,
    level: int = logging.INFO,
) -> Path:
    log_path = default_log_path(data_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger(TOOL_NAME)
    root.setLevel(logging.DEBUG if verbose else level)
    root.handlers.clear()

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    file_handler.setLevel(logging.DEBUG)
    root.addHandler(file_handler)

    if verbose:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(logging.Formatter(LOG_FORMAT))
        stream_handler.setLevel(logging.DEBUG)
        root.addHandler(stream_handler)

    return log_path


def resolve_source_db(
    source_db: Path | None = None,
    *,
    cwd: Path | None = None,
    preferred_source: Path | None = None,
) -> Path:
    if source_db is not None:
        path = source_db.expanduser()
        if not path.exists():
            raise FileNotFoundError(f"NetNewsWire source database not found: {path}")
        return path.resolve()

    preferred = (preferred_source or NATIVE_SOURCE_DB).expanduser()
    if preferred.exists():
        return preferred.resolve()

    fallback = (cwd or Path.cwd()) / FALLBACK_SOURCE_DB_NAME
    fallback = fallback.expanduser()
    if fallback.exists():
        return fallback.resolve()

    raise FileNotFoundError(
        "NetNewsWire source database not found. Tried native path "
        f"{preferred} and fallback {fallback}. Pass --source to override."
    )


def resolve_archive_db(data_dir: Path | None = None, archive_db: Path | None = None) -> Path:
    if archive_db is not None:
        return archive_db.expanduser()
    return (data_dir or default_state_dir()).expanduser() / "archive.sqlite3"


def sqlite_file_uri(path: Path, *, mode: str | None = None, immutable: bool = False) -> str:
    uri = path.expanduser().resolve().as_uri()
    params: dict[str, str] = {}
    if mode:
        params["mode"] = mode
    if immutable:
        params["immutable"] = "1"
    if params:
        uri = f"{uri}?{urllib.parse.urlencode(params)}"
    return uri


def connect_readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(sqlite_file_uri(path, mode="ro"), uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def connect_archive(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def sqlite_snapshot(source_path: Path, *, label: str = "source"):
    with tempfile.TemporaryDirectory(prefix=f"nnw-archive-{label}-") as tmpdir:
        snapshot_path = Path(tmpdir) / "snapshot.sqlite3"
        source = connect_readonly(source_path)
        try:
            target = sqlite3.connect(snapshot_path)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()

        conn = sqlite3.connect(snapshot_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def ensure_archive_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS articles (
            articleID TEXT NOT NULL PRIMARY KEY,
            feedID TEXT NOT NULL,
            uniqueID TEXT NOT NULL,
            title TEXT,
            contentHTML TEXT,
            contentText TEXT,
            markdown TEXT,
            url TEXT,
            externalURL TEXT,
            summary TEXT,
            imageURL TEXT,
            bannerImageURL TEXT,
            datePublished DATE,
            dateModified DATE,
            searchRowID INTEGER,
            attachments TEXT,
            thumbnailURL TEXT
        );

        CREATE TABLE IF NOT EXISTS statuses (
            articleID TEXT NOT NULL PRIMARY KEY,
            read BOOL NOT NULL DEFAULT 0,
            starred BOOL NOT NULL DEFAULT 0,
            dateArrived DATE NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS authors (
            authorID TEXT NOT NULL PRIMARY KEY,
            name TEXT,
            url TEXT,
            avatarURL TEXT,
            emailAddress TEXT
        );

        CREATE TABLE IF NOT EXISTS authorsLookup (
            authorID TEXT NOT NULL,
            articleID TEXT NOT NULL,
            PRIMARY KEY(authorID, articleID)
        );

        CREATE INDEX IF NOT EXISTS articles_feedID_datePublished_articleID
            ON articles(feedID, datePublished, articleID);
        CREATE INDEX IF NOT EXISTS statuses_starred_index
            ON statuses(starred);

        CREATE TABLE IF NOT EXISTS archive_metadata (
            key TEXT NOT NULL PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS archive_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            source_db TEXT NOT NULL,
            source_account_dir TEXT,
            source_schema_hash TEXT NOT NULL,
            articles_seen INTEGER NOT NULL DEFAULT 0,
            articles_inserted INTEGER NOT NULL DEFAULT 0,
            articles_updated INTEGER NOT NULL DEFAULT 0,
            statuses_seen INTEGER NOT NULL DEFAULT 0,
            statuses_updated INTEGER NOT NULL DEFAULT 0,
            authors_seen INTEGER NOT NULL DEFAULT 0,
            authors_upserted INTEGER NOT NULL DEFAULT 0,
            author_links_seen INTEGER NOT NULL DEFAULT 0,
            author_links_upserted INTEGER NOT NULL DEFAULT 0,
            feeds_seen INTEGER NOT NULL DEFAULT 0,
            feeds_updated INTEGER NOT NULL DEFAULT 0,
            source_deleted_marked INTEGER NOT NULL DEFAULT 0,
            error TEXT
        );

        CREATE TABLE IF NOT EXISTS archive_source_schemas (
            schema_hash TEXT NOT NULL PRIMARY KEY,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            payload TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS archive_article_meta (
            articleID TEXT NOT NULL PRIMARY KEY,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            source_deleted_at TEXT,
            article_hash TEXT NOT NULL,
            status_hash TEXT NOT NULL DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS archive_article_meta_source_deleted_at
            ON archive_article_meta(source_deleted_at);

        CREATE TABLE IF NOT EXISTS archive_feeds (
            feedID TEXT NOT NULL PRIMARY KEY,
            feedURL TEXT,
            title TEXT,
            display_name TEXT,
            folder_path TEXT,
            homePageURL TEXT,
            iconURL TEXT,
            faviconURL TEXT,
            editedName TEXT,
            externalID TEXT,
            lastCheckDate REAL,
            source_hash TEXT NOT NULL,
            source_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS archive_feeds_folder_path
            ON archive_feeds(folder_path);

        CREATE TABLE IF NOT EXISTS archive_feed_snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            snapshot_at TEXT NOT NULL,
            feedID TEXT NOT NULL,
            feedURL TEXT,
            title TEXT,
            display_name TEXT,
            folder_path TEXT,
            homePageURL TEXT,
            iconURL TEXT,
            faviconURL TEXT,
            editedName TEXT,
            externalID TEXT,
            lastCheckDate REAL,
            source_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS archive_search_docs (
            docid INTEGER PRIMARY KEY AUTOINCREMENT,
            articleID TEXT NOT NULL UNIQUE
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS archive_search USING fts5(
            articleID UNINDEXED,
            feedID UNINDEXED,
            title,
            body,
            summary,
            url UNINDEXED
        );
        """
    )
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        existing_columns = table_column_names(conn, "articles")
        for column in OPTIONAL_ARTICLE_COLUMNS:
            if column not in existing_columns:
                conn.execute(f"ALTER TABLE articles ADD COLUMN {column} TEXT")
        set_metadata(conn, "archive_schema_version", ARCHIVE_SCHEMA_VERSION)


def validate_source_schema(conn: sqlite3.Connection) -> None:
    for table, required_columns in REQUIRED_SOURCE_COLUMNS.items():
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not rows:
            raise RuntimeError(f"Source database is missing required table: {table}")
        present_columns = {row["name"] for row in rows}
        missing = sorted(required_columns - present_columns)
        if missing:
            joined = ", ".join(missing)
            raise RuntimeError(f"Source table {table} is missing columns: {joined}")

    for table, required_columns in OPTIONAL_SOURCE_COLUMNS.items():
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not rows:
            continue
        present_columns = {row["name"] for row in rows}
        missing = sorted(required_columns - present_columns)
        if missing:
            joined = ", ".join(missing)
            raise RuntimeError(f"Source table {table} is missing columns: {joined}")


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def table_column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def source_schema_table_names(conn: sqlite3.Connection) -> tuple[str, ...]:
    table_names = list(REQUIRED_SOURCE_COLUMNS)
    table_names.extend(table for table in OPTIONAL_SOURCE_COLUMNS if table_exists(conn, table))
    return tuple(table_names)


def source_schema_payload(conn: sqlite3.Connection) -> str:
    table_names = source_schema_table_names(conn)
    placeholders = ",".join("?" for _ in table_names)
    rows = conn.execute(
        f"""
        SELECT type, name, tbl_name, COALESCE(sql, '') AS sql
        FROM sqlite_master
        WHERE (name IN ({placeholders}) OR tbl_name IN ({placeholders}))
          AND type IN ('table', 'index', 'trigger', 'view')
        ORDER BY type, name
        """,
        (*table_names, *table_names),
    ).fetchall()
    payload = "\n".join(
        f"{row['type']}|{row['name']}|{row['tbl_name']}|{row['sql']}" for row in rows
    )
    return payload


def schema_payload_hash(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def source_schema_hash(conn: sqlite3.Connection) -> str:
    return schema_payload_hash(source_schema_payload(conn))


def get_metadata(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM archive_metadata WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    return str(row["value"])


def set_metadata(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO archive_metadata(key, value)
        VALUES(?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def get_source_schema_payload(conn: sqlite3.Connection, schema_hash: str) -> str | None:
    row = conn.execute(
        "SELECT payload FROM archive_source_schemas WHERE schema_hash = ?",
        (schema_hash,),
    ).fetchone()
    if row is not None:
        return str(row["payload"])
    if get_metadata(conn, "source_schema_hash") == schema_hash:
        return get_metadata(conn, "source_schema_payload")
    return None


def record_source_schema(
    conn: sqlite3.Connection, *, schema_hash: str, payload: str, now: str
) -> None:
    conn.execute(
        """
        INSERT INTO archive_source_schemas(schema_hash, first_seen_at, last_seen_at, payload)
        VALUES(?, ?, ?, ?)
        ON CONFLICT(schema_hash) DO UPDATE SET
            last_seen_at = excluded.last_seen_at,
            payload = excluded.payload
        """,
        (schema_hash, now, now, payload),
    )
    set_metadata(conn, "source_schema_hash", schema_hash)
    set_metadata(conn, "source_schema_payload", payload)


def schema_payload_entries(payload: str) -> list[str]:
    entries: list[str] = []
    current: list[str] = []
    entry_prefixes = ("table|", "index|", "trigger|", "view|")

    for line in payload.splitlines():
        if line.startswith(entry_prefixes) and line.count("|") >= 3:
            if current:
                entries.append("\n".join(current))
            current = [line]
            continue
        if current:
            current.append(line)
        elif line:
            current = [line]

    if current:
        entries.append("\n".join(current))
    return entries


def classify_schema_change(previous_payload: str | None, current_payload: str) -> str:
    if previous_payload is None:
        return "previous schema payload unavailable"

    changed_entries = set(schema_payload_entries(previous_payload)) ^ set(
        schema_payload_entries(current_payload)
    )
    for table in SOURCE_SCHEMA_TABLES:
        prefix = f"table|{table}|{table}|"
        if any(entry.startswith(prefix) for entry in changed_entries):
            return "core table definitions changed"

    if changed_entries:
        return "auxiliary schema objects changed"
    return "schema payload ordering or formatting changed"


def schema_payload_diff(
    previous_payload: str, current_payload: str, *, max_lines: int = 80
) -> str:
    diff_lines = list(
        difflib.unified_diff(
            previous_payload.splitlines(),
            current_payload.splitlines(),
            fromfile="previous-source-schema",
            tofile="current-source-schema",
            lineterm="",
        )
    )
    if len(diff_lines) > max_lines:
        omitted = len(diff_lines) - max_lines
        diff_lines = diff_lines[:max_lines] + [
            f"... diff truncated, {omitted} more lines"
        ]
    return "\n".join(diff_lines)


def source_schema_change_message(
    *,
    previous_hash: str,
    current_hash: str,
    previous_payload: str | None,
    current_payload: str,
) -> str:
    category = classify_schema_change(previous_payload, current_payload)
    lines = [
        "Source schema hash changed.",
        f"Previous schema hash: {previous_hash}",
        f"Current schema hash:  {current_hash}",
        f"Schema change category: {category}",
        "Re-run with --allow-schema-change after reviewing the NetNewsWire schema.",
    ]
    if previous_payload is None:
        lines.append(
            "Previous schema payload is unavailable, so no schema diff can be shown."
        )
        return "\n".join(lines)

    diff = schema_payload_diff(previous_payload, current_payload)
    if diff:
        lines.extend(["Schema diff:", diff])
    return "\n".join(lines)


def normalize_value(value: Any) -> Any:
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    return value


def stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=normalize_value)


def stable_hash(value: Any) -> str:
    return hashlib.sha256(stable_json(value).encode("utf-8")).hexdigest()


def datetime_to_timestamp(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        return value.timestamp()
    if isinstance(value, dt.date):
        combined = dt.datetime.combine(value, dt.time(), tzinfo=dt.timezone.utc)
        return combined.timestamp()
    return value


def row_to_dict(row: sqlite3.Row, columns: list[str]) -> dict[str, Any]:
    return {column: row[column] for column in columns}


def generated_author_id(author: dict[str, Any], article_id: str, index: int) -> str:
    basis = {
        "name": author.get("name"),
        "url": author.get("url"),
        "avatarURL": author.get("avatarURL"),
        "emailAddress": author.get("emailAddress"),
    }
    if not any(basis.values()):
        basis = {"articleID": article_id, "index": index}
    return f"generated:{stable_hash(basis)[:32]}"


def normalize_author(author: Any, article_id: str, index: int) -> dict[str, Any] | None:
    if isinstance(author, str):
        author = {"name": author}
    if not isinstance(author, dict):
        return None

    row = {column: author.get(column) for column in AUTHOR_COLUMNS}
    if not row["authorID"]:
        row["authorID"] = generated_author_id(row, article_id, index)
    return row


def authors_from_article_json(
    article_id: str, raw_authors: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if raw_authors is None or raw_authors == "":
        return [], []
    try:
        payload = json.loads(str(raw_authors))
    except json.JSONDecodeError:
        logger.warning("Skipping invalid authors JSON for article %s", article_id)
        return [], []
    if not isinstance(payload, list):
        logger.warning("Skipping non-list authors JSON for article %s", article_id)
        return [], []

    authors: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    seen_author_ids: set[str] = set()
    for index, raw_author in enumerate(payload):
        author = normalize_author(raw_author, article_id, index)
        if author is None:
            logger.warning("Skipping invalid author entry for article %s", article_id)
            continue
        author_id = str(author["authorID"])
        if author_id in seen_author_ids:
            continue
        seen_author_ids.add(author_id)
        authors.append(author)
        links.append({"authorID": author_id, "articleID": article_id})
    return authors, links


def read_source_authors(
    source: sqlite3.Connection,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if table_exists(source, "authors") and table_exists(source, "authorsLookup"):
        authors = [
            row_to_dict(row, AUTHOR_COLUMNS)
            for row in source.execute(f"SELECT {', '.join(AUTHOR_COLUMNS)} FROM authors")
        ]
        author_links = [
            row_to_dict(row, AUTHOR_LOOKUP_COLUMNS)
            for row in source.execute(
                f"SELECT {', '.join(AUTHOR_LOOKUP_COLUMNS)} FROM authorsLookup"
            )
        ]
        return authors, author_links

    if "authors" not in table_column_names(source, "articles"):
        return [], []

    authors_by_id: dict[str, dict[str, Any]] = {}
    author_links: list[dict[str, Any]] = []
    for row in source.execute("SELECT articleID, authors FROM articles"):
        article_id = str(row["articleID"])
        article_authors, article_links = authors_from_article_json(article_id, row["authors"])
        for author in article_authors:
            authors_by_id.setdefault(str(author["authorID"]), author)
        author_links.extend(article_links)
    return list(authors_by_id.values()), author_links


def authoritative_author_article_ids(source: sqlite3.Connection) -> set[str]:
    """Return articles whose current author links can safely replace old links."""
    if table_exists(source, "authors") and table_exists(source, "authorsLookup"):
        return {str(row[0]) for row in source.execute("SELECT articleID FROM articles")}
    if "authors" not in table_column_names(source, "articles"):
        return set()
    article_ids: set[str] = set()
    for row in source.execute("SELECT articleID, authors FROM articles"):
        if row["authors"] in (None, ""):
            article_ids.add(str(row["articleID"]))
            continue
        try:
            payload = json.loads(row["authors"])
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(payload, list) and all(isinstance(author, (str, dict)) for author in payload):
            article_ids.add(str(row["articleID"]))
    return article_ids


def hash_row(row: dict[str, Any], columns: list[str]) -> str:
    return stable_hash({column: row.get(column) for column in columns})


def select_row(
    conn: sqlite3.Connection, table: str, pk_column: str, pk_value: Any, columns: list[str]
) -> dict[str, Any] | None:
    column_sql = ", ".join(columns)
    row = conn.execute(
        f"SELECT {column_sql} FROM {table} WHERE {pk_column} = ?", (pk_value,)
    ).fetchone()
    if row is None:
        return None
    return row_to_dict(row, columns)


def upsert_if_changed(
    conn: sqlite3.Connection,
    table: str,
    pk_column: str,
    columns: list[str],
    row: dict[str, Any],
) -> str:
    existing = select_row(conn, table, pk_column, row[pk_column], columns)
    if existing is None:
        placeholders = ", ".join("?" for _ in columns)
        column_sql = ", ".join(columns)
        conn.execute(
            f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders})",
            tuple(row.get(column) for column in columns),
        )
        return "inserted"

    incoming = {column: row.get(column) for column in columns}
    if existing == incoming:
        return "same"

    update_columns = [column for column in columns if column != pk_column]
    set_sql = ", ".join(f"{column} = ?" for column in update_columns)
    conn.execute(
        f"UPDATE {table} SET {set_sql} WHERE {pk_column} = ?",
        tuple(row.get(column) for column in update_columns) + (row[pk_column],),
    )
    return "updated"


class HTMLTextExtractor(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self.skip += 1

    def handle_endtag(self, tag: str) -> None:
        if self.skip and tag in {"script", "style", "noscript"}:
            self.skip -= 1

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        text = data.strip()
        if text:
            self.parts.append(text)

    def get_text(self) -> str:
        return " ".join(self.parts)


def html_to_text(content_html: str | None) -> str:
    if not content_html:
        return ""
    parser = HTMLTextExtractor()
    try:
        # Previews may end before the closing CDATA marker.
        markup = content_html.strip()
        if markup.startswith("<![CDATA["):
            markup = markup[9:].removesuffix("]]>")
        parser.feed(markup)
        parser.close()
    except Exception:
        return ""
    return parser.get_text()


def article_search_body(article: dict[str, Any]) -> str:
    parts = [
        article.get("contentText"),
        article.get("markdown"),
        article.get("summary"),
        html_to_text(article.get("contentHTML")),
    ]
    return "\n".join(str(part) for part in parts if part)


def update_search_doc(conn: sqlite3.Connection, article: dict[str, Any]) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO archive_search_docs(articleID) VALUES(?)",
        (article["articleID"],),
    )
    docid = conn.execute(
        "SELECT docid FROM archive_search_docs WHERE articleID = ?",
        (article["articleID"],),
    ).fetchone()["docid"]
    conn.execute("DELETE FROM archive_search WHERE rowid = ?", (docid,))
    conn.execute(
        """
        INSERT INTO archive_search(rowid, articleID, feedID, title, body, summary, url)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (
            docid,
            article.get("articleID"),
            article.get("feedID"),
            article.get("title"),
            article_search_body(article),
            article.get("summary"),
            article.get("url") or article.get("externalURL"),
        ),
    )


def read_feed_settings(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None or not path.exists():
        return {}

    feeds: dict[str, dict[str, Any]] = {}
    try:
        with sqlite_snapshot(path, label="feedsettings") as conn:
            rows = conn.execute("SELECT * FROM feedSettings").fetchall()
            for row in rows:
                record = dict(row)
                feed_url = record.get("feedURL")
                feed_id = record.get("feedID") or feed_url
                if feed_id:
                    feeds[str(feed_id)] = record
    except Exception:
        logger.warning("Failed to read FeedSettings metadata from %s", path, exc_info=True)
    return feeds


def read_opml(path: Path | None, url_to_feed_id: dict[str, str]) -> dict[str, dict[str, Any]]:
    if path is None or not path.exists():
        return {}

    try:
        tree = ET.parse(path)
        root = tree.getroot()
        body = root.find("body")
        if body is None:
            raise ValueError("OPML is missing its body element")
    except Exception:
        logger.warning("Failed to read OPML metadata from %s", path, exc_info=True)
        return {}

    feeds: dict[str, dict[str, Any]] = {}

    def outline_label(element: ET.Element) -> str:
        return element.attrib.get("title") or element.attrib.get("text") or ""

    def walk(element: ET.Element, folders: list[str]) -> None:
        xml_url = element.attrib.get("xmlUrl")
        if xml_url:
            feed_id = url_to_feed_id.get(xml_url, xml_url)
            feeds[feed_id] = {
                "feedID": feed_id,
                "feedURL": xml_url,
                "title": element.attrib.get("title") or element.attrib.get("text"),
                "text": element.attrib.get("text"),
                "htmlUrl": element.attrib.get("htmlUrl"),
                "folder_path": "/".join(folder for folder in folders if folder),
            }
            return

        label = outline_label(element)
        next_folders = folders + ([label] if label else [])
        for child in element.findall("outline"):
            walk(child, next_folders)

    for child in body.findall("outline"):
        walk(child, [])

    return feeds


def read_feed_metadata(path: Path | None, url_to_feed_id: dict[str, str]) -> dict[str, dict[str, Any]]:
    if path is None or not path.exists():
        return {}

    try:
        with path.open("rb") as handle:
            plist = plistlib.load(handle)
    except Exception:
        logger.warning("Failed to read feed metadata plist from %s", path, exc_info=True)
        return {}

    if not isinstance(plist, dict):
        return {}

    feeds: dict[str, dict[str, Any]] = {}
    for feed_url, metadata in plist.items():
        if not isinstance(metadata, dict):
            continue
        feed_id = str(metadata.get("feedID") or url_to_feed_id.get(feed_url, feed_url))
        feeds[feed_id] = {"feedID": feed_id, "feedURL": feed_url, **metadata}
    return feeds


def compact_feed_record(record: dict[str, Any]) -> dict[str, Any]:
    edited_name = record.get("editedName")
    title = record.get("title") or record.get("text")
    display_name = edited_name or title or record.get("feedURL") or record.get("feedID")
    return {
        "feedID": record.get("feedID"),
        "feedURL": record.get("feedURL"),
        "title": title,
        "display_name": display_name,
        "folder_path": record.get("folder_path"),
        "homePageURL": record.get("homePageURL") or record.get("htmlUrl"),
        "iconURL": record.get("iconURL"),
        "faviconURL": record.get("faviconURL"),
        "editedName": edited_name,
        "externalID": record.get("externalID"),
        "lastCheckDate": datetime_to_timestamp(record.get("lastCheckDate")),
        "source_json": stable_json(record),
    }


def merge_feed_metadata(
    *,
    source_feed_ids: set[str],
    feed_settings_db: Path | None,
    opml_path: Path | None,
    feed_metadata_path: Path | None,
) -> list[dict[str, Any]]:
    settings = read_feed_settings(feed_settings_db)
    url_to_feed_id = {
        str(record["feedURL"]): feed_id
        for feed_id, record in settings.items()
        if record.get("feedURL")
    }
    opml = read_opml(opml_path, url_to_feed_id)
    plist = read_feed_metadata(feed_metadata_path, url_to_feed_id)

    merged: dict[str, dict[str, Any]] = {}
    for feed_id, record in settings.items():
        merged[feed_id] = {"feedID": feed_id, **record}
    for feed_id, record in plist.items():
        merged.setdefault(feed_id, {"feedID": feed_id}).update(record)
    for feed_id, record in opml.items():
        merged.setdefault(feed_id, {"feedID": feed_id}).update(
            {key: value for key, value in record.items() if value not in (None, "")}
        )

    for feed_id in source_feed_ids:
        merged.setdefault(feed_id, {"feedID": feed_id, "feedURL": feed_id})

    return [compact_feed_record(record) for _, record in sorted(merged.items())]


def sync_feed_records(
    conn: sqlite3.Connection, run_id: int, now: str, feeds: list[dict[str, Any]]
) -> int:
    updated = 0
    for feed in feeds:
        feed_id = feed["feedID"]
        source_hash = stable_hash(
            {key: feed.get(key) for key in feed if key not in {"source_hash"}}
        )
        existing = conn.execute(
            "SELECT source_hash, created_at FROM archive_feeds WHERE feedID = ?",
            (feed_id,),
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO archive_feeds(
                    feedID, feedURL, title, display_name, folder_path, homePageURL,
                    iconURL, faviconURL, editedName, externalID, lastCheckDate,
                    source_hash, source_json, created_at, updated_at, last_seen_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    feed_id,
                    feed.get("feedURL"),
                    feed.get("title"),
                    feed.get("display_name"),
                    feed.get("folder_path"),
                    feed.get("homePageURL"),
                    feed.get("iconURL"),
                    feed.get("faviconURL"),
                    feed.get("editedName"),
                    feed.get("externalID"),
                    feed.get("lastCheckDate"),
                    source_hash,
                    feed.get("source_json"),
                    now,
                    now,
                    now,
                ),
            )
            updated += 1
        elif existing["source_hash"] != source_hash:
            conn.execute(
                """
                UPDATE archive_feeds
                SET feedURL = ?, title = ?, display_name = ?, folder_path = ?,
                    homePageURL = ?, iconURL = ?, faviconURL = ?, editedName = ?,
                    externalID = ?, lastCheckDate = ?, source_hash = ?,
                    source_json = ?, updated_at = ?, last_seen_at = ?
                WHERE feedID = ?
                """,
                (
                    feed.get("feedURL"),
                    feed.get("title"),
                    feed.get("display_name"),
                    feed.get("folder_path"),
                    feed.get("homePageURL"),
                    feed.get("iconURL"),
                    feed.get("faviconURL"),
                    feed.get("editedName"),
                    feed.get("externalID"),
                    feed.get("lastCheckDate"),
                    source_hash,
                    feed.get("source_json"),
                    now,
                    now,
                    feed_id,
                ),
            )
            updated += 1
        else:
            conn.execute(
                "UPDATE archive_feeds SET last_seen_at = ? WHERE feedID = ?",
                (now, feed_id),
            )

        conn.execute(
            """
            INSERT INTO archive_feed_snapshots(
                run_id, snapshot_at, feedID, feedURL, title, display_name,
                folder_path, homePageURL, iconURL, faviconURL, editedName,
                externalID, lastCheckDate, source_json
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                now,
                feed_id,
                feed.get("feedURL"),
                feed.get("title"),
                feed.get("display_name"),
                feed.get("folder_path"),
                feed.get("homePageURL"),
                feed.get("iconURL"),
                feed.get("faviconURL"),
                feed.get("editedName"),
                feed.get("externalID"),
                feed.get("lastCheckDate"),
                feed.get("source_json"),
            ),
        )
    return updated


def start_run(
    conn: sqlite3.Connection,
    *,
    now: str,
    source_db: Path,
    source_account_dir: Path,
    schema_hash: str,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO archive_runs(started_at, source_db, source_account_dir, source_schema_hash)
        VALUES(?, ?, ?, ?)
        """,
        (now, str(source_db), str(source_account_dir), schema_hash),
    )
    conn.commit()
    return int(cursor.lastrowid)


def finish_run(conn: sqlite3.Connection, result: SyncResult, *, now: str, error: str | None = None) -> None:
    conn.execute(
        """
        UPDATE archive_runs
        SET finished_at = ?, articles_seen = ?, articles_inserted = ?,
            articles_updated = ?, statuses_seen = ?, statuses_updated = ?,
            authors_seen = ?, authors_upserted = ?, author_links_seen = ?,
            author_links_upserted = ?, feeds_seen = ?, feeds_updated = ?,
            source_deleted_marked = ?, error = ?
        WHERE run_id = ?
        """,
        (
            now,
            result.articles_seen,
            result.articles_inserted,
            result.articles_updated,
            result.statuses_seen,
            result.statuses_updated,
            result.authors_seen,
            result.authors_upserted,
            result.author_links_seen,
            result.author_links_upserted,
            result.feeds_seen,
            result.feeds_updated,
            result.source_deleted_marked,
            error,
            result.run_id,
        ),
    )
    conn.commit()


def enforce_schema_hash(
    conn: sqlite3.Connection,
    schema_hash: str,
    schema_payload: str,
    *,
    allow_schema_change: bool,
    now: str,
) -> None:
    previous_hash = get_metadata(conn, "source_schema_hash")
    previous_payload = (
        get_source_schema_payload(conn, previous_hash) if previous_hash else None
    )
    if previous_hash and previous_hash != schema_hash:
        if not allow_schema_change:
            raise RuntimeError(
                source_schema_change_message(
                    previous_hash=previous_hash,
                    current_hash=schema_hash,
                    previous_payload=previous_payload,
                    current_payload=schema_payload,
                )
            )
        logger.warning(
            "Accepted source schema hash change: %s -> %s (%s)",
            previous_hash,
            schema_hash,
            classify_schema_change(previous_payload, schema_payload),
        )
    record_source_schema(
        conn, schema_hash=schema_hash, payload=schema_payload, now=now
    )


def sync_archive(
    *,
    source_db: Path | None = None,
    data_dir: Path | None = None,
    archive_db: Path | None = None,
    feed_settings_db: Path | None = None,
    opml_path: Path | None = None,
    feed_metadata_path: Path | None = None,
    allow_schema_change: bool = False,
    now: str | None = None,
) -> SyncResult:
    now = now or utc_now_iso()
    resolved_source_db = resolve_source_db(source_db)
    source_account_dir = resolved_source_db.parent
    archive_db = resolve_archive_db(data_dir, archive_db)
    if archive_db.resolve() == resolved_source_db.resolve() or (
        archive_db.exists() and archive_db.samefile(resolved_source_db)
    ):
        raise ValueError("Archive database must be different from the NetNewsWire source database")
    logger.info("Starting NetNewsWire archive sync")
    logger.info("Source database: %s", resolved_source_db)
    logger.info("Archive database: %s", archive_db)

    if feed_settings_db is None:
        feed_settings_db = source_account_dir / "FeedSettings.db"
    if opml_path is None:
        opml_path = source_account_dir / "Subscriptions.opml"
    if feed_metadata_path is None:
        feed_metadata_path = source_account_dir / "FeedMetadata.plist"

    archive = connect_archive(archive_db)
    try:
        ensure_archive_schema(archive)
    except Exception:
        logger.exception("Failed to initialize archive schema")
        archive.close()
        raise

    with sqlite_snapshot(resolved_source_db, label="articles") as source:
        try:
            validate_source_schema(source)
            schema_payload = source_schema_payload(source)
            schema_hash = schema_payload_hash(schema_payload)
            enforce_schema_hash(
                archive,
                schema_hash,
                schema_payload,
                allow_schema_change=allow_schema_change,
                now=now,
            )
        except Exception:
            logger.exception("Failed to validate NetNewsWire source schema")
            archive.close()
            raise

        run_id = start_run(
            archive,
            now=now,
            source_db=resolved_source_db,
            source_account_dir=source_account_dir,
            schema_hash=schema_hash,
        )
        result = SyncResult(
            archive_db=str(archive_db),
            source_db=str(resolved_source_db),
            run_id=run_id,
            source_schema_hash=schema_hash,
        )

        try:
            with archive:
                present_article_columns = table_column_names(source, "articles")
                source_article_columns = ARTICLE_COLUMNS + [
                    column for column in OPTIONAL_ARTICLE_COLUMNS if column in present_article_columns
                ]
                missing_article_columns = [
                    column for column in OPTIONAL_ARTICLE_COLUMNS if column not in present_article_columns
                ]
                articles = [
                    row_to_dict(row, source_article_columns)
                    for row in source.execute(
                        f"SELECT {', '.join(source_article_columns)} FROM articles"
                    )
                ]
                statuses = [
                    row_to_dict(row, STATUS_COLUMNS)
                    for row in source.execute(
                        f"SELECT {', '.join(STATUS_COLUMNS)} FROM statuses"
                    )
                ]
                authors, author_links = read_source_authors(source)

                result.articles_seen = len(articles)
                result.statuses_seen = len(statuses)
                result.authors_seen = len(authors)
                result.author_links_seen = len(author_links)

                article_changed: set[str] = set()
                current_article_ids = {str(article["articleID"]) for article in articles}

                archive.execute("DROP TABLE IF EXISTS temp.current_article_ids")
                archive.execute(
                    "CREATE TEMP TABLE current_article_ids(articleID TEXT PRIMARY KEY)"
                )
                archive.executemany(
                    "INSERT INTO current_article_ids(articleID) VALUES(?)",
                    [(article_id,) for article_id in current_article_ids],
                )

                for article in articles:
                    status = upsert_if_changed(
                        archive, "articles", "articleID", source_article_columns, article
                    )
                    if status == "inserted":
                        result.articles_inserted += 1
                        article_changed.add(str(article["articleID"]))
                    elif status == "updated":
                        result.articles_updated += 1
                        article_changed.add(str(article["articleID"]))

                status_changed: set[str] = set()
                status_hash_by_article: dict[str, str] = {}
                for status_row in statuses:
                    status_hash = hash_row(status_row, STATUS_COLUMNS)
                    status_hash_by_article[str(status_row["articleID"])] = status_hash
                    status = upsert_if_changed(
                        archive, "statuses", "articleID", STATUS_COLUMNS, status_row
                    )
                    if status in {"inserted", "updated"}:
                        result.statuses_updated += 1
                        status_changed.add(str(status_row["articleID"]))

                for author in authors:
                    status = upsert_if_changed(
                        archive, "authors", "authorID", AUTHOR_COLUMNS, author
                    )
                    if status in {"inserted", "updated"}:
                        result.authors_upserted += 1

                authoritative_ids = authoritative_author_article_ids(source)
                current_links = {(str(link["authorID"]), str(link["articleID"])) for link in author_links}
                stale_links = [
                    (row["authorID"], row["articleID"])
                    for row in archive.execute("SELECT authorID, articleID FROM authorsLookup")
                    if str(row["articleID"]) in authoritative_ids
                    and (str(row["authorID"]), str(row["articleID"])) not in current_links
                ]
                archive.executemany(
                    "DELETE FROM authorsLookup WHERE authorID = ? AND articleID = ?", stale_links
                )

                for link in author_links:
                    before = archive.total_changes
                    archive.execute(
                        """
                        INSERT OR IGNORE INTO authorsLookup(authorID, articleID)
                        VALUES(?, ?)
                        """,
                        (link["authorID"], link["articleID"]),
                    )
                    if archive.total_changes > before:
                        result.author_links_upserted += 1

                for article in articles:
                    article_id = str(article["articleID"])
                    # Older sources cannot replace metadata for columns they lack.
                    if missing_article_columns:
                        archived_fields = select_row(
                            archive, "articles", "articleID", article_id, missing_article_columns
                        )
                        if archived_fields is not None:
                            article.update(archived_fields)
                    # Keep pre-migration hashes valid for articles without this metadata.
                    hash_columns = ARTICLE_HASH_COLUMNS + [
                        column for column in OPTIONAL_ARTICLE_COLUMNS if article.get(column) is not None
                    ]
                    article_hash = hash_row(article, hash_columns)
                    status_hash = status_hash_by_article.get(article_id, "")
                    existing_meta = archive.execute(
                        """
                        SELECT created_at, updated_at, article_hash, status_hash
                        FROM archive_article_meta
                        WHERE articleID = ?
                        """,
                        (article_id,),
                    ).fetchone()

                    changed = (
                        article_id in article_changed
                        or article_id in status_changed
                        or existing_meta is None
                    )
                    if existing_meta is None:
                        archive.execute(
                            """
                            INSERT INTO archive_article_meta(
                                articleID, created_at, updated_at, last_seen_at,
                                source_deleted_at, article_hash, status_hash
                            )
                            VALUES(?, ?, ?, ?, NULL, ?, ?)
                            """,
                            (article_id, now, now, now, article_hash, status_hash),
                        )
                    else:
                        archive.execute(
                            """
                            UPDATE archive_article_meta
                            SET updated_at = ?, last_seen_at = ?, source_deleted_at = NULL,
                                article_hash = ?, status_hash = ?
                            WHERE articleID = ?
                            """,
                            (
                                now if changed else existing_meta["updated_at"],
                                now,
                                article_hash,
                                status_hash,
                                article_id,
                            ),
                        )

                    if article_id in article_changed or existing_meta is None:
                        update_search_doc(archive, article)

                before_deleted = archive.total_changes
                archive.execute(
                    """
                    UPDATE archive_article_meta
                    SET source_deleted_at = ?
                    WHERE source_deleted_at IS NULL
                      AND NOT EXISTS (
                        SELECT 1
                        FROM current_article_ids c
                        WHERE c.articleID = archive_article_meta.articleID
                      )
                    """,
                    (now,),
                )
                result.source_deleted_marked = archive.total_changes - before_deleted
                archive.execute("DROP TABLE IF EXISTS temp.current_article_ids")

                feed_records = merge_feed_metadata(
                    source_feed_ids={str(article["feedID"]) for article in articles},
                    feed_settings_db=feed_settings_db,
                    opml_path=opml_path,
                    feed_metadata_path=feed_metadata_path,
                )
                result.feeds_seen = len(feed_records)
                result.feeds_updated = sync_feed_records(archive, run_id, now, feed_records)

            finish_run(archive, result, now=utc_now_iso())
            logger.info(
                "Sync completed: %s inserted, %s updated, %s statuses updated, %s feeds updated",
                result.articles_inserted,
                result.articles_updated,
                result.statuses_updated,
                result.feeds_updated,
            )
            return result
        except Exception as exc:
            logger.exception("Sync failed")
            finish_run(archive, result, now=utc_now_iso(), error=str(exc))
            raise
        finally:
            archive.close()


def get_stats(archive_db: Path) -> dict[str, Any]:
    conn = connect_readonly(archive_db)
    try:
        last_run = conn.execute(
            """
            SELECT run_id, started_at, finished_at, source_db, error
            FROM archive_runs
            ORDER BY run_id DESC
            LIMIT 1
            """
        ).fetchone()
        return {
            "archive_db": str(archive_db),
            "articles": conn.execute("SELECT COUNT(*) AS c FROM articles").fetchone()["c"],
            "feeds": conn.execute("SELECT COUNT(*) AS c FROM archive_feeds").fetchone()["c"],
            "starred": conn.execute(
                "SELECT COUNT(*) AS c FROM articles a JOIN statuses s "
                "ON s.articleID = a.articleID WHERE s.starred = 1"
            ).fetchone()["c"],
            "unread": conn.execute(
                "SELECT COUNT(*) AS c FROM articles a LEFT JOIN statuses s "
                "ON s.articleID = a.articleID WHERE COALESCE(s.read, 0) = 0"
            ).fetchone()["c"],
            "source_deleted": conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM archive_article_meta
                WHERE source_deleted_at IS NOT NULL
                """
            ).fetchone()["c"],
            "last_run": dict(last_run) if last_run else None,
        }
    finally:
        conn.close()


def parse_date_filter(value: str | None) -> float | None:
    if not value:
        return None
    try:
        timestamp = float(value)
    except ValueError:
        pass
    else:
        if not math.isfinite(timestamp):
            raise ValueError("Date filter must be a finite timestamp or ISO date")
        return timestamp
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    except (ValueError, OverflowError) as exc:
        raise ValueError("Date filter must be a finite timestamp or ISO date") from exc


def bool_from_param(value: str | None) -> bool | None:
    if value is None or value == "":
        return None
    return value.lower() in {"1", "true", "yes", "on"}


def quote_fts_query(query: str) -> str:
    tokens = [token.replace('"', '""') for token in query.strip().split() if token]
    if not tokens:
        return '""'
    return " AND ".join(f'"{token}"' for token in tokens)


# FTS5's default tokenizer treats a run of Han characters as one word.
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U000323af]")


def _text_condition(q: str, *, title_only: bool, fallback: bool) -> tuple[str, list[str]]:
    terms = list(dict.fromkeys(q.split()))
    if len(terms) > 64:
        raise ValueError("请缩短搜索词，最多可同时搜索 64 个词。")
    if not title_only and not fallback and not _CJK.search(q):
        return "a.articleID IN (SELECT articleID FROM archive_search WHERE archive_search MATCH ?)", [quote_fts_query(q)]

    # Use literal substring matching for unsegmented text. Keep %, _ and quotes literal.
    fields = ["a.title"]
    if not title_only:
        if fallback:
            fields += ["a.summary", "a.contentText", "a.markdown", "nnw_text(a.contentHTML)"]
        else:
            # Older archives can have empty indexed text for CDATA-wrapped HTML.
            fields = ["d.title", """COALESCE(NULLIF(d.body, ''), (
                SELECT nnw_text(raw.contentHTML) FROM articles raw WHERE raw.articleID = d.articleID
            ))"""]
    clauses, params = [], []
    for term in terms:
        fold = term.lower() != term.upper()
        values = [f"lower({field})" if fold else field for field in fields]
        clauses.append("(" + " OR ".join(f"instr({field}, ?)" for field in values) + ")")
        params.extend([term.lower() if fold else term] * len(values))
    condition = " AND ".join(clauses)
    if not title_only and not fallback:
        condition = f"a.articleID IN (SELECT d.articleID FROM archive_search d WHERE {condition})"
    return condition, params


def _candidates(
    *,
    q: str = "",
    feed_id: str | None = None,
    folder: str | None = None,
    starred: bool | None = None,
    unread: bool | None = None,
    retained: bool | None = None,
    title_only: bool = False,
    date_from: str | None = None,
    date_to: str | None = None,
    fallback: bool = False,
) -> tuple[str, list[Any], bool]:
    params: list[Any] = []
    where: list[str] = []
    joins = ""
    # The covering articles index supplies both the ID and publication date. Most
    # rows have a date, so defer looking up the arrival date until it is needed.
    stamp = "COALESCE(a.datePublished, (SELECT dateArrived FROM statuses WHERE articleID = a.articleID), 0)"
    if q.strip():
        condition, args = _text_condition(q, title_only=title_only, fallback=fallback)
        where.append(condition)
        params.extend(args)
    if feed_id:
        where.append("a.feedID = ?")
        params.append(feed_id)
    if folder:
        where.append("a.feedID IN (SELECT feedID FROM archive_feeds WHERE folder_path = ?)")
        params.append(folder)
    if starred:
        where.append("a.articleID IN (SELECT articleID FROM statuses WHERE starred = 1)")
    if unread is not None or starred is False:
        joins = "LEFT JOIN statuses s ON s.articleID = a.articleID"
        stamp = "COALESCE(a.datePublished, s.dateArrived, 0)"
        if starred is False:
            where.append("COALESCE(s.starred, 0) = 0")
        if unread is not None:
            where.append("COALESCE(s.read, 0) = ?")
            params.append(0 if unread else 1)
    if retained is not None:
        operator = "EXISTS" if retained else "NOT EXISTS"
        where.append(
            f"{operator} (SELECT 1 FROM archive_article_meta m "
            "WHERE m.articleID = a.articleID AND m.source_deleted_at IS NOT NULL)"
        )

    from_ts = parse_date_filter(date_from)
    to_ts = parse_date_filter(date_to)
    date_only_end = bool(date_to and len(date_to) == 10 and date_to[4] == "-" and date_to[7] == "-")
    if date_only_end and to_ts is not None:
        to_ts += 24 * 60 * 60
    if from_ts is not None and to_ts is not None and (
        from_ts >= to_ts if date_only_end else from_ts > to_ts
    ):
        raise ValueError("Start date must not be after end date")
    if from_ts is not None:
        where.append(f"{stamp} >= ?")
        params.append(from_ts)
    if to_ts is not None:
        operator = "<" if date_only_end else "<="
        where.append(f"{stamp} {operator} ?")
        params.append(to_ts)

    condition = "WHERE " + " AND ".join(where) if where else ""
    return f"SELECT a.articleID, {stamp} AS stamp FROM articles a {joins} {condition}", params, bool(where)


def _excerpt(row: dict[str, Any], q: str) -> str:
    preview = html_to_text(row.pop("preview_source"))
    if not q.strip():
        return preview[:240]
    # Pick a passage near a hit, even when the feed supplied an unrelated summary.
    sources = (
        row.pop("contentText"), row.pop("markdown"),
        html_to_text(row.pop("contentHTML")), html_to_text(row.get("summary")),
    )
    words = [word.lower() for word in q.split()]
    for text in sources:
        if not text:
            continue
        lower = text.lower()
        hit = min((i for word in words if (i := lower.find(word)) >= 0), default=-1)
        if hit >= 0:
            start = max(0, hit - 22)
            return ("…" if start else "") + " ".join(text[start:start + 240].split())
    return preview[:240]


@dataclass
class _ArticlePage:
    total: int
    offset: int
    items: list[dict[str, Any]]


def _search_rows(
    archive_db: Path, filters: dict[str, Any], *, limit: int, offset: int = 0,
    order: str = "newest", clamp: bool = False, locate: str | None = None,
) -> _ArticlePage:
    if order not in {"oldest", "newest"}:
        raise ValueError("Invalid sort order")
    direction = "ASC" if order == "oldest" else "DESC"
    q = filters.get("q", "").strip()
    content = "a.contentText, a.markdown, a.contentHTML," if q else ""

    def execute(conn: sqlite3.Connection, *, fallback: bool = False) -> list[sqlite3.Row]:
        candidates, args, filtered = _candidates(**filters, fallback=fallback)
        if not limit:
            return conn.execute(f"SELECT COUNT(*) AS total FROM ({candidates})", args).fetchall()
        # Count and select IDs from a single snapshot. Sort only these two small
        # columns, then load the payload for at most one page of articles.
        count_source = "candidates" if filtered else "articles"
        materialize = "MATERIALIZED" if filtered and sqlite3.sqlite_version_info >= (3, 35) else ""
        if locate:
            # A bookmark remains valid after new arrivals shift the article to a different page.
            before = ">" if order == "newest" else "<"
            offset_sql = f"""(SELECT COUNT(*) / ? * ?
                FROM (SELECT stamp, articleID FROM candidates WHERE articleID = ?) target
                CROSS JOIN candidates c
                WHERE (c.stamp, c.articleID) {before} (target.stamp, target.articleID))"""
            args.extend([limit, limit, locate])
        elif clamp:
            offset_sql = "MIN(?, MAX(0, (total - 1) / ?) * ?)"
            args.extend([offset, limit, limit])
        else:
            offset_sql = "?"
            args.append(offset)
        sql = f"""
            WITH candidates AS {materialize} ({candidates}),
            tally AS (SELECT COUNT(*) AS total FROM {count_source}),
            bounds AS (SELECT total, {offset_sql} AS first_row FROM tally),
            picked AS (
                SELECT articleID, stamp FROM candidates
                ORDER BY stamp {direction}, articleID {direction}
                LIMIT ? OFFSET (SELECT first_row FROM bounds)
            )
            SELECT bounds.total, bounds.first_row, a.articleID, a.feedID, a.title, a.url, a.externalURL, a.summary,
                a.imageURL, a.bannerImageURL, a.datePublished, a.dateModified, {content}
                SUBSTR(COALESCE(NULLIF(a.summary, ''), NULLIF(a.contentText, ''),
                    NULLIF(a.markdown, ''), a.contentHTML), 1, 1600) AS preview_source,
                s.read, s.starred, s.dateArrived,
                f.display_name AS feedTitle, f.feedURL, f.folder_path,
                m.created_at, m.updated_at, m.last_seen_at, m.source_deleted_at
            FROM picked p
            JOIN articles a ON a.articleID = p.articleID
            LEFT JOIN statuses s ON s.articleID = p.articleID
            LEFT JOIN archive_feeds f ON f.feedID = a.feedID
            LEFT JOIN archive_article_meta m ON m.articleID = a.articleID
            CROSS JOIN bounds
            ORDER BY p.stamp {direction}, p.articleID {direction}
        """
        args.append(limit)
        return conn.execute(sql, args).fetchall()

    conn = connect_readonly(archive_db)
    try:
        conn.create_function("nnw_text", 1, html_to_text)
        try:
            rows = execute(conn)
        except sqlite3.OperationalError as exc:
            if not q or not any(token in str(exc).lower() for token in ("archive_search", "fts5")):
                raise
            rows = execute(conn, fallback=True)
        total = int(rows[0]["total"]) if rows else 0
        first = int(rows[0]["first_row"]) if limit and rows else 0
        items = [dict(row) for row in rows] if limit else []
        for item in items:
            item.pop("total")
            item.pop("first_row")
            item["excerpt"] = _excerpt(item, q)
        return _ArticlePage(total, first, items)
    finally:
        conn.close()


def search_articles(
    archive_db: Path, *, limit: int = 50, offset: int = 0, order: str = "newest", **filters: Any,
) -> list[dict[str, Any]]:
    return _search_rows(archive_db, filters, limit=max(1, min(limit, 200)), offset=max(0, offset), order=order).items


def count_articles(archive_db: Path, **filters: Any) -> int:
    return _search_rows(archive_db, filters, limit=0).total


def search_articles_page(
    archive_db: Path, *, page: int = 1, page_size: int = 50, order: str = "newest",
    locate: str | None = None, **filters: Any,
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(10, min(page_size, 200))
    result = _search_rows(
        archive_db, filters, limit=page_size, offset=(page - 1) * page_size,
        order=order, clamp=True, locate=locate,
    )
    return {
        "items": result.items,
        "page": result.offset // page_size + 1,
        "page_size": page_size,
        "total": result.total,
        "pages": max(1, (result.total + page_size - 1) // page_size),
    }


def get_article(archive_db: Path, article_id: str) -> dict[str, Any] | None:
    conn = connect_readonly(archive_db)
    try:
        row = conn.execute(
            """
            SELECT
                a.*, s.read, s.starred, s.dateArrived,
                f.display_name AS feedTitle, f.feedURL, f.folder_path,
                m.created_at, m.updated_at, m.last_seen_at, m.source_deleted_at
            FROM articles a
            LEFT JOIN statuses s ON s.articleID = a.articleID
            LEFT JOIN archive_feeds f ON f.feedID = a.feedID
            LEFT JOIN archive_article_meta m ON m.articleID = a.articleID
            WHERE a.articleID = ?
            """,
            (article_id,),
        ).fetchone()
        if row is None:
            return None
        article = dict(row)
        authors = conn.execute(
            """
            SELECT au.*
            FROM authors au
            JOIN authorsLookup l ON l.authorID = au.authorID
            WHERE l.articleID = ?
            ORDER BY au.name
            """,
            (article_id,),
        ).fetchall()
        article["authors"] = [dict(author) for author in authors]
        return article
    finally:
        conn.close()


def list_feeds(archive_db: Path) -> list[dict[str, Any]]:
    conn = connect_readonly(archive_db)
    try:
        rows = conn.execute(
            """
            SELECT f.*, COUNT(a.articleID) AS article_count
            FROM archive_feeds f
            LEFT JOIN articles a ON a.feedID = f.feedID
            GROUP BY f.feedID
            ORDER BY COALESCE(f.folder_path, ''), COALESCE(f.display_name, f.feedID)
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>NetNewsWire Archive</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f7f7f4;
      --panel: #ffffff;
      --ink: #202124;
      --muted: #63666a;
      --line: #d7d8d0;
      --accent: #0f766e;
      --accent-soft: #d9f1ee;
      --danger: #9f1239;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #151617;
        --panel: #202224;
        --ink: #f2f2ef;
        --muted: #a6a8ab;
        --line: #383b40;
        --accent: #2dd4bf;
        --accent-soft: #123d39;
        --danger: #fb7185;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      background: var(--bg);
      color: var(--ink);
      font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    header {
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 14px 18px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
    }
    h1 {
      margin: 0;
      font-size: 18px;
      font-weight: 650;
    }
    .stats {
      color: var(--muted);
      margin-left: auto;
      white-space: nowrap;
    }
    .layout {
      display: grid;
      grid-template-columns: minmax(320px, 420px) 1fr;
      min-height: calc(100vh - 57px);
    }
    aside {
      border-right: 1px solid var(--line);
      background: var(--panel);
      min-width: 0;
    }
    .filters {
      display: grid;
      grid-template-columns: 1fr auto auto;
      gap: 8px;
      padding: 12px;
      border-bottom: 1px solid var(--line);
    }
    input, select, button {
      min-height: 34px;
      border: 1px solid var(--line);
      background: var(--bg);
      color: var(--ink);
      border-radius: 6px;
      padding: 0 10px;
      font: inherit;
    }
    button {
      cursor: pointer;
      background: var(--accent);
      color: #fff;
      border-color: transparent;
      min-width: 38px;
    }
    .toggles {
      display: flex;
      gap: 10px;
      padding: 0 12px 12px;
      color: var(--muted);
    }
    .toggles label {
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .results {
      overflow: auto;
      max-height: calc(100vh - 145px);
    }
    .item {
      display: block;
      width: 100%;
      text-align: left;
      border: 0;
      border-bottom: 1px solid var(--line);
      border-radius: 0;
      color: var(--ink);
      background: transparent;
      padding: 12px;
    }
    .item:hover, .item.active {
      background: var(--accent-soft);
    }
    .item-title {
      font-weight: 620;
      overflow-wrap: anywhere;
    }
    .item-meta {
      color: var(--muted);
      margin-top: 4px;
      font-size: 12px;
      overflow-wrap: anywhere;
    }
    main {
      min-width: 0;
      display: grid;
      grid-template-rows: auto 1fr;
    }
    .article-head {
      padding: 16px 18px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
    }
    .article-head h2 {
      margin: 0 0 8px;
      font-size: 22px;
      letter-spacing: 0;
      overflow-wrap: anywhere;
    }
    .article-meta {
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      gap: 8px 14px;
    }
    iframe {
      width: 100%;
      height: 100%;
      border: 0;
      background: #fff;
    }
    .empty {
      padding: 24px;
      color: var(--muted);
    }
    .deleted {
      color: var(--danger);
    }
    @media (max-width: 820px) {
      .layout { grid-template-columns: 1fr; }
      aside { border-right: 0; border-bottom: 1px solid var(--line); }
      .results { max-height: 42vh; }
      main { min-height: 58vh; }
      .stats { display: none; }
    }
  </style>
</head>
<body>
  <header>
    <h1>NetNewsWire Archive</h1>
    <div class="stats" id="stats"></div>
  </header>
  <div class="layout">
    <aside>
      <form class="filters" id="filters">
        <input id="q" name="q" placeholder="Search" autocomplete="off">
        <select id="feed" name="feed"><option value="">All feeds</option></select>
        <button type="submit" title="Search">Search</button>
      </form>
      <div class="toggles">
        <label><input id="starred" type="checkbox"> Starred</label>
        <label><input id="unread" type="checkbox"> Unread</label>
      </div>
      <div class="results" id="results"></div>
    </aside>
    <main>
      <section class="article-head">
        <h2 id="article-title">Select an article</h2>
        <div class="article-meta" id="article-meta"></div>
      </section>
      <iframe id="article-frame" sandbox="allow-popups allow-popups-to-escape-sandbox"></iframe>
    </main>
  </div>
  <script>
    const results = document.getElementById('results');
    const filters = document.getElementById('filters');
    const feed = document.getElementById('feed');
    const q = document.getElementById('q');
    const starred = document.getElementById('starred');
    const unread = document.getElementById('unread');
    const stats = document.getElementById('stats');
    const title = document.getElementById('article-title');
    const meta = document.getElementById('article-meta');
    const frame = document.getElementById('article-frame');

    function fmtTime(value) {
      if (value === null || value === undefined || value === '') return '';
      const num = Number(value);
      if (!Number.isNaN(num)) return new Date(num * 1000).toLocaleDateString();
      return String(value);
    }

    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
      }[c]));
    }

    async function loadStats() {
      const data = await fetch('/api/stats').then(r => r.json());
      stats.textContent = `${data.articles} articles | ${data.feeds} feeds | ${data.source_deleted} retained`;
    }

    async function loadFeeds() {
      const data = await fetch('/api/feeds').then(r => r.json());
      for (const item of data) {
        const option = document.createElement('option');
        option.value = item.feedID;
        option.textContent = `${item.display_name || item.feedID} (${item.article_count})`;
        feed.appendChild(option);
      }
    }

    function renderResults(items) {
      results.replaceChildren();
      if (!items.length) {
        const empty = document.createElement('div');
        empty.className = 'empty';
        empty.textContent = 'No results';
        results.appendChild(empty);
        return;
      }
      for (const item of items) {
        const button = document.createElement('button');
        button.className = 'item';
        button.type = 'button';
        const itemTitle = document.createElement('div');
        itemTitle.className = 'item-title';
        itemTitle.textContent = item.title || '(untitled)';
        const itemMeta = document.createElement('div');
        itemMeta.className = 'item-meta';
        itemMeta.textContent = [
          item.feedTitle || item.feedID,
          fmtTime(item.datePublished || item.dateArrived),
          item.starred ? 'starred' : '',
          item.source_deleted_at ? 'retained' : ''
        ].filter(Boolean).join(' | ');
        button.append(itemTitle, itemMeta);
        button.addEventListener('click', () => loadArticle(item.articleID, button));
        results.appendChild(button);
      }
    }

    async function search() {
      const params = new URLSearchParams();
      if (q.value) params.set('q', q.value);
      if (feed.value) params.set('feed_id', feed.value);
      if (starred.checked) params.set('starred', '1');
      if (unread.checked) params.set('unread', '1');
      const data = await fetch(`/api/search?${params}`).then(r => r.json());
      renderResults(data);
    }

    async function loadArticle(articleID, button) {
      document.querySelectorAll('.item.active').forEach(el => el.classList.remove('active'));
      button?.classList.add('active');
      const article = await fetch(`/api/articles/${encodeURIComponent(articleID)}`).then(r => r.json());
      title.textContent = article.title || '(untitled)';
      meta.replaceChildren();
      for (const value of [
        article.feedTitle || article.feedID,
        fmtTime(article.datePublished || article.dateArrived),
        article.starred ? 'starred' : '',
        article.source_deleted_at ? 'retained from source deletion' : ''
      ].filter(Boolean)) {
        const span = document.createElement('span');
        span.textContent = value;
        if (value.startsWith('retained')) span.className = 'deleted';
        meta.appendChild(span);
      }
      const body = article.contentHTML || `<pre>${escapeHtml(article.contentText || article.markdown || article.summary || '')}</pre>`;
      frame.srcdoc = `<!doctype html><meta charset="utf-8"><base target="_blank"><style>body{font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:28px;max-width:820px;color:#202124}img{max-width:100%;height:auto}pre{white-space:pre-wrap}</style>${body}`;
    }

    filters.addEventListener('submit', event => { event.preventDefault(); search(); });
    starred.addEventListener('change', search);
    unread.addEventListener('change', search);
    loadStats();
    loadFeeds().then(search);
  </script>
</body>
</html>
"""


class ArchiveRequestHandler(BaseHTTPRequestHandler):
    archive_db: Path
    server_version = "NNWArchive/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"{self.address_string()} - {fmt % args}\n")

    def send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, body_text: str, status: int = 200) -> None:
        body = body_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        self.send_json({"error": "write operations are not supported"}, status=405)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        try:
            if parsed.path in {"/", "/index.html"}:
                self.send_html(INDEX_HTML)
                return

            if parsed.path == "/api/stats":
                self.send_json(get_stats(self.archive_db))
                return

            if parsed.path == "/api/feeds":
                self.send_json(list_feeds(self.archive_db))
                return

            if parsed.path == "/api/search":
                self.send_json(
                    search_articles(
                        self.archive_db,
                        q=params.get("q", [""])[0],
                        feed_id=params.get("feed_id", [None])[0],
                        folder=params.get("folder", [None])[0],
                        starred=bool_from_param(params.get("starred", [None])[0]),
                        unread=bool_from_param(params.get("unread", [None])[0]),
                        date_from=params.get("from", [None])[0],
                        date_to=params.get("to", [None])[0],
                        limit=int(params.get("limit", ["50"])[0]),
                        offset=int(params.get("offset", ["0"])[0]),
                    )
                )
                return

            if parsed.path.startswith("/api/articles/"):
                article_id = urllib.parse.unquote(parsed.path.removeprefix("/api/articles/"))
                article = get_article(self.archive_db, article_id)
                if article is None:
                    self.send_json({"error": "article not found"}, status=404)
                else:
                    self.send_json(article)
                return

            self.send_json({"error": "not found"}, status=404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, status=500)


def make_handler(archive_db: Path) -> type[ArchiveRequestHandler]:
    class Handler(ArchiveRequestHandler):
        pass

    Handler.archive_db = archive_db
    return Handler


def run_web(archive_db: Path, *, host: str, port: int) -> None:
    conn = connect_archive(archive_db)
    try:
        ensure_archive_schema(conn)
    finally:
        conn.close()
    handler = make_handler(archive_db)
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Serving NetNewsWire archive at http://{host}:{port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


def launchd_plist_path(label: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def launchd_program_arguments(args: argparse.Namespace) -> list[str]:
    uv_path = shutil.which("uv") or "uv"
    script_path = str(Path(__file__).resolve())
    command = [
        uv_path,
        "run",
        "--no-sync",
        "--",
        "python",
        script_path,
        "sync",
        "--source",
        str(args.source),
        "--data-dir",
        str(args.data_dir),
    ]
    if args.archive_db:
        command.extend(["--archive-db", str(args.archive_db)])
    if args.allow_schema_change:
        command.append("--allow-schema-change")
    return command


def install_launchd(args: argparse.Namespace) -> Path:
    path = launchd_plist_path(args.label)
    plist = {
        "Label": args.label,
        "ProgramArguments": launchd_program_arguments(args),
        "StartCalendarInterval": {"Hour": args.hour, "Minute": args.minute},
        "StandardOutPath": str(args.data_dir / "launchd.out.log"),
        "StandardErrorPath": str(args.data_dir / "launchd.err.log"),
        "EnvironmentVariables": {
            "UV_CACHE_DIR": "/tmp/uv-cache",
            "PATH": os.environ.get(
                "PATH",
                "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            ),
        },
    }

    if args.dry_run:
        sys.stdout.buffer.write(plistlib.dumps(plist, sort_keys=False))
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        plistlib.dump(plist, handle, sort_keys=False)

    if args.load:
        subprocess.run(["launchctl", "load", str(path)], check=True)
    return path


def uninstall_launchd(args: argparse.Namespace) -> Path:
    path = launchd_plist_path(args.label)
    if args.unload and path.exists():
        subprocess.run(["launchctl", "unload", str(path)], check=False)
    if path.exists():
        path.unlink()
    return path


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE_DB)
    parser.add_argument("--data-dir", type=Path, default=default_state_dir())
    parser.add_argument("--archive-db", type=Path)
    parser.add_argument("--feed-settings-db", type=Path)
    parser.add_argument("--opml", dest="opml_path", type=Path)
    parser.add_argument("--feed-metadata", dest="feed_metadata_path", type=Path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Archive NetNewsWire articles into a long-term SQLite database."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    sync_parser = subparsers.add_parser("sync", help="Merge the current NNW DB into the archive.")
    add_common_args(sync_parser)
    sync_parser.add_argument("--allow-schema-change", action="store_true")

    stats_parser = subparsers.add_parser("stats", help="Print archive summary as JSON.")
    add_common_args(stats_parser)

    web_parser = subparsers.add_parser("web", help="Run the local read-only search UI.")
    add_common_args(web_parser)
    web_parser.add_argument("--host", default="127.0.0.1")
    web_parser.add_argument("--port", type=int, default=8765)

    install_parser = subparsers.add_parser(
        "install-launchd", help="Install a daily sync LaunchAgent."
    )
    add_common_args(install_parser)
    install_parser.add_argument("--label", default=DEFAULT_LABEL)
    install_parser.add_argument("--hour", type=int, default=2)
    install_parser.add_argument("--minute", type=int, default=15)
    install_parser.add_argument("--allow-schema-change", action="store_true")
    install_parser.add_argument("--load", action="store_true")
    install_parser.add_argument("--dry-run", action="store_true")

    uninstall_parser = subparsers.add_parser(
        "uninstall-launchd", help="Remove the daily sync LaunchAgent."
    )
    uninstall_parser.add_argument("--label", default=DEFAULT_LABEL)
    uninstall_parser.add_argument("--unload", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "sync":
        result = sync_archive(
            source_db=args.source,
            data_dir=args.data_dir,
            archive_db=args.archive_db,
            feed_settings_db=args.feed_settings_db,
            opml_path=args.opml_path,
            feed_metadata_path=args.feed_metadata_path,
            allow_schema_change=args.allow_schema_change,
        )
        print(json.dumps(asdict(result), indent=2, ensure_ascii=False))
        return 0

    if args.command == "stats":
        archive_db = resolve_archive_db(args.data_dir, args.archive_db)
        print(json.dumps(get_stats(archive_db), indent=2, ensure_ascii=False))
        return 0

    if args.command == "web":
        archive_db = resolve_archive_db(args.data_dir, args.archive_db)
        run_web(archive_db, host=args.host, port=args.port)
        return 0

    if args.command == "install-launchd":
        path = install_launchd(args)
        if not args.dry_run:
            print(f"Installed LaunchAgent: {path}")
        return 0

    if args.command == "uninstall-launchd":
        path = uninstall_launchd(args)
        print(f"Removed LaunchAgent: {path}")
        return 0

    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(1)
