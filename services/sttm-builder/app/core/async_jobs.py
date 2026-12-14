"""Durable post-save job lifecycle storage."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from snowflake.snowpark import Session

from app.core.config import Settings
from app.core.performance import increment


class AsyncJobService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._session = session
        self._table = settings.qualify_metadata_object_name("TBL_WORKBENCH_ASYNC_JOBS")

    def enqueue(
        self,
        *,
        snapshot_id: str,
        sttm_id: str,
        project_id: str,
        job_type: str,
        payload: dict[str, Any],
    ) -> tuple[str, str]:
        idempotency_key = hashlib.sha256(
            f"{project_id}\x1f{sttm_id}\x1f{snapshot_id}\x1f{job_type}".encode("utf-8")
        ).hexdigest()
        job_id = f"job_{idempotency_key[:32]}"
        self._session.sql(
            f"""
            MERGE INTO {self._table} target
            USING (
                SELECT ? JOB_ID, ? IDEMPOTENCY_KEY, ? SNAPSHOT_ID, ? STTM_ID,
                       ? PROJECT_ID, ? JOB_TYPE, PARSE_JSON(?) PAYLOAD
            ) source
            ON target.IDEMPOTENCY_KEY = source.IDEMPOTENCY_KEY
            WHEN NOT MATCHED THEN INSERT (
                JOB_ID, IDEMPOTENCY_KEY, SNAPSHOT_ID, STTM_ID, PROJECT_ID,
                JOB_TYPE, PAYLOAD, STATUS
            ) VALUES (
                source.JOB_ID, source.IDEMPOTENCY_KEY, source.SNAPSHOT_ID,
                source.STTM_ID, source.PROJECT_ID, source.JOB_TYPE,
                source.PAYLOAD, 'queued'
            )
            """,
            params=[
                job_id,
                idempotency_key,
                snapshot_id,
                sttm_id,
                project_id,
                job_type,
                json.dumps(payload, default=str),
            ],
        ).collect()
        rows = self._session.sql(
            f"SELECT JOB_ID, STATUS FROM {self._table} WHERE IDEMPOTENCY_KEY = ? LIMIT 1",
            params=[idempotency_key],
        ).collect()
        data = rows[0].as_dict() if hasattr(rows[0], "as_dict") else dict(rows[0])
        increment("autosave.async_job.enqueued", job_type=job_type)
        return str(data.get("JOB_ID")), str(data.get("STATUS") or "queued")

    def mark_failed(
        self,
        job_id: str,
        error: dict[str, Any],
        *,
        worker_id: str,
    ) -> None:
        rows = self._session.sql(
            f"""
            UPDATE {self._table}
            SET STATUS = IFF(ATTEMPT_COUNT >= 5, 'failed', 'queued'),
                LEASE_OWNER = NULL,
                LEASE_EXPIRES_AT = NULL,
                NEXT_ATTEMPT_AT = DATEADD('second', POWER(2, LEAST(ATTEMPT_COUNT, 8)), CURRENT_TIMESTAMP()),
                ERROR_DETAILS = PARSE_JSON(?),
                UPDATED_AT = CURRENT_TIMESTAMP()
            WHERE JOB_ID = ? AND LEASE_OWNER = ? AND STATUS = 'running'
              AND LEASE_EXPIRES_AT > CURRENT_TIMESTAMP()
            """,
            params=[json.dumps(error, default=str), job_id, worker_id],
        ).collect()
        if not self._changed(rows):
            raise RuntimeError("Cannot fail a post-save job without its active lease.")
        increment("autosave.async_job.failed")

    def claim_next(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 120,
        snapshot_id: str | None = None,
        sttm_id: str | None = None,
        project_id: str | None = None,
        job_types: tuple[str, ...] | None = None,
    ) -> dict[str, Any] | None:
        lease_owner = f"{worker_id}:{uuid.uuid4().hex}"
        snapshot_filter = ""
        params: list[Any] = []
        if snapshot_id:
            snapshot_filter = "AND SNAPSHOT_ID = ?"
            params.append(snapshot_id)
        if sttm_id:
            snapshot_filter += " AND TO_VARCHAR(STTM_ID) = ?"
            params.append(sttm_id)
        if project_id:
            snapshot_filter += " AND PROJECT_ID = ?"
            params.append(project_id)
        if job_types is not None:
            allowed = {"sttm_publish_projection", "sttm_post_save_projection"}
            if not job_types or not set(job_types) <= allowed:
                raise ValueError("Unsupported projection job types")
            snapshot_filter += " AND JOB_TYPE IN (" + ",".join("?" for _ in job_types) + ")"
            params.extend(job_types)
        # A crashed final attempt has no worker left to move it to failed.
        self._session.sql(
            f"""
            UPDATE {self._table}
            SET STATUS = 'failed', LEASE_OWNER = NULL, LEASE_EXPIRES_AT = NULL,
                ERROR_DETAILS = OBJECT_CONSTRUCT(
                    'category', 'attempts_exhausted',
                    'message', 'Projection attempts exhausted; inspect before retrying.'),
                UPDATED_AT = CURRENT_TIMESTAMP()
            WHERE ATTEMPT_COUNT >= 5
              AND ((STATUS = 'running' AND LEASE_EXPIRES_AT <= CURRENT_TIMESTAMP())
                   OR (STATUS = 'queued' AND
                       (LEASE_EXPIRES_AT IS NULL OR LEASE_EXPIRES_AT <= CURRENT_TIMESTAMP())))
              {snapshot_filter}
            """,
            params=params,
        ).collect()
        rows = self._session.sql(
            f"""
            SELECT JOB_ID
            FROM {self._table}
            WHERE ((STATUS = 'queued' AND NEXT_ATTEMPT_AT <= CURRENT_TIMESTAMP()
                    AND (LEASE_EXPIRES_AT IS NULL OR LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()))
                   OR (STATUS = 'running' AND LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()))
              AND ATTEMPT_COUNT < 5
              {snapshot_filter}
            ORDER BY IFF(STATUS = 'running', LEASE_EXPIRES_AT, NEXT_ATTEMPT_AT), CREATED_AT, JOB_ID
            LIMIT 1
            """,
            params=params,
        ).collect()
        if not rows:
            return None
        row = rows[0].as_dict() if hasattr(rows[0], "as_dict") else dict(rows[0])
        job_id = str(row.get("JOB_ID"))
        claimed = self._session.sql(
            f"""
            UPDATE {self._table}
            SET STATUS = 'running', LEASE_OWNER = ?,
                LEASE_EXPIRES_AT = DATEADD('second', ?, CURRENT_TIMESTAMP()),
                ATTEMPT_COUNT = ATTEMPT_COUNT + 1,
                UPDATED_AT = CURRENT_TIMESTAMP()
            WHERE JOB_ID = ?
              AND ATTEMPT_COUNT < 5
              AND ((STATUS = 'queued' AND NEXT_ATTEMPT_AT <= CURRENT_TIMESTAMP()
                    AND (LEASE_EXPIRES_AT IS NULL OR LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()))
                   OR (STATUS = 'running' AND LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()))
            """,
            params=[lease_owner, max(1, lease_seconds), job_id],
        ).collect()
        if not self._changed(claimed):
            return None
        details = self._session.sql(
            f"SELECT * FROM {self._table} WHERE JOB_ID = ? AND LEASE_OWNER = ? LIMIT 1",
            params=[job_id, lease_owner],
        ).collect()
        if not details:
            return None
        increment("autosave.async_job.claimed")
        data = details[0].as_dict() if hasattr(details[0], "as_dict") else dict(details[0])
        return data if data.get("LEASE_OWNER") == lease_owner else None

    @staticmethod
    def _changed(rows: list[Any]) -> bool:
        if not rows:
            return False
        result = rows[0].as_dict() if hasattr(rows[0], "as_dict") else dict(rows[0])
        return any(int(value) > 0 for value in result.values() if isinstance(value, (int, float)))

    def renew(self, job_id: str, *, worker_id: str, lease_seconds: int = 900) -> None:
        rows = self._session.sql(
            f"UPDATE {self._table} SET LEASE_EXPIRES_AT = DATEADD('second', ?, CURRENT_TIMESTAMP()), "
            "UPDATED_AT = CURRENT_TIMESTAMP() WHERE JOB_ID = ? AND LEASE_OWNER = ? "
            "AND STATUS = 'running' AND LEASE_EXPIRES_AT > CURRENT_TIMESTAMP()",
            params=[max(1, lease_seconds), job_id, worker_id],
        ).collect()
        if not self._changed(rows):
            raise RuntimeError("Post-save job lease expired or was replaced; projection stopped.")

    def mark_complete(self, job_id: str, *, worker_id: str) -> None:
        rows = self._session.sql(
            f"""
            UPDATE {self._table}
            SET STATUS = 'completed', COMPLETED_AT = CURRENT_TIMESTAMP(),
                UPDATED_AT = CURRENT_TIMESTAMP(), LEASE_EXPIRES_AT = NULL,
                LEASE_OWNER = NULL
            WHERE JOB_ID = ? AND LEASE_OWNER = ? AND STATUS = 'running'
              AND LEASE_EXPIRES_AT > CURRENT_TIMESTAMP()
            """,
            params=[job_id, worker_id],
        ).collect()
        if not self._changed(rows):
            raise RuntimeError("Cannot complete a post-save job without its active lease.")
        increment("autosave.async_job.completed")

    def incomplete_count(self, *, snapshot_id: str) -> int:
        rows = self._session.sql(
            f"""
            SELECT COUNT(*) AS INCOMPLETE_COUNT
            FROM {self._table}
            WHERE SNAPSHOT_ID = ? AND STATUS <> 'completed'
            """,
            params=[snapshot_id],
        ).collect()
        if not rows:
            return 0
        row = rows[0].as_dict() if hasattr(rows[0], "as_dict") else dict(rows[0])
        return int(row.get("INCOMPLETE_COUNT") or 0)

    def for_snapshot(self, *, snapshot_id: str, job_type: str) -> dict[str, Any] | None:
        rows = self._session.sql(
            f"SELECT JOB_ID, STATUS FROM {self._table} WHERE SNAPSHOT_ID = ? AND JOB_TYPE = ? LIMIT 1",
            params=[snapshot_id, job_type],
        ).collect()
        if not rows:
            return None
        return rows[0].as_dict() if hasattr(rows[0], "as_dict") else dict(rows[0])

    def status(self, *, job_id: str, sttm_id: str) -> dict[str, Any] | None:
        rows = self._session.sql(
            f"""
            SELECT JOB_ID, SNAPSHOT_ID, STTM_ID, PROJECT_ID, JOB_TYPE, STATUS,
                   ATTEMPT_COUNT, ERROR_DETAILS, CREATED_AT, UPDATED_AT, COMPLETED_AT
            FROM {self._table}
            WHERE JOB_ID = ? AND TO_VARCHAR(STTM_ID) = ?
            LIMIT 1
            """,
            params=[job_id, sttm_id],
        ).collect()
        if not rows:
            return None
        return rows[0].as_dict() if hasattr(rows[0], "as_dict") else dict(rows[0])
