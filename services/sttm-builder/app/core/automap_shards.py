"""Pure, snapshot-local exact records and bounded context shards.

The caller supplies already-authorized records and a deterministic message builder
that includes ALL global constraints, instructions and transport wrappers. The
builder returns the complete serialized message as text, not just its data body.
IDs are opaque: neither record ownership nor SQL identity is inferred from them.
Hashes identify content; they do not authorize access. Read scopes must come from
the authenticated application context, never from a model's claimed identity.

This module performs no discovery, database access, model calls or read tracking.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import math
from types import MappingProxyType
from typing import TypeAlias


JSONValue: TypeAlias = None | bool | int | float | str | list['JSONValue'] | dict[str, 'JSONValue']
MessageBuilder: TypeAlias = Callable[[dict[str, JSONValue]], str]


def _text(value: object) -> str:
    # Match automap_retrieval.encoded/digest without importing its SQL/YAML stack.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_text(value).encode("utf-8")).hexdigest()


def _identity(value: str, name: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    value.encode("utf-8")


def _positive_int(value: int, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _validate_json(value: JSONValue) -> None:
    if value is None or type(value) in (bool, int):
        return
    if type(value) is str:
        value.encode("utf-8")
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for child in value:
            _validate_json(child)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for key, child in value.items():
            key.encode("utf-8")
            _validate_json(child)
        return
    raise ValueError("Record bodies require finite JSON values and string object keys")


@dataclass(frozen=True)
class SnapshotScope:
    owner_id: str
    snapshot_id: str

    def __post_init__(self) -> None:
        _identity(self.owner_id, "owner_id")
        _identity(self.snapshot_id, "snapshot_id")

    def _payload(self) -> dict[str, JSONValue]:
        return {"owner_id": self.owner_id, "snapshot_id": self.snapshot_id}


@dataclass(frozen=True, init=False)
class ContextRecord:
    """An indivisible typed record with a defensive, lossless JSON body copy."""

    scope: SnapshotScope
    record_id: str
    kind: str
    _body_json: str = field(repr=False)

    def __init__(self, *, scope: SnapshotScope, record_id: str, kind: str, body: JSONValue):
        if not isinstance(scope, SnapshotScope):
            raise TypeError("scope must be a SnapshotScope")
        _identity(record_id, "record_id")
        _identity(kind, "kind")
        body = deepcopy(body)
        _validate_json(body)
        object.__setattr__(self, "scope", scope)
        object.__setattr__(self, "record_id", record_id)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "_body_json", _text(body))

    @property
    def body(self) -> JSONValue:
        return json.loads(self._body_json)

    def _payload(self) -> dict[str, JSONValue]:
        return {"record_id": self.record_id, "kind": self.kind, "body": self.body}


@dataclass(frozen=True)
class MessageBudget:
    max_chars: int
    max_bytes: int

    def __post_init__(self) -> None:
        _positive_int(self.max_chars, "max_chars")
        _positive_int(self.max_bytes, "max_bytes")

    def _fits(self, message: BoundedMessage) -> bool:
        return message.char_count <= self.max_chars and message.byte_count <= self.max_bytes


@dataclass(frozen=True)
class BoundedMessage:
    """The actual checked message; payload access always returns a fresh copy."""

    text: str
    _payload_json: str = field(repr=False)

    @property
    def payload(self) -> dict[str, JSONValue]:
        return json.loads(self._payload_json)

    @property
    def char_count(self) -> int:
        return len(self.text)

    @property
    def byte_count(self) -> int:
        return len(self.text.encode("utf-8"))


class ScopeMismatchError(ValueError):
    """The supplied owner/snapshot does not own this registry or record."""


class InvalidCursorError(ValueError):
    """A directory cursor is unknown or belongs to another generation."""


class UnknownMemberError(ValueError):
    """A shard or requested exact record is outside the registered membership."""


class MessageBudgetError(ValueError):
    def __init__(self, message: BoundedMessage, budget: MessageBudget):
        self.char_count = message.char_count
        self.byte_count = message.byte_count
        self.budget = budget
        super().__init__(f"Complete message exceeds budget: {self.char_count} chars, {self.byte_count} UTF-8 bytes")


class OversizedRecordError(MessageBudgetError):
    """An indivisible record cannot fit; registry construction fails atomically."""

    def __init__(self, record_id: str, message: BoundedMessage, budget: MessageBudget):
        self.record_id = record_id
        super().__init__(message, budget)


class OversizedGroupError(MessageBudgetError):
    """An explicitly supplied atomic group cannot fit in a complete message."""

    def __init__(self, group_id: str, record_ids: tuple[str, ...],
                 message: BoundedMessage, budget: MessageBudget):
        self.group_id = group_id
        self.record_ids = record_ids
        super().__init__(message, budget)


@dataclass(frozen=True)
class ExcludedGroup:
    """Server-side manifest entry, not a promise that a whole-group read fits."""

    group_id: str
    record_ids: tuple[str, ...]
    scope: SnapshotScope
    scope_hash: str
    char_count: int
    byte_count: int
    error_code: str = "table_context_oversized"

    @property
    def record_count(self) -> int:
        return len(self.record_ids)


@dataclass(frozen=True)
class _Shard:
    shard_id: str
    records: tuple[ContextRecord, ...]


def _shard(scope: SnapshotScope, records: tuple[ContextRecord, ...]) -> _Shard:
    return _Shard(_digest(["automap_shard_v1", scope._payload(), [record._payload() for record in records]]), records)


def _shard_payload(scope: SnapshotScope, shard: _Shard,
                   records: tuple[ContextRecord, ...]) -> dict[str, JSONValue]:
    return {"operation": "shard", "scope": scope._payload(), "shard_id": shard.shard_id,
            "records": [record._payload() for record in records]}


def _render(payload: dict[str, JSONValue], builder: MessageBuilder) -> BoundedMessage:
    payload_json = _text(payload)
    builder_payload = deepcopy(payload)
    text = builder(builder_payload)
    if _text(builder_payload) != payload_json:
        raise ValueError("message_builder must not modify exact payloads")
    if type(text) is not str:
        raise TypeError("message_builder must return the complete serialized message string")
    text.encode("utf-8")
    return BoundedMessage(text, payload_json)


@dataclass(frozen=True, init=False)
class ShardRegistry:
    """Immutable plan, independent of worker count and input iteration order.

    Greedy packing uses deterministic atomic record groups and full-message checks.
    By default every record is a singleton and oversize fails atomically. Supplied
    groups must uniquely cover ALL input IDs. Explicit skip_oversized_groups keeps
    excluded records retrievable, but never dispatches part of a blocked group. A
    changed packing budget may change shard membership, but each shard's ID is
    solely a hash of its scoped exact contents. Callers must keep the builder's
    global inputs stable. Reads render and check again, so changed overhead
    cannot silently exceed the budget. Dispatch BoundedMessage.text unchanged.
    """

    scope: SnapshotScope
    generation: str
    budget: MessageBudget
    _builder: MessageBuilder = field(repr=False, compare=False)
    _shards: tuple[_Shard, ...] = field(repr=False)
    _by_id: Mapping[str, _Shard] = field(repr=False, compare=False)
    _cursors: Mapping[str, int] = field(repr=False, compare=False)
    _tokens: tuple[str, ...] = field(repr=False)
    atomic_groups: Mapping[str, tuple[str, ...]] = field(repr=False, compare=False)
    excluded_groups: tuple[ExcludedGroup, ...]
    _records_by_id: Mapping[str, ContextRecord] = field(repr=False, compare=False)
    _excluded_hash: str = field(repr=False)

    def __init__(self, *, scope: SnapshotScope, records: Iterable[ContextRecord],
                 budget: MessageBudget, message_builder: MessageBuilder,
                 atomic_groups: Mapping[str, Iterable[str]] | None = None,
                 skip_oversized_groups: bool = False):
        if not isinstance(scope, SnapshotScope) or not isinstance(budget, MessageBudget):
            raise TypeError("scope and budget must be typed SnapshotScope and MessageBudget values")
        if not callable(message_builder):
            raise TypeError("message_builder must be callable")
        if type(skip_oversized_groups) is not bool:
            raise TypeError("skip_oversized_groups must be a bool")
        if atomic_groups is not None and not isinstance(atomic_groups, Mapping):
            raise TypeError("atomic_groups must map group IDs to exact record IDs")
        owned = []
        seen = set()
        for record in records:
            if not isinstance(record, ContextRecord):
                raise TypeError("records must contain ContextRecord values")
            if record.scope != scope:
                raise ScopeMismatchError("Record does not belong to the registry owner/snapshot")
            if record.record_id in seen:
                raise ValueError("Duplicate record_id in snapshot")
            seen.add(record.record_id)
            owned.append(deepcopy(record))
        owned.sort(key=lambda record: record.record_id)
        by_record = {record.record_id: record for record in owned}
        groups = {}
        grouped = set()
        for group_id, identities in (atomic_groups.items() if atomic_groups is not None else
                                     ((record.record_id, (record.record_id,)) for record in owned)):
            _identity(group_id, "group_id")
            if isinstance(identities, (str, bytes)):
                raise TypeError("Atomic group members must be an iterable of record IDs")
            members = tuple(identities)
            for identity in members:
                _identity(identity, "group member")
            if not members or len(set(members)) != len(members) or grouped.intersection(members):
                raise ValueError("Atomic groups must be nonempty and uniquely cover input records")
            if set(members) - seen:
                raise UnknownMemberError("Atomic group contains foreign record IDs")
            grouped.update(members)
            groups[group_id] = tuple(sorted(members))
        if grouped != seen:
            raise ValueError("Atomic groups must cover all input records")
        groups = dict(sorted(groups.items()))
        # Skip mode cannot disguise an oversized global envelope as table failures.
        envelope_hash = None
        if skip_oversized_groups:
            empty = _shard(scope, ())
            envelope = _render(_shard_payload(scope, empty, ()), message_builder)
            if not budget._fits(envelope):
                raise MessageBudgetError(envelope, budget)
            envelope_hash = _digest(envelope.text)
        shards = []
        excluded = []
        group_hashes = []
        pending: tuple[ContextRecord, ...] = ()
        for group_id, members in groups.items():
            group_records = tuple(by_record[identity] for identity in members)
            whole = _shard(scope, group_records)
            message = _render(_shard_payload(scope, whole, group_records), message_builder)
            group_hashes.append([group_id, whole.shard_id, _digest(message.text)])
            if not budget._fits(message):
                if not skip_oversized_groups:
                    if atomic_groups is None:
                        raise OversizedRecordError(members[0], message, budget)
                    raise OversizedGroupError(group_id, members, message, budget)
                excluded.append(ExcludedGroup(group_id, members, scope,
                    _digest(["atomic_group_v1", scope._payload(), group_id, whole.shard_id]),
                    message.char_count, message.byte_count))
                continue
            candidate = _shard(scope, tuple(sorted(pending + group_records, key=lambda record: record.record_id)))
            message = _render(_shard_payload(scope, candidate, candidate.records), message_builder)
            if pending and not budget._fits(message):
                shards.append(_shard(scope, pending))
                pending = group_records
            else:
                pending = candidate.records
        if pending:
            shards.append(_shard(scope, pending))
        # Bind cursors to the scoped plan and its complete rendered global context.
        message_hashes = []
        for shard in shards:
            message = _render(_shard_payload(scope, shard, shard.records), message_builder)
            if not budget._fits(message):
                raise MessageBudgetError(message, budget)
            message_hashes.append(_digest(message.text))
        generation = _digest(["automap_directory_v1", scope._payload(),
                              budget.max_chars, budget.max_bytes,
                              [shard.shard_id for shard in shards], message_hashes,
                              group_hashes, skip_oversized_groups, envelope_hash])
        tokens = tuple(_digest([generation, "directory_offset", offset]) for offset in range(len(shards)))
        object.__setattr__(self, "scope", scope)
        object.__setattr__(self, "generation", generation)
        object.__setattr__(self, "budget", budget)
        object.__setattr__(self, "_builder", message_builder)
        object.__setattr__(self, "_shards", tuple(shards))
        object.__setattr__(self, "_by_id", MappingProxyType({shard.shard_id: shard for shard in shards}))
        object.__setattr__(self, "atomic_groups", MappingProxyType(groups))
        object.__setattr__(self, "excluded_groups", tuple(excluded))
        object.__setattr__(self, "_records_by_id", MappingProxyType(by_record))
        object.__setattr__(self, "_excluded_hash", _digest([
            [item.scope_hash, item.char_count, item.byte_count, item.error_code] for item in excluded]))
        object.__setattr__(self, "_tokens", tokens)
        object.__setattr__(self, "_cursors", MappingProxyType({token: offset for offset, token in enumerate(tokens) if offset}))

    @property
    def complete_coverage(self) -> bool:
        """All input groups admitted to the plan; NOT proof of scan completion."""
        return not self.excluded_groups

    def _authorize(self, scope: SnapshotScope) -> None:
        if not isinstance(scope, SnapshotScope) or scope != self.scope:
            raise ScopeMismatchError("Unavailable owner/snapshot")

    def _checked(self, payload: dict[str, JSONValue]) -> BoundedMessage:
        message = _render(payload, self._builder)
        if not self.budget._fits(message):
            raise MessageBudgetError(message, self.budget)
        return message

    def directory(self, *, scope: SnapshotScope, cursor: str | None = None,
                  max_entries: int = 32) -> BoundedMessage:
        """Return only bounded shard descriptors, never a full record catalog.

        Cursors are fixed-size opaque keys into this immutable server-owned plan.
        Changing page size is safe: the cursor identifies the next exact shard,
        not a page number. ``complete`` means end of directory, not read coverage.
        """
        self._authorize(scope)
        _positive_int(max_entries, "max_entries")
        if max_entries > 128:
            raise ValueError("max_entries cannot exceed 128")
        start = 0
        if cursor is not None:
            if type(cursor) is not str or len(cursor) != 64 or cursor not in self._cursors:
                raise InvalidCursorError("Unknown or stale directory cursor")
            start = self._cursors[cursor]

        def payload(end: int) -> dict[str, JSONValue]:
            return {"operation": "directory", "scope": self.scope._payload(), "generation": self.generation,
                    "entries": [{"shard_id": shard.shard_id, "record_count": len(shard.records)}
                                for shard in self._shards[start:end]],
                    "total_shards": len(self._shards), "complete": end == len(self._shards),
                    "complete_coverage": self.complete_coverage,
                    "excluded_group_count": len(self.excluded_groups),
                    "excluded_record_count": sum(item.record_count for item in self.excluded_groups),
                    "excluded_groups_hash": self._excluded_hash,
                    "next_cursor": self._tokens[end] if end < len(self._shards) else None}

        if not self._shards:
            return self._checked(payload(0))
        result = None
        for end in range(start + 1, min(len(self._shards), start + max_entries) + 1):
            message = _render(payload(end), self._builder)
            if not self.budget._fits(message):
                if result is None:
                    raise MessageBudgetError(message, self.budget)
                break
            result = message
        assert result is not None
        return result

    def read_records(self, *, scope: SnapshotScope, record_ids: Iterable[str]) -> BoundedMessage:
        """Bounded exact API subset, including excluded records; NOT a model scan.

        No whole-store/group default, truncation, or implicit pagination. A caller
        must request fewer IDs if the complete serialized response cannot fit.
        An individually oversized record remains stored but cannot fit this API's
        budget either. This read does not contribute scan coverage or eligibility.
        """
        self._authorize(scope)
        if isinstance(record_ids, (str, bytes)):
            raise TypeError("record_ids must be an explicit iterable of exact IDs")
        requested = tuple(record_ids)
        for identity in requested:
            _identity(identity, "record_id")
        if not requested or len(set(requested)) != len(requested):
            raise ValueError("record_ids must be nonempty and unique")
        if set(requested) - self._records_by_id.keys():
            raise UnknownMemberError("Unknown snapshot record")
        return self._checked({"operation": "exact_records", "scope": self.scope._payload(),
                              "generation": self.generation,
                              "records": [self._records_by_id[identity]._payload() for identity in sorted(requested)]})

    def read_shard(self, *, scope: SnapshotScope, shard_id: str,
                   member_ids: Iterable[str] | None = None) -> BoundedMessage:
        """Read all records, or exact members; reject the entire invalid request."""
        self._authorize(scope)
        if type(shard_id) is not str or shard_id not in self._by_id:
            raise UnknownMemberError("Unknown snapshot shard")
        shard = self._by_id[shard_id]
        records = shard.records
        if member_ids is not None:
            if isinstance(member_ids, (str, bytes)):
                raise TypeError("member_ids must be an iterable of exact record IDs")
            requested = tuple(member_ids)
            for identity in requested:
                _identity(identity, "member_id")
            if not requested or len(set(requested)) != len(requested):
                raise ValueError("member_ids must be nonempty and unique")
            allowed = {record.record_id for record in records}
            if set(requested) - allowed:
                raise UnknownMemberError("Record is not a member of this shard")
            selected = set(requested)
            records = tuple(record for record in records if record.record_id in selected)
        return self._checked(_shard_payload(self.scope, shard, records))
