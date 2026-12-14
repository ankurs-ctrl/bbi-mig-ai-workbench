import pytest
from sqlglot import parse_one

from app.core.query_scope_contract import editable_scope_contract, query_scope_contract, replace_scope_definition
from app.core.sql_parser import parse_sql_document


@pytest.fixture
def derived_routes():
    # Load the application's router registry in its production import order.
    import app.api
    from app.routers import derived_source
    return derived_source


def test_cte_wrapper_contains_only_transitive_dependencies():
    parsed = parse_sql_document("""
        WITH unused AS (SELECT x FROM D.S.X),
             base AS (SELECT id FROM D.S.A WHERE active = TRUE),
             final AS (SELECT id FROM base)
        SELECT id FROM final
    """)
    final = next(cte for cte in parsed.ctes if cte.name == "final")
    assert final.definition_sql == "SELECT id FROM base"
    assert "unused" not in final.sql_text
    assert "base AS" in final.sql_text
    assert "WHERE active = TRUE" in final.sql_text


def test_scope_predicates_are_complete_and_not_relocated():
    query = parse_one("""
        WITH b AS (SELECT a.id FROM D.S.A a LEFT JOIN D.S.B b
                   ON a.id = b.id OR (a.ts > b.ts AND b.active = TRUE)
                   WHERE a.active = TRUE QUALIFY ROW_NUMBER() OVER (PARTITION BY a.id ORDER BY a.ts) = 1)
        SELECT b.id FROM b JOIN D.S.C c ON b.id = c.id WHERE c.ready = TRUE
    """, read="snowflake")
    contract = query_scope_contract(query, "s")
    inner = next(scope for scope in contract["scopes"] if scope["name"] == "b")
    outer = contract["scopes"][-1]
    assert " OR " in inner["joins"][0]["predicate"]
    assert "a.ts > b.ts" in inner["joins"][0]["predicate"]
    assert inner["clauses"]["qualify"].startswith("QUALIFY")
    assert outer["clauses"]["where"] == "WHERE c.ready = TRUE"
    assert len(outer["joins"]) == 1
    assert inner["joins"][0]["structured"] is None
    assert outer["joins"][0]["structured"]["conditions"][0]["operator"] == "="


@pytest.mark.parametrize("join_type", ["INNER", "LEFT", "RIGHT", "FULL"])
def test_complete_pair_predicates_are_editable(join_type):
    scope = editable_scope_contract(f'SELECT a.ID FROM D.S.A a {join_type} JOIN D.S.B b ON (b.ID = a.ID AND b.TS > a.TS)', '')
    join = scope['joins'][0]
    assert join['structured']['conditions'] == [
        {'left_column': 'ID', 'operator': '=', 'right_column': 'ID'},
        {'left_column': 'TS', 'operator': '<', 'right_column': 'TS'},
    ]
    assert join['structured']['right_relation_id'] == join['right_relation_id']


@pytest.mark.parametrize('predicate', ['a.ID=b.ID OR a.TS=b.TS', 'a.ID=b.ID AND b.ACTIVE=TRUE', 'COALESCE(a.ID,0)=b.ID', 'ID=b.ID'])
def test_partial_pair_extraction_never_enables_visual_editing(predicate):
    scope = editable_scope_contract(f'SELECT a.ID FROM D.S.A a LEFT JOIN D.S.B b ON {predicate}', '')
    assert scope['joins'][0]['structured'] is None
    assert scope['joins'][0]['predicate']


def test_pair_conditions_preserve_quoted_identifiers():
    scope = editable_scope_contract('SELECT "a"."Id" FROM D.S.A "a" JOIN D.S.B "b" ON "a"."Id"="b"."Id"', '')
    assert scope['joins'][0]['structured']['conditions'][0]['left_column'] == '"Id"'


def test_outer_projection_is_not_scalar_subquery_projection():
    parsed = parse_sql_document("SELECT a.id AS ID, (SELECT MAX(b.amount) FROM D.S.B b) AS AMOUNT FROM D.S.A a")
    assert [column.target_alias for column in parsed.column_mappings] == ["ID", "AMOUNT"]


def test_self_join_preserves_two_relation_instances():
    scopes = query_scope_contract(parse_one("SELECT a.id FROM D.S.T a LEFT JOIN D.S.T b ON a.parent = b.id"), "s")["scopes"]
    assert len({item["relation_instance_id"] for item in scopes[0]["relations"]}) == 2


def test_relation_reference_preserves_derived_subquery_parentheses_and_alias():
    scope = editable_scope_contract('SELECT q.ID FROM (SELECT ID FROM D.S.A WHERE ID > 1) AS q', 'unused')
    assert scope['relations'][0]['sql'] == '(SELECT ID FROM D.S.A WHERE ID > 1) AS q'
    assert scope['relations'][0]['alias_sql'] == 'q'


def test_nested_cte_names_have_distinct_scope_identity():
    parsed = parse_sql_document("WITH b AS (SELECT id FROM D.S.A), f AS (WITH b AS (SELECT id FROM D.S.B) SELECT id FROM b) SELECT id FROM f")
    same_named = [cte for cte in parsed.ctes if cte.name == "b"]
    assert len({cte.scope_id for cte in same_named}) == 2
    final = next(cte for cte in parsed.ctes if cte.name == "f")
    assert "D.S.A" not in final.sql_text


def test_recursive_cte_has_explicit_diagnostic_and_preserves_definition():
    parsed = parse_sql_document("WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 3) SELECT n FROM seq")
    cte = parsed.ctes[0]
    assert "UNION ALL" in cte.definition_sql
    assert "recursive_dependency" in cte.scope_contract["diagnostics"]
    assert cte.sql_text is None


def test_long_predicates_are_never_prefix_clipped():
    predicates = " OR ".join(f"a.id = b.id + {index}" for index in range(150))
    parsed = parse_sql_document(f"SELECT a.id FROM D.S.A a LEFT JOIN D.S.B b ON {predicates}")
    assert "b.id + 149" in parsed.join_patterns[0].condition


def test_scope_edit_preserves_dependency_and_outer_filter():
    sql = "WITH a AS (SELECT id FROM D.S.A WHERE valid=TRUE), b AS (SELECT id FROM a WHERE id>1) SELECT id FROM b WHERE id<10"
    scope = next(item for item in query_scope_contract(parse_one(sql), "statement:0")["scopes"] if item["name"] == "b")
    result = replace_scope_definition(sql, scope["scope_id"], "SELECT id FROM a WHERE id>2")
    assert "valid = TRUE" in result
    assert "id > 2" in result
    assert "id < 10" in result


def test_scope_keeps_projection_shape_and_quoted_identity():
    scope = editable_scope_contract('SELECT DISTINCT a."Id" AS "Key", UPPER(a."Name") AS CLEAN, a.* FROM "Db.X"."Sch"."T" a', 'unused')
    assert scope["clauses"]["distinct"] == "DISTINCT"
    assert scope["relations"][0]["identifier_parts"][0] == {"name": "Db.X", "quoted": True}
    assert scope["outputs"][0]["direct_column"]["quoted"] is True
    assert scope["outputs"][1]["direct_column"] is None
    assert scope["outputs"][1]["source_columns"][0]["name"] == "Name"
    assert scope["outputs"][2]["plain_star"] is True
    assert scope["outputs"][2]["star_qualifier"] == "a"


def test_owned_scope_does_not_discard_outer_predicates():
    sql = "WITH prep AS (SELECT id FROM D.S.A) SELECT * FROM prep WHERE id > 5"
    assert editable_scope_contract(sql, "prep")["kind"] == "query"
    assert editable_scope_contract(sql.replace(" WHERE id > 5", ""), "prep")["kind"] == "cte"


@pytest.mark.parametrize("sql", ["DELETE FROM D.S.A", "SELECT 1; SELECT 2", "SELECT FROM"])
def test_parse_endpoint_rejects_nonquery_or_invalid_sql(sql, derived_routes):
    from fastapi import HTTPException
    from app.schema.derived_source import DerivedSourceParseRequest
    with pytest.raises(HTTPException) as caught:
        derived_routes.parse_derived_source(DerivedSourceParseRequest(sql=sql))
    assert caught.value.status_code == 422


def test_parse_and_render_endpoints_round_trip_without_session(derived_routes):
    from app.schema.derived_source import DerivedSourceParseRequest, DerivedSourceRenderRequest
    sql = "WITH prep AS (SELECT a.id FROM D.S.A a LEFT JOIN D.S.B b ON a.id=b.id OR b.id IS NULL) SELECT * FROM prep"
    parsed = derived_routes.parse_derived_source(DerivedSourceParseRequest(sql=sql))
    scope = next(item for item in parsed["query_scopes"] if item["name"] == "prep")
    result = derived_routes.render_derived_source(DerivedSourceRenderRequest(sql=sql, scope_id=scope["scope_id"],
        expected_definition_hash=scope["definition_hash"],
        definition_sql=scope["definition_sql"] + " WHERE a.id > 3"))
    assert "OR b.id IS NULL" in result["sql_text"]
    assert "a.id > 3" in result["sql_text"]


def test_selection_parse_reuses_only_proven_outer_envelope(derived_routes):
    from app.schema.derived_source import DerivedSourceParseRequest
    original = 'WITH jimshh AS (SELECT a.ID AS LegacyCRMID FROM D.S.A a WHERE a.ACTIVE = TRUE) SELECT * FROM jimshh'
    request = DerivedSourceParseRequest(sql=f'WITH cte_jimshh AS ({original}) SELECT * FROM cte_jimshh',
        existing_derived_sources=[{'relation_id': 'derived-stable', 'alias': 'cte_jimshh', 'sql_text': original}])
    result = derived_routes.parse_derived_source(request)
    wrapper = next(cte for cte in result['ctes'] if cte['name'] == 'cte_jimshh')
    assert wrapper['existing_relation_id'] == 'derived-stable'
    changed = request.model_copy(update={'sql': request.sql.replace('TRUE', 'FALSE')})
    result = derived_routes.parse_derived_source(changed)
    assert all(not cte.get('existing_relation_id') for cte in result['ctes'])
    renamed_outputs = request.model_copy(update={'sql': request.sql.replace('cte_jimshh AS', 'cte_jimshh(other) AS')})
    assert all(not cte.get('existing_relation_id') for cte in derived_routes.parse_derived_source(renamed_outputs)['ctes'])


def test_real_parser_frontend_reducer_render_roundtrip(derived_routes):
    import json
    import shutil
    import subprocess
    from pathlib import Path
    from app.schema.derived_source import DerivedSourceParseRequest
    node = shutil.which('node')
    root = Path(__file__).resolve().parents[5]
    script = root / 'frontend/scripts/test-upload-workflow.cjs'
    if not node or not (root / 'frontend/node_modules/typescript').exists():
        pytest.skip('Frontend Node dependencies required for cross-runtime integration')
    original = 'WITH jimshh AS (SELECT a.ID AS LegacyCRMID FROM D.S.A a WHERE a.ACTIVE = TRUE) SELECT * FROM jimshh'
    source = {'id':'sql-cte:source-701:jimshh','sourceName':'jimshh','sqlText':original,
              'isSelected':True,'joins':[],'filters':[],'columns':[],
              'queryScope':{'name':'jimshh'},'parentDerivedSourceIds':[],
              'generatedByRequestId':'retained-evidence'}
    state = {'sources':[],'targets':[],'sourceDatabases':[],'targetDatabases':[],
             'derivedSources':[source],'mappings':[{'id':'manual','expression':"'FPT_DYN_' || ACCOUNTS.ID"}]}
    sql = f'WITH cte_jimshh AS ({original}) SELECT * FROM cte_jimshh'
    for _ in range(3):
        parsed = derived_routes.parse_derived_source(DerivedSourceParseRequest(sql=sql,
            existing_derived_sources=[{'relation_id':source['id'],'alias':'cte_jimshh','sql_text':original}]))
        completed = subprocess.run([node,str(script),'--parser-roundtrip'],
            input=json.dumps({'parsed':parsed,'state':state}),text=True,capture_output=True,check=True)
        result = json.loads(next(line.split(':',1)[1] for line in completed.stdout.splitlines() if line.startswith('ROUNDTRIP_RESULT:')))
        state = result['state']
        assert result['sql'] == sql
        assert len(state['derivedSources']) == 1
        assert state['derivedSources'][0]['generatedByRequestId'] == 'retained-evidence'
        assert state['mappings'][0]['expression'] == "'FPT_DYN_' || ACCOUNTS.ID"


@pytest.mark.parametrize('declaration,reference,expected_bound', [
    ('MixedName', 'MIXEDNAME', True),
    ('MixedName', 'mixedname', True),
    ('"MIXEDNAME"', 'mixedname', True),
    ('"MixedName"', '"MixedName"', True),
    ('"MixedName"', 'MIXEDNAME', False),
    ('MixedName', 'D.S.MIXEDNAME', False),
])
def test_snowflake_scope_binding_preserves_original_sql(declaration, reference, expected_bound):
    query = parse_one(f'WITH {declaration} AS (SELECT "Id" FROM D.S.A) '
                      f'SELECT "Id" FROM {reference}', read='snowflake')
    original = query.sql(dialect='snowflake')
    contract = query_scope_contract(query, 's')
    outer = contract['scopes'][-1]
    relation = outer['relations'][0]
    assert bool(relation['source_scope_id']) is expected_bound
    assert query.sql(dialect='snowflake') == original
    assert outer['definition_sql'] == original
    assert relation['sql'] == reference
    assert outer['outputs'][0]['sql'] == '"Id"'


def test_mixed_case_scope_shadowing_and_dependency_closure():
    parsed = parse_sql_document('WITH Base AS (SELECT ID FROM D.S.A), '
                               'Final AS (WITH bASe AS (SELECT ID FROM D.S.B), '
                               'Next AS (SELECT ID FROM BASE) SELECT ID FROM NEXT) '
                               'SELECT ID FROM FINAL')
    final = next(cte for cte in parsed.ctes if cte.name == 'Final')
    nested = next(cte for cte in parsed.ctes if cte.name == 'bASe')
    dependent = next(cte for cte in parsed.ctes if cte.name == 'Next')
    assert dependent.scope_contract['relations'][0]['source_scope_id'] == nested.scope_id
    assert 'D.S.A' not in final.sql_text
    assert 'D.S.B' in final.sql_text
    assert 'bASe AS' in dependent.sql_text
    assert 'D.S.A' not in dependent.sql_text
    assert parsed.query_scopes[-1]['relations'][0]['source_scope_id'] == final.scope_id


def test_case_folded_predicate_qualifiers_keep_all_referenced_instances():
    scope = editable_scope_contract('SELECT a.ID FROM D.S.A a LEFT JOIN D.S.B b '
                                    'ON A.ID = B.ID OR B.ID IS NULL', '')
    join = scope['joins'][0]
    assert join['referenced_relation_ids'] == [relation['relation_instance_id'] for relation in scope['relations']]
    assert join['predicate'] == 'A.ID = B.ID OR B.ID IS NULL'
    assert join['structured'] is None


def test_scope_edit_rejects_stale_definition():
    scope = editable_scope_contract("SELECT ID FROM D.S.A WHERE ID > 1", "unused")
    with pytest.raises(ValueError, match="changed"):
        replace_scope_definition("SELECT ID FROM D.S.A WHERE ID > 2", scope["scope_id"],
            "SELECT ID FROM D.S.A WHERE ID > 3", scope["definition_hash"])


def test_render_endpoint_rejects_stale_scope_without_mutation(derived_routes):
    from fastapi import HTTPException
    from app.schema.derived_source import DerivedSourceRenderRequest
    scope = editable_scope_contract("SELECT id FROM D.S.A", "unused")
    with pytest.raises(HTTPException) as caught:
        derived_routes.render_derived_source(DerivedSourceRenderRequest(
            sql="SELECT id FROM D.S.B", scope_id=scope["scope_id"],
            expected_definition_hash=scope["definition_hash"], definition_sql="SELECT id FROM D.S.C"))
    assert caught.value.status_code == 422


def test_bound_variables_agree_in_body_scope_and_executable_wrapper():
    parsed = parse_sql_document("SET cutoff = 3; WITH prep AS (SELECT id FROM D.S.A WHERE id > $cutoff) SELECT * FROM prep")
    cte = parsed.ctes[0]
    scope = next(item for item in parsed.query_scopes if item["name"] == "prep")
    assert "$cutoff" not in cte.sql_text.lower()
    assert cte.definition_sql == cte.scope_contract["definition_sql"] == scope["definition_sql"]
    assert scope["clauses"]["where"] == "WHERE id > 3"


def test_set_tokenization_ignores_literals_and_comment_assignments():
    parsed = parse_sql_document("-- SET fake = 1;\nSET label = 'a;b'; SET cutoff = 3; SELECT '$cutoff; SET fake = 2;' AS TXT, $label AS LABEL FROM D.S.A WHERE ID > $cutoff")
    assert parsed.variables == {"CUTOFF": "3", "LABEL": "a;b"}
    assert "'$cutoff; SET fake = 2;'" in parsed.preview_sql
    assert "'a;b' AS LABEL" in parsed.preview_sql


def test_mapping_parser_supplies_same_document_as_upload():
    from app.core.mapping_sql import MappingSqlService
    from app.schema.mapping_sql import MappingSqlParseRequest
    class Query:
        def collect(self):
            return []
    class Session:
        def sql(self, query):
            return Query()
    sql = "WITH prep AS (SELECT id FROM D.S.A WHERE id > 0) SELECT prep.id FROM prep LEFT JOIN D.S.B b ON prep.id=b.id OR b.id IS NULL"
    response = MappingSqlService(session=Session(), analyst_client=None).parse(MappingSqlParseRequest(sql=sql))
    document = response.parsed_workspace["parsed_document"]
    assert document["query_scopes"] == parse_sql_document(sql).to_dict()["query_scopes"]
    assert document["ctes"][0]["definition_sql"] == "SELECT id FROM D.S.A WHERE id > 0"