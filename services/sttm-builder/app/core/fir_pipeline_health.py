"""Health of the offline FIR pipeline: stale streams and suspended tasks.

Every failure mode seen so far was silent in the product: streams went stale,
tasks suspended themselves after repeated errors, and recommendations simply
stopped refreshing. This check makes that state visible in one call.
"""
from __future__ import annotations

from typing import Any

from snowflake.snowpark import Session

from app.core.config import Settings


def _rows(session: Session, statement: str) -> list[dict[str, Any]]:
    return [
        row.as_dict() if hasattr(row, "as_dict") else dict(row)
        for row in session.sql(statement).collect()
    ]


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() == "true"


def fir_pipeline_health(session: Session, settings: Settings) -> dict[str, Any]:
    namespace = settings.qualify_metadata_object_name("TBL_AGENT_FIR_360").rsplit(".", 1)[0]
    unavailable: list[str] = []

    def inspect(section: str, sql: str, *, empty_is_unknown: bool = True) -> list[dict[str, Any]]:
        try:
            result = _rows(session, sql)
            if not result and empty_is_unknown:
                unavailable.append(section)
            return result
        except Exception:
            unavailable.append(section)
            return []

    streams = inspect("streams", f"SHOW STREAMS LIKE 'STM_FIR%' IN SCHEMA {namespace}")
    tasks = inspect("tasks", f"SHOW TASKS LIKE 'TSK_FIR%' IN SCHEMA {namespace}")
    items = settings.qualify_metadata_object_name(settings.snowflake_fir_learning_work_items_table)
    queue = inspect("work_items", f"""
        SELECT
            COUNT_IF(STATUS = 'pending') AS PENDING_COUNT,
            COUNT_IF(STATUS = 'pending' AND COALESCE(ATTEMPT_COUNT, 0) = 0) AS NEVER_ATTEMPTED_COUNT,
            COUNT_IF(STATUS = 'running') AS RUNNING_COUNT,
            COUNT_IF(STATUS = 'dead_letter') AS DEAD_LETTER_COUNT,
            COUNT_IF(STATUS = 'running' AND LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()) AS EXPIRED_LEASE_COUNT,
            MAX(IFF(STATUS = 'pending', DATEDIFF('second', CREATED_AT, CURRENT_TIMESTAMP()), NULL)) AS OLDEST_PENDING_SECONDS,
            COUNT_IF(STATUS = 'completed' AND COMPLETED_AT >= DATEADD('hour', -24, CURRENT_TIMESTAMP())) AS COMPLETED_LAST_24H,
            MAX(COMPLETED_AT) AS LAST_COMPLETED_AT
        FROM {items}
    """)
    counts = queue[0] if queue else {}
    dead_letter_causes = inspect("dead_letter_causes", f"""
        SELECT WORK_ITEM_TYPE, COALESCE(ERROR:category::STRING, 'unknown') AS CATEGORY,
               COUNT(*) AS ITEM_COUNT, MIN(CREATED_AT) AS OLDEST_CREATED_AT,
               MAX(UPDATED_AT) AS LAST_FAILED_AT
        FROM {items} WHERE STATUS = 'dead_letter'
        GROUP BY WORK_ITEM_TYPE, COALESCE(ERROR:category::STRING, 'unknown')
        ORDER BY ITEM_COUNT DESC, WORK_ITEM_TYPE, CATEGORY
    """, empty_is_unknown=False)
    projection_table = settings.qualify_metadata_object_name("TBL_WORKBENCH_ASYNC_JOBS")
    projection_rows = inspect("mapping_projections", f"""
        SELECT JOB_TYPE, COUNT(*) AS CAPTURED_COUNT,
               COUNT_IF(STATUS = 'queued') AS QUEUED_COUNT,
               COUNT_IF(STATUS = 'running') AS RUNNING_COUNT,
               COUNT_IF(STATUS = 'failed') AS FAILED_COUNT,
               COUNT_IF(STATUS = 'completed') AS COMPLETED_COUNT,
               COUNT_IF(STATUS = 'running' AND LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()) AS EXPIRED_LEASE_COUNT,
               MAX(IFF(STATUS = 'queued', DATEDIFF('second', CREATED_AT, CURRENT_TIMESTAMP()), NULL)) AS OLDEST_QUEUED_SECONDS,
               MAX(COMPLETED_AT) AS LAST_COMPLETED_AT
        FROM {projection_table}
        WHERE JOB_TYPE IN ('sttm_post_save_projection', 'sttm_publish_projection')
        GROUP BY JOB_TYPE ORDER BY JOB_TYPE
    """, empty_is_unknown=False)
    stale_streams = sorted(
        str(item.get("name")) for item in streams if _truthy(item.get("stale"))
    )
    suspended_tasks = [
        {
            "name": str(item.get("name")),
            "reason": str(item.get("last_suspended_reason") or ""),
            "suspended_at": str(item.get("last_suspended_on") or ""),
        }
        for item in sorted(tasks, key=lambda value: str(value.get("name")))
        if str(item.get("state") or "").lower() == "suspended"
    ]
    stalled_queue = bool(counts.get("PENDING_COUNT") and not counts.get("RUNNING_COUNT")
                         and int(counts.get("OLDEST_PENDING_SECONDS") or 0) >= 1800)
    core_tasks = {"TSK_FIR_CAPTURE", "TSK_FIR_ENRICH_CONTEXT", "TSK_FIR_PROCESS_BATCH",
                  "TSK_FIR_PROMOTE_INDEX", "TSK_FIR_LEARNING_QUEUE"}
    missing_core = sorted(core_tasks - {str(item.get("name")) for item in tasks})
    suspended_core = [item for item in suspended_tasks if item["name"] in core_tasks]
    failed_suspensions = [item for item in suspended_tasks if "FAIL" in item["reason"].upper()]
    known_failure = bool(stalled_queue or stale_streams or (tasks and missing_core) or suspended_core or failed_suspensions or counts.get("DEAD_LETTER_COUNT")
                         or counts.get("EXPIRED_LEASE_COUNT") or any(
                             row.get("FAILED_COUNT") or row.get("EXPIRED_LEASE_COUNT") for row in projection_rows))
    return {
        "healthy": False if known_failure else None if unavailable else True,
        "visibility": "unknown" if unavailable else "available",
        "unavailable_checks": unavailable,
        "queue": counts,
        "queue_stalled": stalled_queue,
        "dead_letter_causes": dead_letter_causes,
        "mapping_projections": projection_rows,
        "stream_count": len(streams),
        "stale_streams": stale_streams,
        "task_count": len(tasks),
        "suspended_tasks": suspended_tasks,
        "missing_or_invisible_core_tasks": missing_core,
        "suspended_core_tasks": suspended_core,
    }
