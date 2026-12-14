from __future__ import annotations

import json
from types import SimpleNamespace

from app.core.async_jobs import AsyncJobService


class _Row:
    def __init__(self, **values):
        self._values = values

    def as_dict(self):
        return self._values


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def collect(self):
        return self._rows


class _Session:
    def __init__(self):
        self.calls = []

    def sql(self, statement, params=None):
        self.calls.append((statement, params or []))
        if "SELECT JOB_ID, SNAPSHOT_ID" in statement:
            return _Query(
                [
                    _Row(
                        JOB_ID="job_existing",
                        SNAPSHOT_ID="snapshot_1",
                        STTM_ID="sttm_1",
                        STATUS="completed",
                    )
                ]
            )
        if "SELECT JOB_ID, STATUS" in statement:
            return _Query([_Row(JOB_ID="job_existing", STATUS="queued")])
        if "SELECT JOB_ID\n" in statement:
            return _Query([_Row(JOB_ID="job_existing")])
        if "SELECT *" in statement:
            return _Query(
                [
                    _Row(
                        JOB_ID="job_existing",
                        LEASE_OWNER=params[1],
                        JOB_TYPE="sttm_post_save_projection",
                    )
                ]
            )
        return _Query([_Row(number_of_rows_updated=1)])


def _service():
    session = _Session()
    settings = SimpleNamespace(
        qualify_metadata_object_name=lambda name: f"DB.SCHEMA.{name}"
    )
    return AsyncJobService(session, settings), session


def test_recovery_scope_covers_candidate_and_exhausted_attempts():
    service, session = _service()
    service.claim_next(worker_id="recovery", project_id="approved", job_types=("sttm_publish_projection",))
    for sql, params in session.calls[:2]:
        assert "PROJECT_ID = ?" in sql
        assert "JOB_TYPE IN (?)" in sql
        assert params == ["approved", "sttm_publish_projection"]
    assert "ORDER BY IFF(STATUS = 'running', LEASE_EXPIRES_AT, NEXT_ATTEMPT_AT), CREATED_AT, JOB_ID" in session.calls[1][0]


def test_recovery_worker_uses_explicit_role_and_project_scope():
    from contextlib import contextmanager
    from unittest.mock import Mock, patch
    from app.core.publication_recovery import recover_once
    import pytest
    from app.core.config import Settings
    client = SimpleNamespace(session=Mock(), settings=Settings())
    client.session.sql.return_value.collect.return_value = [{"ROLE_NAME": "APPROVED"}]
    @contextmanager
    def lease():
        yield client
    with patch("app.core.publication_recovery.ProjectService") as factory:
        factory.return_value.process_postsave_jobs.return_value = 1
        assert recover_once(lease, expected_role="APPROVED", project_ids=["p"]) == 1
        assert factory.return_value.process_postsave_jobs.call_args.kwargs["project_id"] == "p"
        assert factory.return_value.process_postsave_jobs.call_args.kwargs["job_types"] == ("sttm_publish_projection",)
        with pytest.raises(PermissionError):
            recover_once(lease, expected_role="OTHER", project_ids=["p"])
        assert factory.call_count == 1
        from app.core.conversation_memory import ConversationMemoryService
        assert isinstance(factory.call_args.kwargs["memory_service"], ConversationMemoryService)


def test_enqueue_binds_json_and_is_idempotency_keyed():
    service, session = _service()

    job_id, status = service.enqueue(
        snapshot_id="snapshot_1",
        sttm_id="sttm_1",
        project_id="project_1",
        job_type="sttm_post_save_projection",
        payload={"message": "safe — unicode \\u2013 text"},
    )

    merge_sql, params = session.calls[0]
    assert "PARSE_JSON(?)" in merge_sql
    assert "safe — unicode" not in merge_sql
    assert json.loads(params[-1])["message"] == "safe — unicode \\u2013 text"
    assert job_id == "job_existing"
    assert status == "queued"


def test_claim_can_be_narrowed_to_the_published_snapshot():
    service, session = _service()

    job = service.claim_next(
        worker_id="worker_1",
        snapshot_id="snapshot_1",
    )

    recovery_sql, recovery_params = session.calls[0]
    assert "ATTEMPT_COUNT >= 5" in recovery_sql
    assert "SET STATUS = 'failed'" in recovery_sql
    assert recovery_params == ["snapshot_1"]
    select_sql, params = session.calls[1]
    assert "AND SNAPSHOT_ID = ?" in select_sql
    assert params == ["snapshot_1"]
    assert job["JOB_ID"] == "job_existing"
    assert job["LEASE_OWNER"].startswith("worker_1:")
    assert "STATUS = 'running' AND LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()" in select_sql
    update_sql, update_params = session.calls[2]
    assert "AND ATTEMPT_COUNT < 5" in select_sql
    assert "AND ATTEMPT_COUNT < 5" in update_sql
    assert "STATUS = 'running' AND LEASE_EXPIRES_AT < CURRENT_TIMESTAMP()" in update_sql
    assert update_params[0] == job["LEASE_OWNER"]


def test_claims_from_same_worker_have_distinct_fencing_identity():
    service, session = _service()
    first = service.claim_next(worker_id="worker_1")
    second = service.claim_next(worker_id="worker_1")
    assert first["LEASE_OWNER"] != second["LEASE_OWNER"]
    service.mark_complete(first["JOB_ID"], worker_id=first["LEASE_OWNER"])
    assert session.calls[-1][1] == [first["JOB_ID"], first["LEASE_OWNER"]]


def test_claim_loser_cannot_take_another_attempt_lease():
    service, session = _service()
    original_sql = session.sql
    def sql(statement, params=None):
        if "SELECT *" in statement:
            return _Query([_Row(JOB_ID="job_existing", LEASE_OWNER="another-attempt")])
        return original_sql(statement, params)
    session.sql = sql
    assert service.claim_next(worker_id="worker_1") is None


def test_projection_completion_uses_claim_token_not_static_worker_name():
    from app.core.project_service import ProjectService
    from unittest.mock import Mock
    service = ProjectService.__new__(ProjectService)
    service._async_jobs = Mock()
    service._async_jobs.claim_next.side_effect = [{"JOB_ID": "job", "LEASE_OWNER": "worker:attempt",
        "JOB_TYPE": "sttm_post_save_projection", "PAYLOAD": {}, "PROJECT_ID": "p", "STTM_ID": "s"}, None]
    service._run_postsave_projections = Mock()
    assert service.process_postsave_jobs(worker_id="worker") == 1
    service._async_jobs.mark_complete.assert_called_once_with("job", worker_id="worker:attempt")


def test_failed_required_fir_write_leaves_job_retryable_not_completed():
    from app.core.project_service import ProjectService
    from unittest.mock import Mock
    service = ProjectService.__new__(ProjectService)
    service._async_jobs = Mock()
    service._async_jobs.claim_next.side_effect = [{"JOB_ID": "job", "LEASE_OWNER": "worker:attempt",
        "JOB_TYPE": "sttm_post_save_projection", "PAYLOAD": {}, "PROJECT_ID": "p", "STTM_ID": "s"}, None]
    service._run_postsave_projections = Mock(side_effect=RuntimeError("required writer failed"))
    assert service.process_postsave_jobs(worker_id="worker") == 0
    service._async_jobs.mark_complete.assert_not_called()
    assert service._async_jobs.mark_failed.call_args.kwargs["worker_id"] == "worker:attempt"


def test_strict_fir_writer_propagates_capture_failure():
    import pytest
    from app.core.project_service import ProjectService
    from unittest.mock import Mock
    service = ProjectService.__new__(ProjectService)
    service._memory = Mock()
    service._memory.record_fir_event.side_effect = RuntimeError("capture failed")
    with pytest.raises(RuntimeError, match="capture failed"):
        service._record_fir(event_type="mapping.corrected", user_id="u", session_id=None, request_id="event",
            page="mapping", surface="MAPPING", entity_type="mapping", entity_ids=["m"], payload={}, strict=True)


def test_status_is_scoped_to_sttm_and_uses_bound_parameters():
    service, session = _service()

    job = service.status(job_id="job_existing", sttm_id="sttm_1")

    query, params = session.calls[0]
    assert "TO_VARCHAR(STTM_ID) = ?" in query
    assert params == ["job_existing", "sttm_1"]
    assert job and job["STATUS"] == "completed"


def test_recovery_claim_is_mapping_scoped():
    service, session = _service()
    service.claim_next(worker_id="recovery", sttm_id="42")
    assert "TO_VARCHAR(STTM_ID) = ?" in session.calls[0][0]
    assert session.calls[0][1] == ["42"]


def test_expired_or_stolen_lease_cannot_renew_or_complete():
    import pytest
    service, session = _service()
    session.sql = lambda *args, **kwargs: _Query([_Row(number_of_rows_updated=0)])
    with pytest.raises(RuntimeError, match="lease expired"):
        service.renew("job", worker_id="old:attempt")
    with pytest.raises(RuntimeError, match="active lease"):
        service.mark_complete("job", worker_id="old:attempt")
    with pytest.raises(RuntimeError, match="active lease"):
        service.mark_failed("job", {"message": "late failure"}, worker_id="old:attempt")


def test_zero_row_claim_does_not_read_or_execute_job():
    service, session = _service()
    original_sql = session.sql
    def sql(statement, params=None):
        if "SET STATUS = 'running'" in statement:
            session.calls.append((statement, params))
            return _Query([_Row(number_of_rows_updated=0)])
        return original_sql(statement, params)
    session.sql = sql
    assert service.claim_next(worker_id="worker") is None
    assert not any("SELECT *" in statement for statement, _ in session.calls)
