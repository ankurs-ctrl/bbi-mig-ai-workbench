// Synthetic UI/service fixtures; executes actual thunk and reducers, no browser or live Snowflake.
const assert = require('node:assert/strict');
const test = require('node:test').test;
const ts = require('typescript');
const h = require('./test-automap-preservation.cjs');
const {helpers, reducer, blank, imported, stateFor, response, direct} = h;
const begin = (state, options) => reducer(h.pendingReducer)(state, {meta:{requestId:'run-one',arg:options}});
const pending = () => stateFor(blank('NAME'),blank('NEW'));

for (const checked of [['NAME'],['NAME','NEW']]) test(`checked pending scope: ${checked}`, () => {
  const state = pending(); state.selectedMappingIds = checked;
  const scope = helpers.autoMapScope(state);
  assert.deepEqual(scope.names,checked); assert.equal(scope.mode,'preserve_and_complete');
  assert.deepEqual(scope.existing,[]);
  begin(state);
  assert.deepEqual(state.mappings.filter(row=>row.status==='PROCESSING').map(row=>row.targetColumn),checked);
});

test('no selection reevaluates all; explicit retry ignores current checkbox selection', () => {
  const state = pending(); assert.deepEqual(helpers.autoMapScope(state).names,['NAME','NEW']);
  assert.equal(helpers.autoMapScope(state).mode,'reeval_all');
  assert.deepEqual(helpers.autoMapScope(state).existing,[]);
  state.mappings[1].transformationClassification='unresolved'; state.selectedMappingIds=['NAME'];
  assert.deepEqual(helpers.autoMapScope(state,{action:'retry_unresolved'}).names,['NEW']);
  assert.equal(helpers.autoMapScope(state,{action:'retry_unresolved'}).mode,'preserve_and_complete');
});

test('invalid or stale checkbox IDs fail before a request', () => {
  const state=pending(); state.selectedMappingIds=['deleted-row'];
  assert.throws(()=>helpers.autoMapScope(state),/stale/);
  begin(state); assert.equal(state.mappings.some(row=>row.status==='PROCESSING'),false);
});

test('checked existing definitions are replacements for review, never automatic overwrites', () => {
  const original={...imported(),manuallySaved:true}; const state=stateFor(structuredClone(original),blank('NEW'));
  state.selectedMappingIds=['NAME']; begin(state);
  const proposal=response(direct); proposal.result.mappings.NEW=direct;
  helpers.applyAutoMapResponseToState(state,proposal);
  assert.deepEqual(state.mappings[0],original);
  assert.equal(state.pendingAiMappingReviews.length,1);
  assert.deepEqual(state.pendingAiMappingReviews[0].sourceAttributes,['src.NewName']);
  assert.equal(state.mappings[1].sourceColumn,null);
  assert.equal(state.mappingSuggestions.some(row=>row.targetAttribute==='NEW'),false);
});

test('explicit reevaluate all scopes every row but retains existing work', () => {
  const state=stateFor(imported(),blank('NEW')); state.selectedMappingIds=['NAME'];
  const scope=helpers.autoMapScope(state,{action:'reeval_all'});
  assert.equal(scope.mode,'reeval_all'); assert.deepEqual(scope.names,['NAME','NEW']);
  begin(state,{action:'reeval_all'}); helpers.applyAutoMapResponseToState(state,response(direct));
  assert.equal(state.mappings[0].expression,imported().expression);
  assert.equal(state.pendingAiMappingReviews.length,1);
});

test('later manual edits invalidate reevaluation proposals and their eventual acceptance', () => {
  const state=stateFor(imported()); state.selectedMappingIds=['NAME']; begin(state);
  helpers.applyAutoMapResponseToState(state,response(direct)); const review=state.pendingAiMappingReviews[0];
  state.mappings[0].expression='src.UserEdit';
  assert.equal(helpers.autoMapReviewIsCurrent(state,state.mappings[0],review),false);
  state.pendingAiMappingReviews=[]; helpers.applyAutoMapResponseToState(state,response(direct));
  assert.equal(state.mappings[0].expression,'src.UserEdit'); assert.equal(state.pendingAiMappingReviews.length,0);
});

for (const [name,change] of [
  ['authored SQL',s=>s.mappingSql='SELECT changed'],

  ['join predicate',s=>s.relationships=[{additionalPredicate:'a.ID=b.ID AND b.ACTIVE=1'}]],
  ['filter',s=>s.sourceFilterSql='a.ACTIVE=1'],
  ['source membership',s=>s.sources=[{qualifiedName:'D.S.OTHER',isSelected:true}]],
  ['CTE output',s=>s.derivedSources=[{id:'cte',isSelected:true,sqlText:'SELECT 2 AS "New"',columns:[{name:'New'}]}]],

  ['business rule',s=>s.mappingIntent={business_goal:'Use the approved new population rule'}],
]) test(`shared ${name} changes fence active results`, () => {
  const state=pending(); begin(state); change(state); const before=structuredClone(state.mappings);
  helpers.applyAutoMapResponseToState(state,response(direct));
  assert.deepEqual(state.mappings,before); assert.equal(state.mappingSuggestions.length,0);
  assert.match(state.errorState.autoMap,/held/);
});

test('authored SQL representations invalidate evidence while compiled output alone does not', () => {
  const fn=h.compile(`${h.functions(h.slice,['stablePreparedContextValue','compactPreparedContextHash','preparedWorkspaceSnapshot'])}; return preparedWorkspaceSnapshot;`);
  const workspace={compiled_mapping_sql:'',raw_mapping_sql:'SELECT first',mapping_sql:'SELECT display'};
  const before=fn(workspace).dependencyHash;
  assert.notEqual(fn({...workspace,raw_mapping_sql:'SELECT second'}).dependencyHash,before);
  assert.notEqual(fn({...workspace,mapping_sql:'SELECT other'}).dependencyHash,before);
  assert.equal(fn({...workspace,compiled_mapping_sql:'SELECT compiled'}).dependencyHash,before);
});

let semanticReducer,condition;
function visit(node){
  if(ts.isPropertyAssignment(node)&&node.name.getText(h.slice)==='autoMapSemanticPrepared')semanticReducer=node.initializer.getText(h.slice);
  if(ts.isVariableDeclaration(node)&&node.name.getText(h.slice)==='runAutoMap') condition=node.initializer.arguments[2].properties[0].initializer.getText(h.slice);
  ts.forEachChild(node,visit);
}
visit(h.slice);

test('a second click cannot create another active job',()=>{
  const check=h.compile(`return (${condition});`);
  assert.equal(check(undefined,{getState:()=>({sttmBuilder:{mappingLoading:true}})}),false);
  assert.equal(check(undefined,{getState:()=>({sttmBuilder:{mappingLoading:false}})}),true);
});

function harness({change,valuesChange=false,options,advanced=true}={}){
  const state={...pending(),sources:[{tableId:'D.S.SOURCE',tableName:'SOURCE',qualifiedName:'D.S.SOURCE',isSelected:true}],targets:[{qualifiedName:'D.T.TARGET',isSelected:true}],
    derivedSources:[],sourceAttributeGroups:[{columns:[{name:'Name'}]}],
    targetAttributeGroup:{qualifiedName:'D.T.TARGET',columns:[{name:'NAME'},{name:'NEW'}]},
    semanticBundleId:'bundle',semanticContextItems:[{}],relationships:[],activeSttmId:'one',activeProjectId:'project'};
  state.semanticDependencySignature=helpers.autoMapSourceInputs(state);
  if(options?.checked)state.selectedMappingIds=options.checked;
  begin(state,options);
  const requests=[],applied=[];let valueReads=0;
  const creator=type=>payload=>({type,payload});
  const resultResponse=response(direct);resultResponse.result.mappings.NEW=direct;
  const thunk=h.compile(`return (${h.thunkSource});`,{
    ...helpers,resolveSelectedSourceTables:s=>s.sources,resolveSelectedTargetTable:s=>s.targets[0],
    makeTableRef:q=>{const[database,schema,table]=q.split('.');return{database,schema,table};},
    estimateAutoMapComplexity:()=>0,autoMapBatchesInitialized:creator('initialized'),autoMapStreamStatus:creator('status'),
    autoMapSemanticPrepared:creator('semantic-prepared'),autoMapBatchStarted:creator('started'),autoMapBatchApplied:creator('applied'),
    getSelectedDerivedSourceIds:()=>[],listProjectAttributes:async()=>[{name:'FirmID',value:valuesChange&&++valueReads>=3?'new':'old'}],
    preparedContextService:{prepare:async()=>({workspace_context_id:'prepared',workspace_context_hash:'prepared-hash',status:'ready'})},
    applyPreparedWorkspaceContext:()=>({type:'prepared-context'}),
    snapshotFromState:()=>({mapping_rows:[],raw_mapping_sql:state.mappingSql}),
    findTargetDescription:()=>null,qualifiedTableRefOrNull:()=>null,buildRelationshipPayload:()=>[],
    buildRelationGraph:()=>({}),buildSelectedColumnsByTable:()=>({}),getErrorMessage:err=>err.message,
    workbenchService:{getAutoMapCapabilities:async()=>({selected_scope:advanced,reevaluation:advanced}),
      startAutoMapJob:async request=>{requests.push(request);if(change)change(state);return{status:'completed',partial_responses:[],response:resultResponse};}},
  });
  return {state,requests,applied,run:()=>thunk(options,{requestId:'run-one',getState:()=>({sttmBuilder:state}),dispatch:action=>{
    if(action.type==='started')reducer(h.startReducer)(state,action);
    if(action.type==='semantic-prepared')reducer(semanticReducer)(state,action);
    if(action.type==='applied'){applied.push(action);reducer(h.appliedReducer)(state,action);}
  },rejectWithValue:error=>({error})})};
}

test('real thunk sends only checked pending targets with explicit scope and preservation mode',async()=>{
  const t=harness({options:{checked:['NEW']}});const result=await t.run();assert.equal(result.error,undefined);
  assert.equal(t.requests.length,1); const req=t.requests[0];
  assert.deepEqual(req.attributes.map(item=>item.target_attribute),['NEW']);
  assert.deepEqual(req.meta.auto_map_target_scope,['NEW']);assert.equal(req.meta.auto_map_resolution_mode,'preserve_and_complete');
  assert.equal(t.state.mappings[0].sourceColumn,null);assert.equal(t.state.mappings[1].sourceColumn,'src.NewName');
});

test('standard engine receives exactly the checked targets',async()=>{
  const t=harness({options:{checked:['NEW']},advanced:false});const result=await t.run();
  assert.equal(result.error,undefined);assert.equal(t.requests.length,1);
  assert.deepEqual(t.requests[0].attributes.map(item=>item.target_attribute),['NEW']);
  assert.equal(t.requests[0].meta.auto_map_resolution_mode,undefined);
  assert.equal(t.requests[0].meta.auto_map_target_scope,undefined);
  assert.equal(t.state.mappings[0].sourceColumn,null);assert.equal(t.state.mappings[1].sourceColumn,'src.NewName');
});

test('project Values changed during a run hold results without another POST',async()=>{
  const t=harness({valuesChange:true}); const result=await t.run();
  assert.match(result.error,/Values changed/);assert.equal(t.requests.length,1);assert.equal(t.applied.length,0);
  assert.equal(t.state.mappings[0].sourceColumn,null);
});

test('shared SQL edited during the real job is not overwritten by its result',async()=>{
  const t=harness({change:s=>s.mappingSql='SELECT user_changed'});const result=await t.run();
  assert.match(result.error,/shared inputs changed/);assert.equal(t.requests.length,1);assert.equal(t.applied.length,0);
  assert.equal(t.state.mappingSql,'SELECT user_changed');assert.equal(t.state.mappings[0].sourceColumn,null);
});

test('chunked-evidence proposals remain review-only even for an empty target',()=>{
  const state=pending();begin(state);
  const proposal=response(direct,{meta:{automap_evidence_review_only_targets:['NAME']}});
  helpers.applyAutoMapResponseToState(state,proposal);
  assert.equal(state.mappings[0].sourceColumn,null);
  assert.equal(state.pendingAiMappingReviews.length,1);
  assert.equal(state.pendingAiMappingReviews[0].targetColumn,'NAME');
  assert.equal(state.pendingAiMappingReviews[0].autoMapSharedRevision.length,64);
  assert.ok(state.pendingAiMappingReviews[0].autoMapInputSignature.length===64,'do not duplicate huge SQL or semantics into every review');
});

for (const [name, change] of [
  ['prepared handle',s=>{s.workspaceContextId='new';s.workspaceContextHash='new';s.semanticBundleHash='new';s.learningContextHash='new';}],
  ['catalog hydration',s=>{s.sourceAttributeGroups=[{columns:[{name:'Loaded'}]}];s.catalogRowCounts={A:42};s.catalogColumnCounts={A:7};}],
  ['validation cache',s=>{s.validationValuesSignature='loaded';s.compiledMappingSql='SELECT generated';}],
  ['recommendations',s=>{s.learningContext={fir_recommendations:[{id:'new'}]};s.mappingSuggestions=[{id:'background',targetAttribute:'OTHER'}];}],
]) test(`background ${name} does not invalidate authored inputs`,()=>{
  const state=pending(); begin(state); const before=helpers.autoMapSharedInputs(state); change(state);
  assert.equal(helpers.autoMapSharedInputs(state),before);
  helpers.applyAutoMapResponseToState(state,response(direct));
  assert.equal(state.mappings[0].status,'MAPPED');
});
test('Values business signature ignores arrival order and timestamps but detects literal/type/name/status edits',()=>{
  const a={attribute_id:'a',attribute_name:'Firm',attribute_type:'STRING',attribute_value:'x',status:'active'};
  const b={attribute_id:'b',attribute_name:'Count',attribute_type:'NUMBER',attribute_value:0,status:'active'};
  const sig=helpers.autoMapValuesSignature([a,b]);
  assert.equal(helpers.autoMapValuesSignature([{...b,updated_at:'tomorrow'}, {...a,created_at:'yesterday'}]),sig);
  for (const key of ['attribute_value','attribute_name','attribute_type','status'])
    assert.notEqual(helpers.autoMapValuesSignature([{...a,[key]:'changed'},b]),sig,key);
});

test('edits to a dependency-only CTE fence the selected CTE result',()=>{
  const state=pending();state.derivedSources=[{id:'parent',isSelected:false,sqlText:'SELECT 1 AS ID'},
    {id:'final',isSelected:true,parentDerivedSourceIds:['parent'],sqlText:'SELECT ID FROM parent'}];
  begin(state);state.derivedSources[0].sqlText='SELECT 2 AS ID';
  const before=structuredClone(state.mappings);helpers.applyAutoMapResponseToState(state,response(direct));
  assert.deepEqual(state.mappings,before);
});
