from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch
import threading

import pytest

from app.core.config import Settings
from app.core.publication_recovery import main, recover_once, run_loop


@contextmanager
def lease():
    session = Mock()
    session.sql.return_value.collect.return_value = [{"ROLE_NAME": "APPROVED"}]
    yield SimpleNamespace(session=session, settings=Settings())


@pytest.mark.parametrize("kwargs", [
    {"project_ids": []}, {"project_ids": [" "]}, {"project_ids": ["p"] * 21},
    {"expected_role": ""}, {"max_jobs": 0}, {"max_jobs": 21},
])
def test_invalid_scope_fails_before_connecting(kwargs):
    connect = Mock()
    scope = {"expected_role": "APPROVED", "project_ids": ["p"], **kwargs}
    with pytest.raises(ValueError):
        recover_once(connect, **scope)
    connect.assert_not_called()


def test_other_project_runs_after_one_project_fails():
    with patch("app.core.publication_recovery.ProjectService") as factory:
        factory.return_value.process_postsave_jobs.side_effect = [RuntimeError("private payload"), 1]
        with pytest.raises(RuntimeError, match="1 project cycles failed; 1 jobs completed"):
            recover_once(lease, expected_role="APPROVED", project_ids=["bad", "good"])
        assert [call.kwargs["project_id"] for call in factory.return_value.process_postsave_jobs.call_args_list] == ["bad", "good"]


def test_restart_recovers_immutable_outbox_without_request_or_browser():
    # Use the real ProjectService constructor/processor. Only persistence and
    # external projection writes are replaced; callback never executes.
    payload = {"snapshot": {"snapshot_id": "published", "raw_mapping_sql": "SELECT 'a  b'"}, "version_id": "7"}
    with patch("app.core.project_service.AsyncJobService") as queue, patch(
        "app.core.project_service.ProjectService._run_publish_projections"
    ) as project:
        queue.return_value.claim_next.side_effect = [
            {"JOB_ID": "j", "LEASE_OWNER": "recovery:attempt", "JOB_TYPE": "sttm_publish_projection",
             "PROJECT_ID": "p", "STTM_ID": "s", "PAYLOAD": payload}, None, None,
        ]
        assert recover_once(lease, expected_role="APPROVED", project_ids=["p"]) == 1
        assert recover_once(lease, expected_role="APPROVED", project_ids=["p"]) == 0
        project.assert_called_once()
        assert project.call_args.kwargs["projection_payload"] == payload
        queue.return_value.mark_complete.assert_called_once_with("j", worker_id="recovery:attempt")
        assert queue.return_value.renew.call_count == 2


def test_loop_retries_transient_failure_and_stops():
    stop = Mock(spec=threading.Event)
    stop.is_set.side_effect = [False, False, True]
    with patch("app.core.publication_recovery.recover_once", side_effect=[RuntimeError(), 1]) as recover:
        run_loop(lease, expected_role="APPROVED", project_ids=["p"], stop=stop)
    assert recover.call_count == 2
    assert stop.wait.call_count == 2


def test_all_project_polling_recovers_new_projects_without_global_claims():
    stop = Mock(spec=threading.Event)
    stop.is_set.side_effect = [False, True]
    with patch("app.core.publication_recovery.discover_due_projects", return_value=["new-project"]) as discover, patch(
        "app.core.publication_recovery.recover_once", return_value=1
    ) as recover:
        run_loop(lease, expected_role="APPROVED", project_ids=[], stop=stop, all_projects=True)
    discover.assert_called_once_with(lease, expected_role="APPROVED")
    assert recover.call_args.kwargs["project_ids"] == ["new-project"]


def test_role_mismatch_stops_loop_instead_of_retrying():
    with patch("app.core.publication_recovery.recover_once", side_effect=PermissionError()):
        with pytest.raises(PermissionError):
            run_loop(lease, expected_role="APPROVED", project_ids=["p"], stop=threading.Event())


def test_entrypoint_requires_explicit_enable_without_connection():
    with pytest.raises(SystemExit) as result:
        main(["--expected-role", "APPROVED", "--project-id", "p"])
    assert result.value.code == 2
