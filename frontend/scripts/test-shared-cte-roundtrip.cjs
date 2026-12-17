const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const path = require('node:path');
const {createLoader, root} = require('./integrated-test-loader.cjs');
const load = createLoader({'@/api/axiosInstance': {getApiErrorMessage:error=>String(error)}});
const {buildSqlUploadWorkspace} = load('features/sttm/mapping/sql-upload-workspace');
const {buildCompilerRelationGraph} = load('features/sttm/mapping/mapping-utils');
const {derivedParseDescriptors, selectedDerivedRelations} = load('features/sttm/shared/derived-source-closure');
const slice = load('features/sttm/store/sttm-builder-slice');
const sql = `WITH "Users" AS (SELECT ID AS "User ID" FROM DB.SRC.USERS)
SELECT a."User ID" AS OWNER_ID, "Created By"."User ID" AS CREATOR_ID
FROM "Users" a LEFT JOIN "Users" "Created By" ON a."User ID" = "Created By"."User ID"`;
const serviceRoot = path.resolve(root,'../../services/sttm-builder');
function python(code, data) {
  return JSON.parse(execFileSync(process.env.TASK2_PYTHON || 'python',['-c',`import sys,json; sys.path.insert(0,${JSON.stringify(serviceRoot)}); payload=json.load(sys.stdin)\n${code}`],
    {input:JSON.stringify(data),encoding:'utf8'}));
}
const parsed = python('from app.core.sql_parser import parse_sql_document\nprint(json.dumps(parse_sql_document(payload).to_dict()))',sql);
let state = slice.default(undefined,{type:'init'});
const workspace = buildSqlUploadWorkspace({asset_id:'asset',parsed_summary:parsed,import_preview:{sql}});
state = slice.default(state,slice.applyParsedSqlWorkspace(workspace));
assert.equal(state.derivedSources.length,3);
const ids = state.derivedSources.map(source=>source.id);
const definition = state.derivedSources.find(source=>!source.definitionSourceId);
assert.equal(definition.isSelected,false);
const graph = buildCompilerRelationGraph({sourceTables:[],derivedSources:state.derivedSources,relationships:state.relationships,mappings:state.mappings});
assert.deepEqual(graph.nodes.filter(node=>node.definition_relation_id).map(node=>node.alias),['a','"Created By"']);
assert.equal(graph.nodes.filter(node=>node.sql_text).length,1);
const snapshot = slice.snapshotFromState(state,'mapping');
let reopened = slice.default(undefined,slice.openSttmFromBackend.pending('request',{sttmId:'mapping',projectId:'project'}));
reopened = slice.default(reopened,slice.openSttmFromBackend.fulfilled({sttmId:'mapping',projectId:'project',detail:{
 latest_snapshot:JSON.parse(JSON.stringify(snapshot)),sources:[],mappings:[],sttm:{STTM_NAME:'Roundtrip'},
}},'request',{sttmId:'mapping',projectId:'project'}));
assert.deepEqual(reopened.derivedSources.map(source=>source.id),ids);
assert.deepEqual(reopened.derivedSources.map(source=>source.definitionSourceId),state.derivedSources.map(source=>source.definitionSourceId));
assert.deepEqual(reopened.derivedSources.map(source=>source.isSelected),[false,true,true]);
assert.deepEqual(reopened.derivedSources[0].queryScope,definition.queryScope);
assert.deepEqual(reopened.derivedSources[0].parentDerivedSourceIds,definition.parentDerivedSourceIds);
const descriptors = derivedParseDescriptors(reopened.derivedSources);
assert.equal(descriptors.length,1);
assert.equal(descriptors[0].relation_id,definition.id);
for (const surface of ['source','mapping']) {
 const document = python(`import app.api
from app.routers.derived_source import parse_derived_source
from app.schema.derived_source import DerivedSourceParseRequest
from app.core.mapping_sql import MappingSqlService
from app.schema.mapping_sql import MappingSqlParseRequest
if payload['surface']=='source':
 result=parse_derived_source(DerivedSourceParseRequest(sql=payload['sql'],existing_derived_sources=payload['descriptors']))
else:
 result=MappingSqlService(session=None,analyst_client=None).parse(MappingSqlParseRequest(sql=payload['sql'],current_workspace={'derived_sources':payload['descriptors']})).parsed_workspace['parsed_document']
print(json.dumps(result))`, {surface,sql,descriptors});
 const reapplied = buildSqlUploadWorkspace({asset_id:'new-asset',parsed_summary:document,import_preview:{sql}}, {existingDerivedSources:reopened.derivedSources});
 assert.deepEqual(reapplied.derivedSources.map(source=>source.id),ids,`${surface} identity roundtrip`);
 assert.deepEqual(reapplied.derivedSources.map(source=>source.isSelected),[false,true,true]);
 const changed = structuredClone(document);
 delete changed.ctes[0].existing_relation_id;
 changed.ctes[0].definition_sql += ' WHERE ID > 0';
 assert.throws(()=>buildSqlUploadWorkspace({asset_id:'changed',parsed_summary:changed,import_preview:{sql}},
  {existingDerivedSources:reopened.derivedSources}),/definition changed/);
}
const legacySnapshot = structuredClone(snapshot);
for (const source of legacySnapshot.derived_sources) {
 delete source.query_scope; delete source.definition_sql; delete source.parent_derived_source_ids;
}
let legacyState = slice.default(undefined,slice.openSttmFromBackend.pending('legacy',{sttmId:'mapping',projectId:'project'}));
legacyState = slice.default(legacyState,slice.openSttmFromBackend.fulfilled({sttmId:'mapping',projectId:'project',detail:{
 latest_snapshot:legacySnapshot,sources:[],mappings:[],sttm:{STTM_NAME:'Legacy'},
}},'legacy',{sttmId:'mapping',projectId:'project'}));
assert.deepEqual(legacyState.derivedSources[0].queryScope,definition.queryScope);
assert.equal(legacyState.derivedSources[0].definitionSql,definition.definitionSql);
for (const bad of [state.derivedSources.slice(1),state.derivedSources.map(source=>source.definitionSourceId?{...source,sqlText:'SELECT 1'}:source)]) {
 assert.throws(()=>selectedDerivedRelations(bad),/Invalid shared/);
}
const dependent = {...definition,id:'dependent',isSelected:false,parentDerivedSourceIds:[]};
assert.deepEqual(selectedDerivedRelations([...state.derivedSources.map(source=>source.id===definition.id
 ? {...source,parentDerivedSourceIds:['dependent']}:source),dependent]).map(source=>source.id),['dependent',...ids]);
console.log('PASS 8 integrated CTE groups: import, graph, quoted aliases, save/reopen, both parser surfaces, invalid bindings, dependencies');
const test = require('node:test');
for (const aliases of [['"a"','"A"'],['cte_users','b']]) {
 test(`actual parser/workspace/Redux/compiler preserves occurrence aliases ${aliases.join(', ')}`,()=>{
  const query=`WITH "Users" AS (SELECT ID FROM DB.SRC.USERS) SELECT ${aliases[0]}.ID AS OWNER_ID, ${aliases[1]}.ID AS CREATOR_ID FROM "Users" ${aliases[0]} LEFT JOIN "Users" ${aliases[1]} ON ${aliases[0]}.ID = ${aliases[1]}.ID`;
  const document=python('from app.core.sql_parser import parse_sql_document\nprint(json.dumps(parse_sql_document(payload).to_dict()))',query);
  const workspace=buildSqlUploadWorkspace({asset_id:'case-sensitive',parsed_summary:document,import_preview:{sql:query}});
  const builder=slice.default(undefined,slice.applyParsedSqlWorkspace(workspace));
  const graph=buildCompilerRelationGraph({sourceTables:[],derivedSources:builder.derivedSources,relationships:builder.relationships,mappings:builder.mappings});
  const compiled=python(`from app.core.mapping_sql import MappingSqlService
from app.schema.mapping_sql import MappingSqlCompileRequest
from sqlglot import parse_one
result=MappingSqlService(session=None,analyst_client=None).compile(MappingSqlCompileRequest.model_validate(payload))
query=parse_one(result.preview_sql,read='snowflake')
print(json.dumps({'sql':result.preview_sql,'aliases':[query.args['from_'].this.args['alias'].this.sql(),query.args['joins'][0].this.args['alias'].this.sql()], 'projections':[item.this.sql() for item in query.expressions], 'ctes':len(query.args['with_'].expressions)}))`,{
   relation_graph:graph,driving_relation_id:builder.drivingTableId,validate_with_explain:false,
   mappings:aliases.map((alias,index)=>({target_column:index?'CREATOR_ID':'OWNER_ID',source_columns:[`${alias}.ID`]})),
  });
  assert.deepEqual(compiled.aliases,aliases,compiled.sql);
  assert.deepEqual(compiled.projections,aliases.map(alias=>`${alias}.ID`),compiled.sql);
  assert.equal(compiled.ctes,1,compiled.sql);
 });
}
