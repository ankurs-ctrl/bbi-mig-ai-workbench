from copy import deepcopy
from dataclasses import FrozenInstanceError
import hashlib
import json

import pytest

from app.core.automap_shards import (
    ContextRecord,
    InvalidCursorError,
    MessageBudget,
    MessageBudgetError,
    OversizedRecordError,
    OversizedGroupError,
    ScopeMismatchError,
    ShardRegistry,
    SnapshotScope,
    UnknownMemberError,
)


SCOPE = SnapshotScope(owner_id="caller/project:opaque", snapshot_id="snapshot/not:a:parser")


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def message_builder(payload):
    return encoded({"messages": [{"role": "system", "content": "Global rules must remain intact."},
                                 {"role": "user", "content": encoded(payload)}]})


def record(identity="record", body=None, scope=SCOPE, kind="column"):
    return ContextRecord(scope=scope, record_id=identity, kind=kind,
                         body={"meaning": "exact"} if body is None else body)


def registry(records, *, scope=SCOPE, budget=None, builder=message_builder):
    return ShardRegistry(scope=scope, records=records,
                         budget=budget or MessageBudget(max_chars=1200, max_bytes=1200),
                         message_builder=builder)


def descriptors(store, page_size=1):
    cursor = None
    entries = []
    cursors = set()
    while True:
        message = store.directory(scope=store.scope, cursor=cursor, max_entries=page_size)
        assert message.char_count <= store.budget.max_chars
        assert message.byte_count <= store.budget.max_bytes
        page = message.payload
        entries.extend(page["entries"])
        cursor = page["next_cursor"]
        assert page["complete"] == (cursor is None)
        if cursor is None:
            break
        assert len(cursor) == 64 and cursor not in cursors
        cursors.add(cursor)
    return entries


def many_records(count=9):
    return [record(f"opaque:{index:03d}/Mixed.Case", {"rule": "x" * 500}) for index in range(count)]


def test_directory_to_shards_has_completed_exact_coverage_without_omission():
    records = many_records()
    store = registry(records)
    entries = descriptors(store, page_size=2)
    assert len(entries) > 1
    returned = []
    for entry in entries:
        assert set(entry) == {"shard_id", "record_count"}
        response = store.read_shard(scope=SCOPE, shard_id=entry["shard_id"])
        assert response.text == message_builder(response.payload)
        assert response.char_count <= store.budget.max_chars
        assert response.byte_count <= store.budget.max_bytes
        assert len(response.payload["records"]) == entry["record_count"]
        returned.extend(response.payload["records"])
    assert len(returned) == len(records)
    assert returned == [{"record_id": item.record_id, "kind": item.kind, "body": item.body} for item in records]


def test_deterministic_plan_and_ids_from_scoped_content_not_worker_count_or_input_order():
    records = many_records()
    first = registry(records)
    second = registry(reversed(records))
    assert first.generation == second.generation
    entries = descriptors(first)
    assert entries == descriptors(second, page_size=3)
    for workers in (1, 2, 8):
        assigned = [entries[index::workers] for index in range(workers)]
        assert sorted(entry["shard_id"] for group in assigned for entry in group) == sorted(
            entry["shard_id"] for entry in entries)
    for entry in entries:
        payload = first.read_shard(scope=SCOPE, shard_id=entry["shard_id"]).payload
        expected = hashlib.sha256(encoded(["automap_shard_v1", payload["scope"], payload["records"]]).encode("utf-8")).hexdigest()
        assert entry["shard_id"] == expected


def test_dict_order_stable_but_body_kind_and_scope_change_content_ids():
    def shard_id(item):
        return descriptors(registry([item], scope=item.scope))[0]["shard_id"]

    original = shard_id(record(body={"a": 1, "b": 2}))
    assert original == shard_id(record(body={"b": 2, "a": 1}))
    assert original != shard_id(record(body={"a": 2, "b": 2}))
    assert original != shard_id(record(body={"a": 1, "b": 2}, kind="dependency"))
    assert original != shard_id(record(body={"a": 1, "b": 2}, scope=SnapshotScope("other", SCOPE.snapshot_id)))


def test_records_registry_and_return_values_are_defensive_and_immutable():
    body = {"nested": [{"rule": "original", "nullable": None}], "empty": [], "false": False}
    saved = deepcopy(body)
    item = record(body=body)
    inputs = [item]
    store = registry(inputs)
    body["nested"][0]["rule"] = "caller mutation"
    item.body["nested"].clear()
    inputs.clear()
    entry = descriptors(store)[0]
    message = store.read_shard(scope=SCOPE, shard_id=entry["shard_id"])
    message.payload["records"][0]["body"]["nested"].clear()
    assert message.payload["records"][0]["body"] == saved
    assert store.read_shard(scope=SCOPE, shard_id=entry["shard_id"]).payload == message.payload
    with pytest.raises(FrozenInstanceError):
        store.scope = SnapshotScope("foreign", "snapshot")
    with pytest.raises(FrozenInstanceError):
        item.kind = "changed"
    with pytest.raises(TypeError):
        store._by_id["injected"] = None


@pytest.mark.parametrize("scope", [SnapshotScope("foreign", SCOPE.snapshot_id), SnapshotScope(SCOPE.owner_id, "stale"), None])
def test_owner_and_snapshot_required_even_with_valid_hash_and_cursor(scope):
    store = registry(many_records())
    page = store.directory(scope=SCOPE, max_entries=1).payload
    with pytest.raises(ScopeMismatchError):
        store.read_shard(scope=scope, shard_id=page["entries"][0]["shard_id"])
    with pytest.raises(ScopeMismatchError):
        store.directory(scope=scope, cursor=page["next_cursor"])


def test_record_scope_binding_rejects_foreign_records_without_parsing_opaque_ids():
    with pytest.raises(ScopeMismatchError):
        registry([record("looks:like:allowed.owner", scope=SnapshotScope("foreign", SCOPE.snapshot_id))])
    values = [record('a.b:"Quoted"/NOT_SQL'), record('A.B:"Quoted"/NOT_SQL')]
    store = registry(values)
    entry = descriptors(store)[0]
    assert len(store.read_shard(scope=SCOPE, shard_id=entry["shard_id"]).payload["records"]) == 2


def test_exact_member_reads_validate_all_ids_before_rendering():
    calls = []

    def builder(payload):
        calls.append(payload)
        return message_builder(payload)

    store = registry([record("a"), record("b")], builder=builder)
    shard_id = descriptors(store)[0]["shard_id"]
    result = store.read_shard(scope=SCOPE, shard_id=shard_id, member_ids=["b"])
    assert [item["record_id"] for item in result.payload["records"]] == ["b"]
    calls.clear()
    with pytest.raises(UnknownMemberError):
        store.read_shard(scope=SCOPE, shard_id=shard_id, member_ids=["a", "foreign"])
    assert not calls
    for identities in ([], ["a", "a"], [None], [1]):
        with pytest.raises(ValueError):
            store.read_shard(scope=SCOPE, shard_id=shard_id, member_ids=identities)
    with pytest.raises(TypeError):
        store.read_shard(scope=SCOPE, shard_id=shard_id, member_ids="a")
    with pytest.raises(UnknownMemberError):
        store.read_shard(scope=SCOPE, shard_id="not-a-shard")


def test_member_of_different_shard_is_not_authorized_by_snapshot_alone():
    store = registry(many_records())
    entries = descriptors(store)
    foreign_id = store.read_shard(scope=SCOPE, shard_id=entries[1]["shard_id"]).payload["records"][0]["record_id"]
    with pytest.raises(UnknownMemberError):
        store.read_shard(scope=SCOPE, shard_id=entries[0]["shard_id"], member_ids=[foreign_id])


def test_cursor_is_plan_bound_and_page_size_changes_never_skip_entries():
    store = registry(many_records())
    first = store.directory(scope=SCOPE, max_entries=1).payload
    cursor = first["next_cursor"]
    continuation = store.directory(scope=SCOPE, cursor=cursor, max_entries=2).payload
    assert continuation["entries"] == descriptors(store)[1:3]
    assert continuation == store.directory(scope=SCOPE, cursor=cursor, max_entries=2).payload
    changed = registry(many_records() + [record("new")])
    changed_budget = registry(many_records(), budget=MessageBudget(1201, 1201))
    changed_globals = registry(many_records(), builder=lambda payload: message_builder(payload) + " ")
    for other in (changed, changed_budget, changed_globals):
        assert store.generation != other.generation
        with pytest.raises(InvalidCursorError):
            other.directory(scope=SCOPE, cursor=cursor)
    for invalid in ("", "0" * 64, cursor[:-1], "x" * 10000, 1, {"offset": 2}):
        with pytest.raises(InvalidCursorError):
            store.directory(scope=SCOPE, cursor=invalid)


def test_directory_is_budget_bounded_without_full_catalog_or_record_bodies():
    store = registry(many_records(30))
    first = store.directory(scope=SCOPE, max_entries=128)
    assert 0 < len(first.payload["entries"]) < 30
    assert "opaque:" not in first.text
    assert "x" * 500 not in first.text
    assert len(descriptors(store, page_size=128)) == 30


def test_directory_oversize_fails_instead_of_empty_page_or_skipping_descriptor():
    def builder(payload):
        return message_builder(payload) + ("global directory rule" * 100 if payload["operation"] == "directory" else "")

    store = registry([record()], builder=builder)
    with pytest.raises(MessageBudgetError):
        store.directory(scope=SCOPE)


@pytest.mark.parametrize("body", ["\u6f22\u5b57\U0001f600e\u0301" * 80, 'quote"\\\r\n\t' * 60])
def test_unicode_and_escaping_full_message_exact_boundaries(body):
    item = record(body={"rule": body})
    generous = registry([item], budget=MessageBudget(100000, 100000))
    shard_id = descriptors(generous)[0]["shard_id"]
    expected = generous.read_shard(scope=SCOPE, shard_id=shard_id)
    exact = registry([item], budget=MessageBudget(expected.char_count, expected.byte_count))
    actual = exact.read_shard(scope=SCOPE, shard_id=shard_id)
    assert actual.text == expected.text
    assert actual.payload["records"][0]["body"] == item.body
    for budget in (MessageBudget(expected.char_count - 1, expected.byte_count),
                   MessageBudget(expected.char_count, expected.byte_count - 1)):
        with pytest.raises(OversizedRecordError) as caught:
            registry([item], budget=budget)
        assert caught.value.record_id == item.record_id
        assert caught.value.char_count == expected.char_count
        assert caught.value.byte_count == expected.byte_count


def test_utf8_budget_splits_records_even_when_character_budget_fits():
    records = [record(str(index), {"rule": "\U0001f600" * 100}) for index in range(4)]
    chars_only = registry(records, budget=MessageBudget(5000, 20000))
    byte_limited = registry(records, budget=MessageBudget(5000, 1400))
    assert len(descriptors(chars_only)) == 1
    assert len(descriptors(byte_limited)) > 1
    for entry in descriptors(byte_limited):
        assert byte_limited.read_shard(scope=SCOPE, shard_id=entry["shard_id"]).byte_count <= 1400


def test_global_constraints_are_outside_sharding_and_checked_in_full_every_time():
    rules = {"text": "Shared joins, filters, grain, and negative evidence." * 2}

    def builder(payload):
        return encoded({"global_constraints": rules["text"], "message": message_builder(payload)})

    records = many_records(3)
    store = registry(records, builder=builder)
    for entry in descriptors(store):
        result = store.read_shard(scope=SCOPE, shard_id=entry["shard_id"])
        assert json.loads(result.text)["global_constraints"] == rules["text"]
    shard_id = descriptors(store)[0]["shard_id"]
    rules["text"] *= 100
    with pytest.raises(MessageBudgetError):
        store.read_shard(scope=SCOPE, shard_id=shard_id)
    with pytest.raises(MessageBudgetError):
        store.directory(scope=SCOPE)
    with pytest.raises(OversizedRecordError):
        registry([record(body={"tiny": True})], builder=builder)


def test_oversized_late_record_fails_atomic_construction_without_omission():
    with pytest.raises(OversizedRecordError) as caught:
        registry([record("a-small"), record("z-large", {"rule": "\u6f22" * 10000})])
    assert caught.value.record_id == "z-large"


def test_empty_registry_has_bounded_complete_directory_and_no_fake_shards():
    store = registry([])
    page = store.directory(scope=SCOPE).payload
    assert page["entries"] == [] and page["total_shards"] == 0
    assert page["complete"] is True and page["next_cursor"] is None
    with pytest.raises(UnknownMemberError):
        store.read_shard(scope=SCOPE, shard_id=store.generation)
    with pytest.raises(MessageBudgetError):
        registry([], budget=MessageBudget(1, 1)).directory(scope=SCOPE)


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "100", None])
def test_budget_limits_and_directory_entry_limits_are_strict_positive_integers(value):
    with pytest.raises(ValueError):
        MessageBudget(value, 100)
    with pytest.raises(ValueError):
        MessageBudget(100, value)
    with pytest.raises(ValueError):
        registry([]).directory(scope=SCOPE, max_entries=value)


@pytest.mark.parametrize("body", [{1: "key"}, ("tuple",), {"set"}, float("nan"), float("inf"), object()])
def test_non_json_bodies_rejected_instead_of_coerced_or_lost(body):
    with pytest.raises(ValueError):
        record(body=body)


def test_invalid_types_duplicate_ids_and_invalid_builder_fail_closed():
    with pytest.raises(ValueError):
        registry([record(), record()])
    with pytest.raises(TypeError):
        registry([{"record_id": "untyped"}])
    with pytest.raises(TypeError):
        record(scope={"owner_id": "untyped"})
    with pytest.raises(ValueError):
        SnapshotScope("", "snapshot")
    with pytest.raises(ValueError):
        record(identity=" ")
    with pytest.raises(ValueError):
        record(kind=3)
    with pytest.raises(ValueError):
        registry([]).directory(scope=SCOPE, max_entries=129)
    with pytest.raises(TypeError):
        registry([record()], builder=lambda payload: [{"text": "not serialized"}])
    with pytest.raises(TypeError):
        registry([], builder=None)


def test_builder_cannot_mutate_stored_records_or_returned_payload():
    def builder(payload):
        if payload["operation"] == "shard":
            payload["records"][0]["body"]["meaning"] = "mutated builder copy"
        return message_builder(payload)

    item = record()
    with pytest.raises(ValueError, match="must not modify exact payloads"):
        registry([item], builder=builder)
    assert item.body == {"meaning": "exact"}


def test_exact_subset_read_rechecks_non_monotonic_builder_overhead():
    state = {"extra": ""}

    def changing_builder(payload):
        return message_builder(payload) + (state["extra"] if payload["operation"] == "shard"
                                          and len(payload["records"]) == 1 else "")

    store = registry([record("a"), record("b")], builder=changing_builder)
    shard_id = descriptors(store)[0]["shard_id"]
    state["extra"] = "x" * 2000
    with pytest.raises(MessageBudgetError):
        store.read_shard(scope=SCOPE, shard_id=shard_id, member_ids=["b"])
    assert len(store.read_shard(scope=SCOPE, shard_id=shard_id).payload["records"]) == 2


def grouped_registry(records, groups, budget=MessageBudget(1600, 1600), skip=False, builder=message_builder):
    return ShardRegistry(scope=SCOPE, records=records, atomic_groups=groups,
                         budget=budget, message_builder=builder, skip_oversized_groups=skip)


def test_atomic_groups_pack_whole_and_deterministically():
    records = many_records(4)
    groups = {"table-b": [item.record_id for item in records[2:]],
              "table-a": [item.record_id for item in records[:2]]}
    first = grouped_registry(records, groups)
    second = grouped_registry(reversed(records), {key: reversed(value) for key, value in reversed(list(groups.items()))})
    assert first.generation == second.generation
    assert len(descriptors(first)) == 2
    for entry in descriptors(first):
        ids = {item["record_id"] for item in first.read_shard(scope=SCOPE, shard_id=entry["shard_id"]).payload["records"]}
        assert ids in [set(value) for value in groups.values()]
    assert first.complete_coverage and first.excluded_groups == ()
    with pytest.raises(TypeError):
        first.atomic_groups["new"] = ("new",)


@pytest.mark.parametrize("groups", [
    {}, {"a": []}, {"a": ["a", "a"], "b": ["b"]},
    {"a": ["a"], "b": ["a", "b"]}, {"a": ["a"]},
    {"a": ["a", "b", "foreign"]}, {"": ["a", "b"]},
    {"a": "ab"}, {"a": [None, "b"]}, [["a", "b"]],
])
def test_atomic_groups_must_uniquely_cover_input(groups):
    with pytest.raises((ValueError, TypeError)):
        grouped_registry([record("a"), record("b")], groups, skip=True)


def test_group_overflow_strict_by_default_skip_keeps_exact_subset():
    records = many_records(5)
    blocked = tuple(item.record_id for item in records[:4])
    groups = {"huge": blocked, "small": [records[-1].record_id]}
    with pytest.raises(OversizedGroupError) as caught:
        grouped_registry(records, groups)
    assert caught.value.group_id == "huge" and caught.value.record_ids == blocked
    store = grouped_registry(records, groups, skip=True)
    assert not store.complete_coverage
    warning, = store.excluded_groups
    assert warning.error_code == "table_context_oversized"
    assert warning.record_ids == blocked and warning.record_count == 4
    assert warning.scope == SCOPE and len(warning.scope_hash) == 64
    assert (warning.char_count, warning.byte_count) == (caught.value.char_count, caught.value.byte_count)
    assert len(descriptors(store)) == 1
    for item in records:
        exact = store.read_records(scope=SCOPE, record_ids=[item.record_id])
        assert exact.payload["records"] == [item._payload()]
        assert exact.char_count <= store.budget.max_chars and exact.byte_count <= store.budget.max_bytes
    with pytest.raises(MessageBudgetError):
        store.read_records(scope=SCOPE, record_ids=blocked)
    with pytest.raises(UnknownMemberError):
        store.read_shard(scope=SCOPE, shard_id=descriptors(store)[0]["shard_id"], member_ids=[blocked[0]])


def test_all_groups_blocked_empty_directory_is_explicit_partial_and_bounded():
    records = [record(str(index), {"exact": "x" * 3000}) for index in range(100)]
    store = grouped_registry(records, {item.record_id: [item.record_id] for item in records}, skip=True)
    page = store.directory(scope=SCOPE)
    assert page.payload["entries"] == [] and page.payload["complete"] is True
    assert not page.payload["complete_coverage"]
    assert page.payload["excluded_group_count"] == page.payload["excluded_record_count"] == 100
    assert len(page.payload["excluded_groups_hash"]) == 64
    assert page.char_count <= 1600 and "x" * 3000 not in page.text
    assert len(store.excluded_groups) == 100
    with pytest.raises(MessageBudgetError):
        store.read_records(scope=SCOPE, record_ids=[records[0].record_id])
    assert store._records_by_id[records[0].record_id].body == records[0].body


def test_blocked_contents_grouping_and_globals_bind_generation_even_without_shards():
    first = grouped_registry([record("a", "x" * 3000)], {"table": ["a"]}, skip=True)
    variants = [
        grouped_registry([record("a", "y" * 3000)], {"table": ["a"]}, skip=True),
        grouped_registry([record("a", "x" * 3000)], {"other": ["a"]}, skip=True),
        grouped_registry([record("a", "x" * 3000)], {"table": ["a"]}, skip=True,
                         builder=lambda value: message_builder(value) + " "),
    ]
    assert all(other.generation != first.generation for other in variants)
    assert first.excluded_groups[0].scope_hash != variants[0].excluded_groups[0].scope_hash
    with pytest.raises(MessageBudgetError):
        grouped_registry([record()], {"table": ["record"]}, skip=True,
                         builder=lambda value: message_builder(value) + "x" * 3000)
    with pytest.raises(TypeError):
        grouped_registry([record()], {"table": ["record"]}, skip="yes")


@pytest.mark.parametrize("ids", [[], ["a", "a"], [None], ["a", "foreign"], "a"])
def test_exact_subset_rejects_entire_invalid_request_before_render(ids):
    calls = []
    def builder(value):
        calls.append(value)
        return message_builder(value)
    store = grouped_registry([record("a")], {"table": ["a"]}, builder=builder)
    calls.clear()
    with pytest.raises((ValueError, TypeError)):
        store.read_records(scope=SCOPE, record_ids=ids)
    assert not calls
    with pytest.raises(ScopeMismatchError):
        store.read_records(scope=SnapshotScope("foreign", "snapshot"), record_ids=["a"])
    assert not calls


def test_atomic_group_utf8_boundary_excludes_whole_group_never_truncates():
    records = [record("a", "\u754c" * 100), record("b", "\u754c" * 100)]
    groups = {"table": ["a", "b"]}
    generous = grouped_registry(records, groups, budget=MessageBudget(10000, 10000))
    whole = generous.read_shard(scope=SCOPE, shard_id=descriptors(generous)[0]["shard_id"])
    exact = grouped_registry(records, groups, budget=MessageBudget(whole.char_count, whole.byte_count))
    assert exact.complete_coverage
    partial = grouped_registry(records, groups, budget=MessageBudget(whole.char_count, whole.byte_count - 1), skip=True)
    assert not partial.complete_coverage and partial.excluded_groups[0].byte_count == whole.byte_count
    assert partial.excluded_groups[0].record_count == 2
