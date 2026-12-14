import pytest

from app.core.exceptions import SemanticAssetNotFoundError
from app.core.workspace_derived_sources import derived_revision_fingerprint, resolve_derived_closure
from app.schema.workspace_context import WorkspaceDerivedSourceRef


def source(source_id, *, parents=(), selected=True, meaning="Legacy key"):
    return WorkspaceDerivedSourceRef.model_validate({
        "id": source_id, "name": source_id, "sql_text": "SELECT ID FROM DB.S.A",
        "is_selected": selected, "table_ids": ["DB.S.A"], "parent_derived_source_ids": list(parents),
        "column_semantics": [{"name": "ID", "business_meaning": meaning}],
        "output_columns": [{"name": "ID", "data_type": "NUMBER"}],
    })


def test_workspace_only_closure_uses_snapshot_without_catalog_write():
    def no_lookup(ids):
        raise AssertionError(f"Unexpected catalog lookup: {ids}")
    records = resolve_derived_closure(["final"], [source("final", parents=["base"]), source("base", selected=False)], no_lookup, "p1")
    assert [record.derived_source_id for record in records] == ["base", "final"]
    assert records[1].semantic_projection["semantic_source"] == "workspace_snapshot"
    assert records[0].column_semantics[0]["business_meaning"] == "Legacy key"


def test_missing_or_cyclic_dependencies_are_not_silently_omitted():
    with pytest.raises(SemanticAssetNotFoundError, match="missing or not accessible"):
        resolve_derived_closure(["final"], [source("final", parents=["missing"])], lambda ids: [], "p1")
    with pytest.raises(SemanticAssetNotFoundError, match="Cyclic"):
        resolve_derived_closure(["final"], [source("final", parents=["base"]), source("base", parents=["final"])], lambda ids: [], "p1")


def test_dependency_meanings_change_content_fingerprint():
    original = resolve_derived_closure(["final"], [source("final", parents=["base"]), source("base")], lambda ids: [], "p1")
    changed = resolve_derived_closure(["final"], [source("final", parents=["base"]), source("base", meaning="Account key")], lambda ids: [], "p1")
    assert derived_revision_fingerprint(original) != derived_revision_fingerprint(changed)
    assert derived_revision_fingerprint(original) == derived_revision_fingerprint(list(reversed(original)))


def test_saved_dependency_is_project_scoped():
    saved = resolve_derived_closure(["saved"], [source("saved")], lambda ids: [], "p2")[0]
    with pytest.raises(SemanticAssetNotFoundError, match="this project"):
        resolve_derived_closure(["saved"], [], lambda ids: [saved], "p1")


def test_workspace_sql_must_match_declared_physical_inventory():
    outside = source("cte").model_copy(update={"sql_text": "SELECT ID FROM OTHER.S.SECRET"})
    with pytest.raises(SemanticAssetNotFoundError, match="source inventory"):
        resolve_derived_closure(["cte"], [outside], lambda ids: [], "p1")


def test_nested_cte_physical_relation_is_not_checked_against_parent_inventory():
    """A CTE's self-contained SQL legitimately inlines its own ancestor CTEs so it
    can run standalone (query_scope_contract.py). A physical table used only
    inside an ancestor's own body (e.g. SOURCE -> BillingAddress -> ADDRESSES)
    must be validated against BillingAddress's own inventory, not SOURCE's."""
    billing_address = WorkspaceDerivedSourceRef.model_validate({
        "id": "billing_address", "name": "BillingAddress",
        "sql_text": (
            "WITH BillingAddress AS ("
            " SELECT ad.contact_id AS contact_id, ad.address_line_1 AS address_line_1"
            " FROM FFP_HDP_DLAB_DB_DEV.SCH_EVERNEST_HH_SOURCE.ADDRESSES ad"
            " WHERE ad.deleted = 0 AND ad.is_primary = 1"
            " QUALIFY ROW_NUMBER() OVER (PARTITION BY ad.contact_id ORDER BY ad.id) = 1"
            ")"
            " SELECT * FROM BillingAddress"
        ),
        "table_ids": [], "base_source_tables": [
            {"database": "FFP_HDP_DLAB_DB_DEV", "schema": "SCH_EVERNEST_HH_SOURCE", "table": "ADDRESSES"},
        ],
        "output_columns": [{"name": "address_line_1", "data_type": "VARCHAR"}],
    })
    source_cte = WorkspaceDerivedSourceRef.model_validate({
        "id": "source", "name": "SOURCE", "parent_derived_source_ids": ["billing_address"],
        "sql_text": (
            "WITH BillingAddress AS ("
            " SELECT ad.contact_id AS contact_id, ad.address_line_1 AS address_line_1"
            " FROM FFP_HDP_DLAB_DB_DEV.SCH_EVERNEST_HH_SOURCE.ADDRESSES ad"
            " WHERE ad.deleted = 0 AND ad.is_primary = 1"
            " QUALIFY ROW_NUMBER() OVER (PARTITION BY ad.contact_id ORDER BY ad.id) = 1"
            "),"
            " SOURCE AS ("
            " SELECT c.id AS id, b.address_line_1 AS address_line_1"
            " FROM FFP_HDP_DLAB_DB_DEV.SCH_EVERNEST_HH_SOURCE.CONTACTS c"
            " LEFT JOIN BillingAddress b ON b.contact_id = c.id"
            ")"
            " SELECT * FROM SOURCE"
        ),
        "table_ids": [], "base_source_tables": [
            {"database": "FFP_HDP_DLAB_DB_DEV", "schema": "SCH_EVERNEST_HH_SOURCE", "table": "CONTACTS"},
        ],
        "output_columns": [{"name": "id", "data_type": "NUMBER"}],
    })
    records = resolve_derived_closure(
        ["source"], [source_cte, billing_address], lambda ids: [], "p1",
    )
    assert [record.derived_source_id for record in records] == ["billing_address", "source"]


def test_nested_cte_fix_still_rejects_genuinely_unauthorized_relation():
    """A physical relation directly inside the item's own body (not inside an
    ancestor CTE) that is absent from its own declared inventory must still raise."""
    bad_source = WorkspaceDerivedSourceRef.model_validate({
        "id": "source", "name": "SOURCE",
        "sql_text": (
            "WITH SOURCE AS ("
            " SELECT c.id AS id, z.name AS name"
            " FROM FFP_HDP_DLAB_DB_DEV.SCH_EVERNEST_HH_SOURCE.CONTACTS c"
            " LEFT JOIN FFP_HDP_DLAB_DB_DEV.SCH_EVERNEST_HH_SOURCE.UNRELATED_TABLE z ON z.contact_id = c.id"
            ")"
            " SELECT * FROM SOURCE"
        ),
        "table_ids": [], "base_source_tables": [
            {"database": "FFP_HDP_DLAB_DB_DEV", "schema": "SCH_EVERNEST_HH_SOURCE", "table": "CONTACTS"},
        ],
        "output_columns": [{"name": "id", "data_type": "NUMBER"}],
    })
    with pytest.raises(SemanticAssetNotFoundError, match="source inventory"):
        resolve_derived_closure(["source"], [bad_source], lambda ids: [], "p1")


def test_bundle_selection_identity_includes_derived_revision():
    from app.core.semantic_context import SemanticContextService
    service = SemanticContextService.__new__(SemanticContextService)
    args = dict(selected_source_tables=[], selected_derived_sources=["final"], target_table=None)
    assert service._bundle_selection_key(**args, derived_revision="v1") != service._bundle_selection_key(**args, derived_revision="v2")