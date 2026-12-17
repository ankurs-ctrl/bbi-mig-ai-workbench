const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const Module = require('node:module');
const filename = path.resolve(__dirname, '../src/features/sttm/store/sttm-builder-slice.ts');
const ast = ts.createSourceFile(filename, fs.readFileSync(filename, 'utf8'), ts.ScriptTarget.Latest, true);
const functions = [];
const reducers = {};
function visit(node) {
  if (ts.isFunctionDeclaration(node) && ['autoMapReviewIsApplicable', 'autoMapReviewIsCurrent', 'autoMapReviewValueProofIsCurrent', 'autoMapRevisionHash', 'autoMapInputSignature', 'autoMapSourceInputs', 'autoMapSharedInputs', 'stablePreparedContextValue', 'applyMappingSuggestion', 'isStructuredSqlExpression', 'buildPendingAiMappingReviews'].includes(node.name?.text)) functions.push(node.getText(ast));
  if (ts.isPropertyAssignment(node) && ['applyPendingAiMappingReview', 'applyAllPendingAiMappingReviews', 'skipPendingAiMappingReview'].includes(node.name.getText(ast))) reducers[node.name.getText(ast)] = node.initializer.getText(ast);
  ts.forEachChild(node, visit);
}
visit(ast);
const loaded = new Module(filename, module);
loaded.paths = Module._nodeModulePaths(path.dirname(filename));
function loadPure(file) {
 const instance=new Module(file,module);
 instance.require=request=>request.startsWith('@/')?loadPure(path.resolve(__dirname,'../src',request.slice(2)+'.ts')):request.startsWith('.')?loadPure(path.resolve(path.dirname(file),request+'.ts')):require(request);
 instance._compile(ts.transpileModule(fs.readFileSync(file,'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText,file);
 return instance.exports;
}
loaded.require=request=>request==='row-validation-test'?loadPure(path.resolve(__dirname,'../src/features/sttm/shared/row-validation-state.ts')):require(request);
loaded._compile(ts.transpileModule(`
const {rowMappingStatus} = require('row-validation-test');
const {sha256} = require('@noble/hashes/sha256');
const isValuePlaceholder = value => String(value ?? '').startsWith('$');
const resolveAgentResponseParts = response => ({artifactType: response.data.artifact_type});
const buildPendingAiMappingReviewRows = (_mappings, _selected, _active, response) => response.reviews;
${functions.join('\n')}
module.exports = {apply: ${reducers.applyPendingAiMappingReview}, applyAll: ${reducers.applyAllPendingAiMappingReviews},
  skip: ${reducers.skipPendingAiMappingReview}, buildPendingAiMappingReviews, applyMappingSuggestion,
  autoMapRevisionHash, autoMapSharedInputs, stablePreparedContextValue};
`, {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020}}).outputText, filename);
const review = {mappingId:'row', targetColumn:'NAME', sourceAttributes:['a.NAME'], confidenceScore:.9,
  candidateSourceAttributes:[], preprocessingRule:'TRIM(a.NAME)', preprocessingRuleType:'TRIM'};
const reviews = loaded.exports.buildPendingAiMappingReviews([], [], null, {
  request_id:'request', data:{artifact_type:'transformation_rules'}, reviews:[review]});
assert.equal(reviews[0].generatedByRequestId, 'request');
const row = {id:'row', targetColumn:'NAME', sourceColumns:['a.NAME'], expression:'a.NAME', manuallySaved:true};
const {createLoader} = require('./integrated-test-loader.cjs');
const realSlice = createLoader({'@/api/axiosInstance':{getApiErrorMessage:error=>String(error)}})('features/sttm/store/sttm-builder-slice');
const state = {...structuredClone(realSlice.default(undefined,{type:'init'})),mappings:[{...row}], pendingAiMappingReviews:reviews, selectedMappingIds:['row']};
const helper = loaded.exports;
const proof = {projectId: state.activeProjectId, sttmId: state.activeSttmId, valuesRevision: 'current',
  sharedRevision: helper.autoMapRevisionHash(helper.autoMapSharedInputs(state)),
  reviews: Object.fromEntries(reviews.map(item => [item.mappingId, helper.autoMapRevisionHash(helper.stablePreparedContextValue(item))]))};
const applied=realSlice.default(structuredClone(state),realSlice.applyPendingAiMappingReview(proof));
assert.equal(applied.mappings[0].expression, 'TRIM(a.NAME)');
assert.equal(applied.mappings[0].manuallySaved, false);
assert.deepEqual(applied.mappings[0].learningOrigin, {kind:'assistant_apply', requestId:'request', artifactType:'transformation_rules'});
helper.apply(state, {payload: proof});
assert.equal(state.mappings[0].expression, 'TRIM(a.NAME)');
assert.equal(state.mappings[0].manuallySaved, false);
assert.deepEqual(state.mappings[0].learningOrigin, {kind:'assistant_apply', requestId:'request', artifactType:'transformation_rules'});
const skipped = {...structuredClone(realSlice.default(undefined,{type:'init'})),mappings:[{...row}], pendingAiMappingReviews:reviews};
loaded.exports.skip(skipped);
assert.deepEqual(skipped.mappings[0], row);
loaded.exports.applyMappingSuggestion(state.mappings[0], review);
assert.equal(state.mappings[0].learningOrigin, null);
console.log('Assistant Apply retains request/artifact origin but not acceptance; Skip does not mutate rows; generation clears old origin.');