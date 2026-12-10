"""Persistence for finished reports.

A report is one JSON document keyed by an unguessable id, which is all the
"share this report" link needs. Three interchangeable backends:

* ``sqlite``: a file on local disk. Default for development and Docker.
* ``gcs``: one object per report in a Cloud Storage bucket. Used on Cloud Run,
  whose filesystem is ephemeral; a bucket lifecycle rule deletes old reports.
* ``memory``: for tests.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Protocol

from .config import Settings
from .schemas import Report


def new_report_id() -> str:
    """96 bits of randomness: the id doubles as the access token for the report."""
    return secrets.token_urlsafe(12)


def is_valid_id(report_id: str) -> bool:
    return 8 <= len(report_id) <= 64 and all(c.isalnum() or c in "-_" for c in report_id)


class ReportStore(Protocol):
    name: str

    def save(self, report: Report) -> None: ...

    def get(self, report_id: str) -> Report | None: ...


class MemoryStore:
    name = "memory"

    def __init__(self) -> None:
        self._items: dict[str, str] = {}

    def save(self, report: Report) -> None:
        self._items[report.id] = report.model_dump_json()

    def get(self, report_id: str) -> Report | None:
        raw = self._items.get(report_id)
        return Report.model_validate_json(raw) if raw else None


class SQLiteStore:
    name = "sqlite"

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS reports ("
                " id TEXT PRIMARY KEY,"
                " created_at TEXT NOT NULL,"
                " body TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        # One short-lived connection per call: safe across worker threads.
        return sqlite3.connect(self._path, timeout=10)

    def save(self, report: Report) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO reports (id, created_at, body) VALUES (?, ?, ?)",
                (report.id, report.created_at, report.model_dump_json()),
            )

    def get(self, report_id: str) -> Report | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT body FROM reports WHERE id = ?", (report_id,)).fetchone()
        return Report.model_validate_json(row[0]) if row else None


class GCSStore:
    name = "gcs"

    def __init__(self, bucket: str) -> None:
        from google.cloud import storage  # imported lazily: only needed on GCP

        self._bucket = storage.Client().bucket(bucket)

    @staticmethod
    def _key(report_id: str) -> str:
        return f"reports/{report_id}.json"

    def save(self, report: Report) -> None:
        blob = self._bucket.blob(self._key(report.id))
        blob.upload_from_string(report.model_dump_json(), content_type="application/json")

    def get(self, report_id: str) -> Report | None:
        from google.cloud.exceptions import NotFound

        try:
            raw = self._bucket.blob(self._key(report_id)).download_as_bytes()
        except NotFound:
            return None
        return Report.model_validate(json.loads(raw))


def build_store(settings: Settings) -> ReportStore:
    if settings.store_backend == "memory":
        return MemoryStore()
    if settings.store_backend == "gcs":
        if not settings.gcs_bucket:
            raise ValueError("STORE_BACKEND=gcs requires GCS_BUCKET")
        return GCSStore(settings.gcs_bucket)
    return SQLiteStore(settings.data_dir / "fineprint.db")
