const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const Module = require('node:module');
const filename = path.resolve(__dirname, '../src/services/workbenchService.ts');
const ast = ts.createSourceFile(filename, fs.readFileSync(filename, 'utf8'), ts.ScriptTarget.Latest, true);
let callback;
function visit(node) {
  if (ts.isPropertyAssignment(node) && node.name.getText(ast) === 'startAutoMapJob') callback = node.initializer.getText(ast);
  ts.forEachChild(node, visit);
}
visit(ast);
function load(context) {
  const moduleUnderTest = new Module(filename, module);
  moduleUnderTest._compile(ts.transpileModule(`module.exports = context => {const {${Object.keys(context)}} = context; return (${callback});};`, {
    compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020},
  }).outputText, filename);
  return moduleUnderTest.exports(context);
}
(async () => {
  let posts = 0, reads = 0;
  const context = {
    API_ROUTES:{workbench:{autoMapJobs:'/jobs'}},
    toEnvelope:()=>({request_id:'exact-request'}),
    postEnvelopeData:async()=>{posts++;throw new Error('timed out');},
    getApiData:async(url, config)=>{
      assert.equal(url, '/jobs/by-request/exact-request');
      assert.equal(config.skipGlobalError,true);
      if (++reads === 1) throw Object.assign(new Error('not accepted'),{payload:{statusCode:404}});
      return {job_id:'late-job'};
    },
    setTimeout:resolve=>resolve(),
  };
  assert.equal((await load(context)({})).job_id,'late-job');
  assert.equal(posts,1);
  assert.equal(reads,2);
  context.getApiData = async()=>{throw Object.assign(new Error('forbidden'),{payload:{statusCode:403}});};
  await assert.rejects(load(context)({}), /forbidden/);
  context.postEnvelopeData = async()=>{throw new Error('invalid mapping');};
  await assert.rejects(load(context)({}), /invalid mapping/);
  const recommendationPath = path.resolve(__dirname,'../src/services/recommendationService.ts');
  const recommendationAst = ts.createSourceFile(recommendationPath,fs.readFileSync(recommendationPath,'utf8'),ts.ScriptTarget.Latest,true);
  const methods = {};
  function inspect(node) {
    if (ts.isPropertyAssignment(node)) methods[node.name.getText(recommendationAst)] = node.initializer.getText(recommendationAst);
    ts.forEachChild(node,inspect);
  }
  inspect(recommendationAst);
  assert.match(methods.listApplicable,/skipGlobalError: true/);
  for (const action of ['preview','apply','undo']) assert.doesNotMatch(methods[action],/skipGlobalError/);
  const projectPath = path.resolve(__dirname, '../src/services/projectService.ts');
  const projectAst = ts.createSourceFile(projectPath, fs.readFileSync(projectPath, 'utf8'), ts.ScriptTarget.Latest, true);
  const names = ['listProjectAttributes', 'invalidateProjectAttributeRequests', 'readCachedProjectAttributes'];
  const source = projectAst.statements.filter(node => ts.isFunctionDeclaration(node)
    && names.includes(node.name?.text)).map(node => node.getText(projectAst)).join('\n');
  const projectModule = new Module(projectPath, module);
  projectModule._compile(ts.transpileModule(`module.exports = context => {
    const {getApiData, getAuthenticatedReadScope} = context;
    const window = {};
    const API_ROUTES = {projects:{attributes:id=>id}};
    const normalizeProjectAttributeRecords = value => value;
    const projectAttributeRequests = new Map();
    const projectAttributeCache = new Map();
    const PROJECT_ATTRIBUTE_CACHE_MS = 60000;
    let projectAttributeRevision = 0;
    ${source.replace(/export /g, '')}
    return {listProjectAttributes, invalidateProjectAttributeRequests, readCachedProjectAttributes};
  };`, {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText, projectPath);
  let scope = 'alice:reader', requests = [];
  const projects = projectModule.exports({getAuthenticatedReadScope:()=>scope,
    getApiData: id => new Promise((resolve,reject)=>requests.push({id,resolve,reject}))});
  const one = projects.listProjectAttributes('P');
  const two = projects.listProjectAttributes('P');
  assert.equal(requests.length,1);
  const freshConcurrent = projects.listProjectAttributes('P', undefined, {bypassCache:true});
  assert.equal(requests.length,1,'Fresh readers must coalesce the same in-flight request');
  requests[0].resolve([{attribute_name:'VALUE'}]);
  const [first,second] = await Promise.all([one,two,freshConcurrent]);
  first[0].attribute_name = 'modified';
  assert.equal(second[0].attribute_name,'VALUE');
  assert.equal((await projects.listProjectAttributes('P', undefined, {useCached:true}))[0].attribute_name,'VALUE');
  assert.equal(requests.length,1,'Selection and Mapping can reuse a completed read');
  scope='bob:reader';
  assert.equal(projects.readCachedProjectAttributes('P'),undefined);
  scope='alice:reader';
  assert.equal(projects.readCachedProjectAttributes('OTHER'),undefined);
  const refreshed = projects.listProjectAttributes('P');
  assert.equal(requests.length,2);
  requests[1].resolve([{attribute_name:'VALUE', attribute_value:'changed elsewhere'}]);
  assert.equal((await refreshed)[0].attribute_value,'changed elsewhere');
  projects.invalidateProjectAttributeRequests();
  assert.equal(projects.readCachedProjectAttributes('P'),undefined);
  const old = projects.listProjectAttributes('P');
  scope = 'bob:reader';
  const newer = projects.listProjectAttributes('P');
  requests[2].resolve([]); requests[3].resolve([]);
  await assert.rejects(old,/session changed/); await newer;
  projects.invalidateProjectAttributeRequests();
  const stale = projects.listProjectAttributes('P');
  projects.invalidateProjectAttributeRequests();
  const fresh = projects.listProjectAttributes('P');
  requests[4].resolve([]); requests[5].resolve([]);
  await assert.rejects(stale,/changed during retrieval/); await fresh;
  const failed = projects.listProjectAttributes('Q');
  requests[6].reject(new Error('offline'));
  await assert.rejects(failed,/offline/);
  const retry = projects.listProjectAttributes('Q');
  requests[7].resolve([]); await retry;
  const changedElsewhere = projects.listProjectAttributes('Q');
  assert.equal(requests.length, 9, 'A completed read must not hide external Value changes indefinitely');
  requests[8].reject(new Error('fresh read unavailable'));
  await assert.rejects(changedElsewhere, /fresh read unavailable/);
  console.log('Project values coalesce in flight, isolate callers, reject stale revisions, and retry failures without cached empties.');
  console.log('Lost acceptance recovers exact request without duplicate POST; permission failures stay visible; only optional recommendations are silent.');
})().catch(error=>{console.error(error);process.exitCode=1;});
