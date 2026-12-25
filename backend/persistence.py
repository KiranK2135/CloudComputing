"""Storage for the UG-21 backend.

ResultCache  - saves finished results in Cloud Storage, so a repeated request comes back
               in under a second instead of re-running Earth Engine for 1-3 minutes.
RequestLog   - writes one Firestore document per request (what was asked, how long it
               took, whether the cache was used), which the frontend can show as history.

Both fall back to simple in-memory versions when the cloud settings are not given, so the
backend can be tested on a laptop or in CI without a Google Cloud login.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("ug21.persistence")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------------------
# Result cache (Cloud Storage)
# --------------------------------------------------------------------------------------
class ResultCache:
    """Cache of finished results, keyed by a hash of the request.

    Earth Engine tile URLs stop working after a while, so a cached result is only reused
    while it is younger than `max_age_hours`. After that the request is run again.
    """

    def __init__(self, bucket_name: str | None = None, max_age_hours: float = 6.0):
        self.max_age = timedelta(hours=max_age_hours)
        self.bucket_name = bucket_name
        self._memory: dict[str, dict] = {}
        self._bucket = None
        if bucket_name:
            from google.cloud import storage   # only needed when a bucket is configured
            self._bucket = storage.Client().bucket(bucket_name)

    @classmethod
    def from_env(cls) -> "ResultCache":
        return cls(bucket_name=os.environ.get("RESULTS_BUCKET") or None,
                   max_age_hours=float(os.environ.get("CACHE_MAX_AGE_HOURS", "6")))

    @property
    def backend(self) -> str:
        return f"gs://{self.bucket_name}" if self._bucket else "memory"

    def _read(self, key: str) -> dict | None:
        if self._bucket is None:
            return self._memory.get(key)
        blob = self._bucket.blob(f"results/{key}.json")
        if not blob.exists():
            return None
        return json.loads(blob.download_as_text())

    def _write(self, key: str, record: dict) -> None:
        if self._bucket is None:
            self._memory[key] = record
            return
        self._bucket.blob(f"results/{key}.json").upload_from_string(
            json.dumps(record), content_type="application/json")

    def get(self, key: str) -> dict | None:
        """Return the cached result, or None if missing or too old.
        A cache problem never breaks a request: it just counts as a miss."""
        try:
            record = self._read(key)
        except Exception:
            logger.warning("Cache read failed for %s", key, exc_info=True)
            return None
        if not record:
            return None
        saved_at = datetime.fromisoformat(record["saved_at"])
        if _now() - saved_at > self.max_age:
            return None
        return record["result"]

    def put(self, key: str, result: dict) -> None:
        try:
            self._write(key, {"saved_at": _now().isoformat(), "result": result})
        except Exception:
            logger.warning("Cache write failed for %s", key, exc_info=True)


# --------------------------------------------------------------------------------------
# Request log (Firestore)
# --------------------------------------------------------------------------------------
class RequestLog:
    """One record per request. Holds no personal data: no IP addresses and no drawn
    shapes, only the request settings and the outcome."""

    def __init__(self, collection: str | None = None):
        self.collection_name = collection
        self._memory: list[dict] = []
        self._collection = None
        if collection:
            from google.cloud import firestore   # only needed when Firestore is configured
            self._collection = firestore.Client().collection(collection)

    @classmethod
    def from_env(cls) -> "RequestLog":
        return cls(collection=os.environ.get("FIRESTORE_COLLECTION") or None)

    @property
    def backend(self) -> str:
        return f"firestore:{self.collection_name}" if self._collection else "memory"

    def record(self, entry: dict) -> None:
        entry = {"timestamp": _now().isoformat(), **entry}
        try:
            if self._collection is None:
                self._memory.append(entry)
            else:
                self._collection.add({**entry, "expire_at": _now() + timedelta(days=30)})
        except Exception:
            logger.warning("Request log write failed", exc_info=True)

    def recent(self, limit: int = 20) -> list[dict]:
        if self._collection is None:
            return list(reversed(self._memory))[:limit]
        from google.cloud import firestore
        docs = (self._collection.order_by("timestamp", direction=firestore.Query.DESCENDING)
                .limit(limit).stream())
        return [{k: v for k, v in d.to_dict().items() if k != "expire_at"} for d in docs]
