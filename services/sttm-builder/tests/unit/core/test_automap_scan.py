from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
import json
from threading import Event, Lock
import time

import pytest

from app.core import automap_scan as scan
from app.core.automap_shards import ContextRecord, MessageBudget, ScopeMismatchError, ShardRegistry, SnapshotScope


SCOPE = SnapshotScope("trusted-owner", "snapshot")
OUTPUT_BUDGET = MessageBudget(10000, 10000)


def encoded(value):
    return json.dumps(value, ensure_ascii=False)


def make_registry(count=5, builder=encoded, record_prefix="record-"):
    return ShardRegistry(scope=SCOPE,
                         records=[ContextRecord(scope=SCOPE, record_id=f"{record_prefix}{index:03d}",
                                                kind="source_column", body={"eligible": True, "exact": "x" * 500})
                                  for index in range(count)],
                         budget=MessageBudget(1100, 1400), message_builder=builder)


def directory(store):
    entries = []
    cursor = None
    while True:
        page = store.directory(scope=SCOPE, cursor=cursor).payload
        entries.extend(item["shard_id"] for item in page["entries"])
        cursor = page["next_cursor"]
        if cursor is None:
            return entries


@contextmanager
def admitted(request):
    # Explicit test fixture only, not a production admission implementation.
    request.check_active()
    yield True


def response_body(request):
    return {"generation": request.generation, "shard_id": request.shard_id,
            "targets": [{"target_id": target, "candidates": [
                {"record_id": request.record_ids[0], "role": "source",
                 "evidence_refs": [request.record_ids[0]]}]} for target in request.target_ids]}


def valid_backend(request):
    return encoded(response_body(request))


def run(store=None, **overrides):
    kwargs = dict(registry=store if store is not None else make_registry(), scope=SCOPE,
                  target_ids=["target-b", "target-a"], backend=valid_backend, admission=admitted,
                  max_workers=2, max_calls=100, total_seconds=5, output_budget=OUTPUT_BUDGET)
    kwargs.update(overrides)
    return scan.scan_registry(**kwargs)


def test_concurrent_overlap_cap_two_bounded_pending_and_exact_messages(monkeypatch):
    store = make_registry(12)
    shard_ids = directory(store)
    assert len(shard_ids) == 12
    entered = [Event(), Event()]
    release = Event()
    lock = Lock()
    active = 0
    peak = 0
    calls = []
    submitted = []
    real_executor = scan.ThreadPoolExecutor

    class ObservedExecutor(real_executor):
        def submit(self, fn, *args, **kwargs):
            submitted.append(args[0].shard_id)
            return super().submit(fn, *args, **kwargs)

    monkeypatch.setattr(scan, "ThreadPoolExecutor", ObservedExecutor)

    @contextmanager
    def admission(request):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            yield True
        finally:
            with lock:
                active -= 1

    def backend(request):
        with lock:
            index = len(calls)
            calls.append(request)
        assert request.scope == SCOPE
        assert request.message == store.read_shard(scope=SCOPE, shard_id=request.shard_id).text
        assert request.target_ids == ("target-a", "target-b")
        assert request.eligible_source_record_ids == request.record_ids
        assert 0 < request.remaining_seconds() <= 5
        if index < 2:
            entered[index].set()
            assert release.wait(3)
        return valid_backend(request)

    with ThreadPoolExecutor(max_workers=1) as coordinator:
        future = coordinator.submit(run, store, backend=backend, admission=admission)
        try:
            assert all(event.wait(2) for event in entered)
            assert len(submitted) == len(calls) == peak == 2
        finally:
            release.set()
        result = future.result(timeout=3)
    assert result.complete and result.reserved_calls == 12
    assert active == 0 and peak == 2
    assert [item.shard_id for item in result.shards] == shard_ids


def test_fixed_results_are_identical_across_completion_and_worker_order():
    store = make_registry(6)
    baseline = run(store, max_workers=1)
    first_id = directory(store)[0]
    second_finished = Event()
    completion_order = []

    def reverse_first_pair(request):
        if request.shard_id == first_id:
            assert second_finished.wait(2)
        else:
            second_finished.set()
        completion_order.append(request.shard_id)
        body = response_body(request)
        body["targets"].reverse()
        return encoded(body)

    parallel = run(store, backend=reverse_first_pair, max_workers=2)
    assert completion_order[0] != first_id
    assert baseline == parallel
    assert baseline == run(store, max_workers=8)
    with pytest.raises(FrozenInstanceError):
        parallel.shards[0].status = scan.ScanStatus.BACKEND_FAILED
    with pytest.raises(FrozenInstanceError):
        parallel.shards[0].targets[0].candidates[0].record_id = "forged"
    assert isinstance(parallel.shards, tuple)
    assert isinstance(parallel.shards[0].targets[0].candidates[0].evidence_refs, tuple)


@pytest.mark.parametrize("mutation", [
    lambda body: body.update(generation="stale"),
    lambda body: body.update(shard_id="foreign"),
    lambda body: body.update(owner_id="model-owner"),
    lambda body: body.update(scope={"owner_id": SCOPE.owner_id, "snapshot_id": SCOPE.snapshot_id}),
    lambda body: body.update(mappings={}),
    lambda body: body.update(targets={}),
    lambda body: body["targets"].pop(),
    lambda body: body["targets"].append(body["targets"][0]),
    lambda body: body["targets"][0].update(target_id="foreign-target"),
    lambda body: body["targets"][0].update(target_id=42),
    lambda body: body["targets"][0].update(candidates={}),
    lambda body: body["targets"][0]["candidates"].append(body["targets"][0]["candidates"][0]),
    lambda body: body["targets"][0]["candidates"][0].update(record_id="foreign-record"),
    lambda body: body["targets"][0]["candidates"][0].update(body={"forged": True}),
    lambda body: body["targets"][0]["candidates"][0].update(role="final_mapping"),
    lambda body: body["targets"][0]["candidates"][0].update(evidence_refs=[]),
    lambda body: body["targets"][0]["candidates"][0].update(evidence_refs="record-000"),
    lambda body: body["targets"][0]["candidates"][0].update(evidence_refs=["foreign-record"]),
    lambda body: body["targets"][0]["candidates"][0].update(evidence_refs=["record-000", "record-000"]),
])
def test_strict_response_identity_and_structured_contract(mutation):
    def backend(request):
        body = response_body(request)
        mutation(body)
        return encoded(body)

    result = run(make_registry(1), backend=backend)
    assert not result.complete
    assert result.shards[0].status == scan.ScanStatus.INVALID_RESPONSE
    assert result.shards[0].targets == ()
    assert result.shards[0].scope == SCOPE


@pytest.mark.parametrize("raw", ["not JSON", "[]", "null", "{}", "{\"targets\":NaN}",
                                 '{"shard_id":"a","shard_id":"b"}', 42, {"targets": []}])
def test_malformed_and_duplicate_json_fields_are_failed_not_no_match(raw):
    result = run(make_registry(1), backend=lambda request: raw)
    assert result.shards[0].status == scan.ScanStatus.INVALID_RESPONSE
    assert result.shards[0].targets == ()


def test_actual_other_shard_records_and_output_shard_are_rejected():
    store = make_registry(2)
    shard_ids = directory(store)
    foreign = store.read_shard(scope=SCOPE, shard_id=shard_ids[1]).payload["records"][0]["record_id"]
    for field in ("record_id", "evidence_refs", "shard_id"):
        def backend(request):
            body = response_body(request)
            if field == "shard_id":
                body[field] = shard_ids[1]
            else:
                body["targets"][0]["candidates"][0][field] = [foreign] if field == "evidence_refs" else foreign
            return encoded(body)
        result = run(store, max_calls=1, backend=backend)
        assert result.shards[0].status == scan.ScanStatus.INVALID_RESPONSE
        assert result.shards[1].status == scan.ScanStatus.CALL_BUDGET_EXHAUSTED


def test_hard_output_chars_and_utf8_bytes_not_truncation():
    store = make_registry(1, record_prefix="\u6f22-")
    captured = []

    def backend(request):
        raw = valid_backend(request)
        captured.append(raw)
        return raw

    assert run(store, backend=backend).complete
    raw = captured[0]
    chars, byte_count = len(raw), len(raw.encode("utf-8"))
    assert chars < byte_count
    assert run(store, output_budget=MessageBudget(chars, byte_count)).complete
    for budget in (MessageBudget(chars - 1, byte_count), MessageBudget(chars, byte_count - 1)):
        result = run(store, output_budget=budget)
        assert result.shards[0].status == scan.ScanStatus.OUTPUT_BUDGET_EXCEEDED
        assert result.shards[0].targets == ()


def test_aggregate_budget_no_retries_and_deterministic_exhausted_coverage():
    calls = []

    def backend(request):
        calls.append(request.shard_id)
        raise RuntimeError("secret body must not appear in outcome")

    store = make_registry(7)
    result = run(store, max_calls=2, max_workers=4, backend=backend)
    assert len(calls) == result.reserved_calls == 2
    assert [item.status for item in result.shards] == [scan.ScanStatus.BACKEND_FAILED] * 2 + [
        scan.ScanStatus.CALL_BUDGET_EXHAUSTED] * 5
    assert not result.complete and all(item.targets == () for item in result.shards)
    assert "secret body" not in repr(result)
    assert [item.error_code for item in result.shards[:2]] == ["RuntimeError"] * 2
    assert run(store, max_calls=0).reserved_calls == 0


@pytest.mark.parametrize("admission", [None, False, 1])
def test_missing_admission_fails_closed_before_backend(admission):
    with pytest.raises(TypeError):
        run(admission=admission, backend=lambda request: pytest.fail("must not call"))


@pytest.mark.parametrize("grant", [None, False, 1, "True"])
def test_admission_requires_explicit_true_permit(grant):
    @contextmanager
    def denied(request):
        yield grant

    result = run(make_registry(3), admission=denied, max_calls=1,
                 backend=lambda request: pytest.fail("must not call"))
    assert result.shards[0].status == scan.ScanStatus.ADMISSION_FAILED
    assert result.reserved_calls == 1
    assert result.shards[1].status == scan.ScanStatus.CALL_BUDGET_EXHAUSTED


def test_admission_acquisition_exit_and_suppression_fail_closed():
    @contextmanager
    def failed_enter(request):
        raise RuntimeError("unavailable admission")
        yield True

    @contextmanager
    def failed_exit(request):
        yield True
        raise RuntimeError("permit release failure")

    @contextmanager
    def suppressed(request):
        try:
            yield None
        except Exception:
            pass

    for admission in (failed_enter, failed_exit, suppressed, lambda request: None):
        result = run(make_registry(1), admission=admission)
        assert result.shards[0].status == scan.ScanStatus.ADMISSION_FAILED
        assert result.shards[0].targets == ()


def test_canceled_queued_futures_never_start_and_pending_never_exceeds_cap(monkeypatch):
    cancel = Event()
    submitted = []

    class QueuedExecutor:
        def __init__(self, **kwargs):
            assert kwargs["max_workers"] == 2

        def submit(self, function, request):
            future = Future()
            submitted.append((future, request))
            if len(submitted) == 2:
                cancel.set()
            return future

        def shutdown(self, *, wait, cancel_futures):
            assert wait is False and cancel_futures is True

    monkeypatch.setattr(scan, "ThreadPoolExecutor", QueuedExecutor)
    result = run(make_registry(20), cancellation=cancel)
    assert len(submitted) == result.reserved_calls == 2
    assert all(future.cancelled() for future, request in submitted)
    assert all(item.status == scan.ScanStatus.CANCELED for item in result.shards)
    assert sum(item.call_reserved for item in result.shards) == 2


def test_cancellation_while_waiting_for_admission_prevents_backend():
    cancel = Event()
    entered = Event()
    released = Event()

    @contextmanager
    def admission(request):
        entered.set()
        try:
            while not cancel.wait(0.01):
                request.check_active()
            request.check_active()
            yield True
        finally:
            released.set()

    with ThreadPoolExecutor(max_workers=1) as coordinator:
        future = coordinator.submit(run, make_registry(5), cancellation=cancel, admission=admission,
                                    max_workers=1, backend=lambda request: pytest.fail("must not call"))
        assert entered.wait(2)
        cancel.set()
        result = future.result(timeout=2)
    assert released.wait(2)
    assert all(item.status == scan.ScanStatus.CANCELED for item in result.shards)
    assert result.reserved_calls == 1


def test_timeout_returns_without_waiting_no_new_work_late_result_cannot_mutate_coverage():
    entered = Event()
    release = Event()
    released = Event()
    calls = []

    @contextmanager
    def admission(request):
        try:
            yield True
        finally:
            released.set()

    def blocked_backend(request):
        calls.append(request.shard_id)
        entered.set()
        assert release.wait(3)
        return valid_backend(request)

    with ThreadPoolExecutor(max_workers=1) as coordinator:
        future = coordinator.submit(run, make_registry(5), backend=blocked_backend,
                                    admission=admission, max_workers=1, total_seconds=0.3)
        try:
            assert entered.wait(2)
            result = future.result(timeout=2)
            saved = repr(result)
            assert not released.is_set()
            assert len(calls) == result.reserved_calls == 1
            assert all(item.status == scan.ScanStatus.TIMED_OUT for item in result.shards)
        finally:
            release.set()
    assert released.wait(2)
    assert repr(result) == saved and len(calls) == 1


def test_pre_canceled_no_calls_and_trusted_scope_not_inferred_from_registry():
    cancel = Event()
    cancel.set()
    result = run(cancellation=cancel, backend=lambda request: pytest.fail("must not call"))
    assert result.reserved_calls == 0
    assert all(item.status == scan.ScanStatus.CANCELED for item in result.shards)
    for scope in (SnapshotScope("foreign", SCOPE.snapshot_id), SnapshotScope(SCOPE.owner_id, "stale")):
        with pytest.raises(ScopeMismatchError):
            run(scope=scope, backend=lambda request: pytest.fail("must not call"))


def test_read_failures_preserve_other_shard_coverage_and_do_not_consume_calls():
    fail_reads = False

    def builder(payload):
        if fail_reads and payload["operation"] == "shard" and payload["records"][0]["record_id"] == "record-001":
            raise RuntimeError("read failed")
        return encoded(payload)

    store = make_registry(4, builder=builder)
    fail_reads = True
    result = run(store)
    assert [item.status for item in result.shards] == [scan.ScanStatus.SUCCEEDED,
        scan.ScanStatus.READ_FAILED, scan.ScanStatus.SUCCEEDED, scan.ScanStatus.SUCCEEDED]
    assert result.reserved_calls == 3 and not result.complete
    assert result.shards[1].targets == ()


def test_successful_empty_lists_are_distinct_from_failed_coverage():
    def backend(request):
        body = response_body(request)
        for target in body["targets"]:
            target["candidates"] = []
        return encoded(body)

    result = run(make_registry(1), backend=backend)
    assert result.complete
    assert len(result.shards[0].targets) == 2
    assert all(target.candidates == () for target in result.shards[0].targets)
    assert not hasattr(result, "mappings") and not hasattr(result, "no_match")
    empty = run(make_registry(0))
    assert empty.shards == () and empty.reserved_calls == 0


def test_timeout_while_admission_waits_no_backend_or_replacement_work():
    entered = Event()
    release = Event()
    released = Event()
    calls = []

    @contextmanager
    def admission(request):
        entered.set()
        try:
            assert release.wait(3)
            yield True
        finally:
            released.set()

    with ThreadPoolExecutor(max_workers=1) as coordinator:
        future = coordinator.submit(run, make_registry(4), admission=admission, max_workers=1,
                                    total_seconds=0.3, backend=lambda request: calls.append(request))
        try:
            assert entered.wait(2)
            result = future.result(timeout=2)
            assert not released.is_set()
            assert all(item.status == scan.ScanStatus.TIMED_OUT for item in result.shards)
            assert result.reserved_calls == 1
        finally:
            release.set()
    assert released.wait(2)
    assert calls == []


def test_real_queued_worker_checks_cancellation_before_admission(monkeypatch):
    cancel = Event()
    entered = Event()
    release = Event()
    all_submitted = Event()
    submitted = []
    backend_exited = Event()
    real_executor = scan.ThreadPoolExecutor
    admissions = []

    class SingleThreadExecutor(real_executor):
        def __init__(self, **kwargs):
            super().__init__(max_workers=1)

        def submit(self, fn, *args, **kwargs):
            future = super().submit(fn, *args, **kwargs)
            submitted.append(future)
            if len(submitted) == 2:
                all_submitted.set()
            return future

    monkeypatch.setattr(scan, "ThreadPoolExecutor", SingleThreadExecutor)

    @contextmanager
    def admission(request):
        admissions.append(request.shard_id)
        yield True

    def backend(request):
        entered.set()
        try:
            assert release.wait(3)
            return valid_backend(request)
        finally:
            backend_exited.set()

    with ThreadPoolExecutor(max_workers=1) as coordinator:
        future = coordinator.submit(run, make_registry(8), cancellation=cancel, backend=backend,
                                    admission=admission)
        try:
            assert entered.wait(2) and all_submitted.wait(2)
            assert not submitted[1].running()
            cancel.set()
            result = future.result(timeout=2)
            assert submitted[1].cancelled()
            assert result.reserved_calls == 2
            assert all(item.status == scan.ScanStatus.CANCELED for item in result.shards)
        finally:
            release.set()
    assert backend_exited.wait(2)
    assert len(admissions) == 1


def test_deadline_includes_exact_rendering_and_never_calls_backend_afterward():
    delay = False

    def builder(payload):
        if delay and payload["operation"] == "shard":
            time.sleep(0.03)
        return encoded(payload)

    store = make_registry(3, builder=builder)
    delay = True
    result = run(store, total_seconds=0.01, backend=lambda request: pytest.fail("must not call"))
    assert result.reserved_calls == 0
    assert all(item.status == scan.ScanStatus.TIMED_OUT for item in result.shards)


def test_sorted_candidates_roles_and_refs_preserve_multiple_distinct_candidates():
    store = ShardRegistry(scope=SCOPE, records=[
        ContextRecord(scope=SCOPE, record_id=identity, kind="source_column", body={"eligible": True})
        for identity in ("b", "a")],
        budget=MessageBudget(10000, 10000), message_builder=encoded)
    retained = []

    def backend(request):
        assert request.output_budget == OUTPUT_BUDGET
        body = response_body(request)
        for target in body["targets"]:
            target["candidates"] = [
                {"record_id": "b", "role": "source", "evidence_refs": ["b", "a"]},
                {"record_id": "a", "role": "source", "evidence_refs": ["a"]},
                {"record_id": "a", "role": "join", "evidence_refs": ["b", "a"]}]
        retained.append(body)
        return encoded(body)

    result = run(store, backend=backend)
    assert result.complete
    saved = repr(result)
    retained[0]["targets"].clear()
    assert repr(result) == saved
    candidates = result.shards[0].targets[0].candidates
    assert [(item.record_id, item.role) for item in candidates] == [
        ("a", scan.CandidateRole.JOIN), ("a", scan.CandidateRole.SOURCE), ("b", scan.CandidateRole.SOURCE)]
    assert candidates[0].evidence_refs == ("a", "b")


def test_missing_admission_keyword_and_foreign_generation_response():
    with pytest.raises(TypeError, match="admission"):
        scan.scan_registry(registry=make_registry(), scope=SCOPE, target_ids=["target"],
                           backend=valid_backend, max_workers=2, max_calls=2,
                           total_seconds=1, output_budget=OUTPUT_BUDGET)
    foreign = make_registry(2).generation

    def backend(request):
        body = response_body(request)
        body["generation"] = foreign
        return encoded(body)

    assert run(make_registry(1), backend=backend).shards[0].status == scan.ScanStatus.INVALID_RESPONSE


def test_dispatch_failure_retains_coverage_and_consumes_conservative_budget(monkeypatch):
    class BrokenExecutor:
        def __init__(self, **kwargs):
            pass

        def submit(self, *args):
            raise RuntimeError("thread unavailable")

        def shutdown(self, **kwargs):
            pass

    monkeypatch.setattr(scan, "ThreadPoolExecutor", BrokenExecutor)
    result = run(make_registry(3), max_calls=1)
    assert result.reserved_calls == 1
    assert [item.status for item in result.shards] == [scan.ScanStatus.DISPATCH_FAILED,
        scan.ScanStatus.CALL_BUDGET_EXHAUSTED, scan.ScanStatus.CALL_BUDGET_EXHAUSTED]


@pytest.mark.parametrize("kind,body", [
    ("target_column", {"eligible": True}), ("lineage_column", {"eligible": True}),
    ("source_column", {"eligible": False}), ("source_column", {}),
    ("source_column", {"eligible": 1}), ("source_column", {"eligible": "true"}),
    ("source_column", None), ("source_column", []), ("evidence", {"eligible": True}),
    ("column", {"eligible": True}),
])
def test_source_requires_explicit_typed_eligibility_from_checked_metadata(kind, body):
    store = ShardRegistry(scope=SCOPE, records=[
        ContextRecord(scope=SCOPE, record_id="ineligible", kind=kind, body=body)],
        budget=MessageBudget(10000, 10000), message_builder=encoded)

    def backend(request):
        assert request.eligible_source_record_ids == ()
        return valid_backend(request)

    result = run(store, backend=backend)
    assert not result.complete
    assert result.shards[0].status == scan.ScanStatus.INVALID_RESPONSE
    assert result.shards[0].targets == ()

    def constraint_backend(request):
        body = response_body(request)
        for target in body["targets"]:
            target["candidates"][0]["role"] = "constraint"
        return encoded(body)

    assert run(store, backend=constraint_backend).complete


def test_mixed_shard_rejects_entire_response_for_target_or_lineage_source():
    store = ShardRegistry(scope=SCOPE, records=[
        ContextRecord(scope=SCOPE, record_id=kind, kind=kind, body={"eligible": kind == "source_column"})
        for kind in ("source_column", "target_column", "lineage_column")],
        budget=MessageBudget(10000, 10000), message_builder=encoded)

    for ineligible in ("target_column", "lineage_column"):
        def backend(request):
            assert request.eligible_source_record_ids == ("source_column",)
            body = response_body(request)
            for target in body["targets"]:
                target["candidates"] = [{"record_id": record_id, "role": "source",
                    "evidence_refs": ["source_column"]} for record_id in ("source_column", ineligible)]
            return encoded(body)

        result = run(store, backend=backend)
        assert not result.complete
        assert result.shards[0].status == scan.ScanStatus.INVALID_RESPONSE
        assert result.shards[0].targets == ()


def test_request_missing_eligibility_defaults_to_no_sources_not_all_records():
    def backend(request):
        raw = valid_backend(request)
        legacy = replace(request, eligible_source_record_ids=())
        with pytest.raises(scan.InvalidScanResponse, match="eligible source"):
            scan.validate_scan_response(raw, request=legacy, output_budget=OUTPUT_BUDGET)
        with pytest.raises(FrozenInstanceError):
            request.eligible_source_record_ids = ()
        return raw

    assert run(make_registry(1), backend=backend).complete


@pytest.mark.parametrize("good_count", [0, 2])
def test_whole_group_exclusions_produce_typed_incomplete_coverage(good_count):
    records = [ContextRecord(scope=SCOPE, record_id=f"good-{index}", kind="source_column",
        body={"eligible": True, "exact": "x" * 500}) for index in range(good_count)]
    records.append(ContextRecord(scope=SCOPE, record_id="blocked", kind="source_column",
        body={"eligible": True, "exact": "OVERSIZED_BODY" * 2000}))
    store = ShardRegistry(scope=SCOPE, records=records, budget=MessageBudget(1100, 1400),
        message_builder=encoded, atomic_groups={"table:" + record.record_id: (record.record_id,)
                                               for record in records}, skip_oversized_groups=True)
    calls = []

    def backend(request):
        calls.append(request)
        assert "blocked" not in request.record_ids
        return valid_backend(request)

    result = run(store, backend=backend)
    assert len(calls) == result.reserved_calls == good_count
    assert len(result.shards) == good_count
    assert all(shard.status == scan.ScanStatus.SUCCEEDED for shard in result.shards)
    assert not result.complete and not result.coverage.complete_coverage
    assert not result.coverage.plan_complete
    assert result.coverage.expected_shards == result.coverage.succeeded_shards == good_count
    assert result.coverage.excluded_group_count == result.coverage.excluded_record_count == 1
    assert result.coverage.blocked_group_ids == ("table:blocked",)
    assert result.coverage.blocked_table_ids == ("blocked",)
    assert result.coverage.incomplete_target_ids == result.target_ids
    warning, = result.warnings
    excluded, = store.excluded_groups
    assert isinstance(warning, scan.ScanWarning)
    assert warning.source_id == excluded.group_id
    assert warning.scope_hash == excluded.scope_hash
    assert warning.error_code == "table_context_oversized"
    assert warning.char_count == excluded.char_count and warning.byte_count == excluded.byte_count
    assert warning.affected_target_ids == result.target_ids
    assert "OVERSIZED_BODY" not in repr(result)
    with pytest.raises(FrozenInstanceError):
        result.coverage.plan_complete = True
    if not good_count:
        assert result.shards == () and result.reserved_calls == 0


def test_failed_scan_warning_preserves_source_shard_not_exception_body():
    store = make_registry(3)
    failed = directory(store)[1]

    def backend(request):
        if request.shard_id == failed:
            raise RuntimeError("PRIVATE_EXCEPTION_BODY")
        return valid_backend(request)

    result = run(store, backend=backend)
    assert not result.complete and result.coverage.plan_complete
    assert result.coverage.succeeded_shards == 2
    warning, = result.warnings
    assert warning.source_id == warning.shard_id == failed
    assert warning.group_id is None and warning.table_id is None
    assert warning.error_code == "backend_failed"
    assert warning.affected_target_ids == result.target_ids
    assert "PRIVATE_EXCEPTION_BODY" not in repr(result)


@pytest.mark.parametrize("reason", list(scan.ScanTransportReason))
def test_typed_backend_reason_reaches_shard_without_exception_text(reason, caplog):
    def backend(request):
        raise scan.ScanBackendError("PRIVATE_DIAGNOSTIC_BODY", reason=reason)

    result = run(make_registry(1), backend=backend)
    assert result.shards[0].status == scan.ScanStatus.BACKEND_FAILED
    assert result.shards[0].error_code == reason.value
    assert result.shards[0].targets == () and not result.complete
    assert result.reserved_calls == 1
    assert "PRIVATE_DIAGNOSTIC_BODY" not in repr(result) + caplog.text


@pytest.mark.parametrize("reason", ["PRIVATE_INJECTED_CODE", "scan_transport_http_read_timeout",
                                    None, [], {"reason": "PRIVATE_INJECTED_CODE"}, 42])
def test_typed_backend_reason_is_revalidated_before_persistence(reason):
    error = scan.ScanBackendError("PRIVATE_DIAGNOSTIC_BODY")
    error.reason = reason

    def backend(request):
        raise error

    result = run(make_registry(1), backend=backend)
    assert result.shards[0].status == scan.ScanStatus.BACKEND_FAILED
    assert result.shards[0].error_code == "ScanBackendError"
    assert "PRIVATE_" not in repr(result)


@pytest.mark.parametrize("reason", ["PRIVATE_INJECTED_CODE", "scan_transport_http_read_timeout", [], 42])
def test_diagnostic_constructor_rejects_untyped_reason_without_echo(reason):
    with pytest.raises(TypeError) as error:
        scan.ScanBackendError("PRIVATE_DIAGNOSTIC_BODY", reason=reason)
    assert str(error.value) == "Scan reason must be a ScanTransportReason"


@pytest.mark.parametrize("reason", [scan.ScanTransportReason.HTTP_READ_TIMEOUT, "PRIVATE_INJECTED_CODE"])
def test_unknown_backend_error_cannot_opt_in_by_protocol_attribute(reason):
    class UnknownError(RuntimeError):
        @property
        def reason(self):
            pytest.fail("Must not inspect an untrusted error attribute")

    error = UnknownError("PRIVATE_DIAGNOSTIC_BODY")
    error.error_code = reason

    def backend(request):
        raise error

    result = run(make_registry(1), backend=backend)
    assert result.shards[0].error_code == "UnknownError"
    assert "PRIVATE_" not in repr(result)


@pytest.mark.parametrize("reason", [scan.ScanTransportReason.HTTP_READ_TIMEOUT, "PRIVATE_INJECTED_CODE"])
def test_unknown_error_with_forged_reason_keeps_classname(reason):
    error = RuntimeError("PRIVATE_DIAGNOSTIC_BODY")
    error.reason = reason

    def backend(request):
        raise error

    assert run(make_registry(1), backend=backend).shards[0].error_code == "RuntimeError"


def test_output_budget_error_precedes_typed_diagnostic():
    class BudgetDiagnostic(scan.ScanBackendError, scan.ScanOutputBudgetError):
        pass

    def backend(request):
        raise BudgetDiagnostic("PRIVATE_DIAGNOSTIC_BODY", reason=scan.ScanTransportReason.HTTP_READ_TIMEOUT)

    result = run(make_registry(1), backend=backend)
    assert result.shards[0].status == scan.ScanStatus.OUTPUT_BUDGET_EXCEEDED
    assert result.shards[0].error_code == "output_budget_exceeded"
    assert "PRIVATE_" not in repr(result)


def test_legacy_scan_without_manifest_cannot_claim_complete():
    result = run(make_registry(1))
    assert result.complete
    assert not replace(result, coverage=None).complete
    assert not replace(result, shards=()).complete
    empty = run(make_registry(0))
    assert empty.complete and empty.coverage.complete_coverage


@pytest.mark.parametrize("overrides", [
    {"max_workers": 0}, {"max_workers": True}, {"max_workers": 1.5},
    {"max_calls": -1}, {"max_calls": True}, {"max_calls": "2"},
    {"total_seconds": 0}, {"total_seconds": float("nan")}, {"total_seconds": float("inf")},
    {"total_seconds": True}, {"target_ids": []}, {"target_ids": ["a", "a"]},
    {"target_ids": "a"}, {"target_ids": [1]}, {"target_ids": [" "]},
    {"backend": None}, {"output_budget": None}, {"scope": None}, {"cancellation": True},
])
def test_configuration_errors_before_any_calls(overrides):
    with pytest.raises((ValueError, TypeError)):
        run(**overrides)
