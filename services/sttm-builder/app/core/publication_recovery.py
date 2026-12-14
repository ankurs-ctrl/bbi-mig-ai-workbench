"""Explicit owner-authorized outbox recovery, never an interactive auth fallback.

Run this module as a separate SPCS process only after role/project approval.
No caller tokens are retained and the web application never starts this worker.
"""
from __future__ import annotations

import argparse
import logging
import signal
import threading
from contextlib import contextmanager
from types import SimpleNamespace

from app.core.conversation_memory import ConversationMemoryService
from app.core.project_service import ProjectService

logger = logging.getLogger(__name__)


def validate_scope(expected_role: str, project_ids: list[str], max_jobs: int) -> None:
    if not expected_role.strip() or expected_role != expected_role.strip():
        raise ValueError("An explicit approved role is required")
    if not project_ids or len(project_ids) > 20 or any(
        not isinstance(item, str) or not item.strip() or item != item.strip() for item in project_ids
    ):
        raise ValueError("An explicit allowlist of 1-20 project IDs is required")
    if not 1 <= max_jobs <= 20:
        raise ValueError("Recovery is bounded to 1-20 jobs per project per cycle")


def recover_once(session_lease, *, expected_role: str, project_ids: list[str], max_jobs: int = 4) -> int:
    validate_scope(expected_role, project_ids, max_jobs)
    processed = 0
    failures = 0
    for project_id in dict.fromkeys(project_ids):
        try:
            with session_lease() as client:
                actual = client.session.sql("SELECT CURRENT_ROLE() AS ROLE_NAME").collect()[0]["ROLE_NAME"]
                if str(actual) != expected_role:
                    raise PermissionError("Recovery role does not match the approved role")
                service = ProjectService(
                    session=client.session, settings=client.settings,
                    memory_service=ConversationMemoryService(client.session, client.settings),
                )
                processed += service.process_postsave_jobs(
                    worker_id="publication-recovery", project_id=project_id,
                    job_types=("sttm_publish_projection",), max_jobs=max_jobs,
                )
        except PermissionError:
            raise
        except Exception as exc:
            failures += 1
            logger.error("Publication recovery project failed (%s)", type(exc).__name__)
    if failures:
        raise RuntimeError(f"Publication recovery incomplete: {failures} project cycles failed; {processed} jobs completed")
    return processed


def discover_due_projects(session_lease, *, expected_role: str) -> list[str]:
    """Bound discovery to durable due publication work, including newly created projects."""
    with session_lease() as client:
        actual = client.session.sql("SELECT CURRENT_ROLE() AS ROLE_NAME").collect()[0]["ROLE_NAME"]
        if str(actual) != expected_role:
            raise PermissionError("Recovery role does not match the approved role")
        table = client.settings.qualify_metadata_object_name("TBL_WORKBENCH_ASYNC_JOBS")
        rows = client.session.sql(f"""
            SELECT PROJECT_ID FROM {table}
            WHERE JOB_TYPE = 'sttm_publish_projection' AND PROJECT_ID IS NOT NULL
              AND ((STATUS = 'queued' AND NEXT_ATTEMPT_AT <= CURRENT_TIMESTAMP())
                OR (STATUS = 'running' AND LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()))
            GROUP BY PROJECT_ID ORDER BY MIN(CREATED_AT) LIMIT 20
        """).collect()
        return [str(row["PROJECT_ID"]) for row in rows]


def run_loop(session_lease, *, expected_role: str, project_ids: list[str], stop: threading.Event,
             interval_seconds: int = 30, max_jobs: int = 4, all_projects: bool = False) -> None:
    validate_scope(expected_role, project_ids or (["discovery"] if all_projects else []), max_jobs)
    if not 5 <= interval_seconds <= 300:
        raise ValueError("Recovery polling interval must be 5-300 seconds")
    while not stop.is_set():
        try:
            due_projects = discover_due_projects(session_lease, expected_role=expected_role) if all_projects else project_ids
            processed = recover_once(session_lease, expected_role=expected_role, project_ids=due_projects, max_jobs=max_jobs) if due_projects else 0
            logger.info("Publication recovery cycle completed: projects=%d jobs=%d", len(due_projects), processed)
        except PermissionError:
            raise
        except Exception as exc:
            logger.error("Publication recovery cycle failed (%s)", type(exc).__name__)
        stop.wait(interval_seconds)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable-owner-recovery", action="store_true", required=True)
    parser.add_argument("--expected-role", required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project-id", action="append")
    scope.add_argument("--all-projects", action="store_true")
    parser.add_argument("--interval-seconds", type=int, default=30)
    parser.add_argument("--max-jobs", type=int, default=4)
    args = parser.parse_args(argv)
    validate_scope(args.expected_role, args.project_id or ["discovery"], args.max_jobs)
    logging.basicConfig(level=logging.INFO)
    from snowflake.snowpark import Session
    from app.core.config import get_settings
    from app.core.snowflake import get_service_token
    settings = get_settings()
    stop = threading.Event()
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signal_number, lambda *_: stop.set())

    @contextmanager
    def lease():
        # Read a fresh container token each cycle; never fall back to caller credentials.
        session = Session.builder.configs({
            "account": settings.snowflake_account, "authenticator": "oauth",
            "host": settings.resolved_snowflake_host,
            "token": get_service_token(), "role": args.expected_role,
            "warehouse": settings.snowflake_warehouse, "database": settings.snowflake_database,
            "schema": settings.snowflake_schema,
            "session_parameters": {"STATEMENT_TIMEOUT_IN_SECONDS": 300},
        }).create()
        try:
            yield SimpleNamespace(session=session, settings=settings)
        finally:
            session.close()

    run_loop(lease, expected_role=args.expected_role, project_ids=args.project_id,
             stop=stop, interval_seconds=args.interval_seconds, max_jobs=args.max_jobs,
             all_projects=args.all_projects)


if __name__ == "__main__":
    main()
