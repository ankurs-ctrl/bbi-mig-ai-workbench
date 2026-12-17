const assert=require('node:assert/strict'),fs=require('fs'),path=require('path'),ts=require('typescript'),Module=require('module');
const file=path.resolve(__dirname,'../src/features/sttm/mapping/sql-bundle-review-panel.tsx');
const ast=ts.createSourceFile(file,fs.readFileSync(file,'utf8'),ts.ScriptTarget.Latest,true);
let effect;
function visit(n){if(ts.isCallExpression(n)&&n.expression.getText(ast)==='useEffect'&&n.arguments[0]?.getText(ast).includes('const deadlineTimer'))effect=n.arguments[0].getText(ast);ts.forEachChild(n,visit);}visit(ast);assert.ok(effect);
async function probe(mode){
 let now=0,id=0,refs=0,status=0,warnings=[],results=[],receipts=[];const timers=new Map();
 const later=(fn,ms)=>{timers.set(++id,{fn,time:now+ms});return id;};
 const timeout=ms=>{const c=new AbortController();later(()=>c.abort(),ms);return c.signal;};
 const fetch=async(url,options)=>{
  const isStatus=url.includes('/requests/');isStatus?status++:refs++;
  if(mode==='receipt-completes'&&isStatus)return {ok:true,status:200,json:async()=>({request_id:'request',status:status>=3?'completed':'preview_ready',result:{asset_id:'asset',project_id:'501',upload_request_id:'request',processing_generation:'generation',extracted_pattern_count:status>=3?49:0}})};
  if(mode==='auth')return {ok:false,status:401};
  if((mode==='status-hang'&&isStatus)||(mode==='references-hang'&&!isStatus))return new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new Error('timeout')),{once:true}));
  if(mode==='server')return {ok:false,status:500};
  return {ok:true,status:200,json:async()=>({asset_id:mode==='wrong-asset'?'wrong':'asset',project_id:mode==='wrong-project'?'wrong':'501',upload_request_id:mode==='wrong-request'?'wrong':'request',processing_generation:mode==='wrong-generation'?'wrong':'generation',status:'ready',table_references:[{catalog_status:'available'}]})};
 };
 const m=new Module(file,module);m._compile(ts.transpileModule(`module.exports = c => {const {projectId,result,AbortController,AbortSignal,Date,setTimeout,clearTimeout,fetch,resolveApiBaseUrl,API_ROUTES,setReferenceWarning,setTableReferences,onReferencesChangeRef,onUploadStatusChangeRef,onReferenceChecksUnavailableRef}=c; return (${effect})();};`,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,file);
 const cleanup=m.exports({projectId:'501',result:{asset_id:'asset',upload_request_id:'request',processing_generation:'generation'},AbortController,
  AbortSignal:{any:AbortSignal.any.bind(AbortSignal),timeout},Date:{now:()=>now},setTimeout:later,clearTimeout:key=>timers.delete(key),fetch,
  resolveApiBaseUrl:()=>'',API_ROUTES:{upload:{sqlReferences:()=>'/references'}},setReferenceWarning:x=>warnings.push(x),setTableReferences:x=>results.push(x),onReferencesChangeRef:{current:()=>{}},onUploadStatusChangeRef:{current:x=>receipts.push(x)},onReferenceChecksUnavailableRef:{current:()=>{}}});
 const settle=async()=>{for(let i=0;i<15;i++)await Promise.resolve();};await settle();
 if(mode==='unmount'){cleanup();await settle();assert.equal(results.length,1);return;}
 for(let i=0;i<100&&timers.size;i++){
  const [key,timer]=[...timers].sort((a,b)=>a[1].time-b[1].time)[0];timers.delete(key);now=timer.time;timer.fn();await settle();
  if(now>=60000)break;
 }
 if(['references-hang','server'].includes(mode)){
  assert.ok(refs>1,'Transient failures must be retried');
  assert.equal(warnings.filter(Boolean).length,1);
  assert.match(warnings.find(Boolean),/taking longer.*saved upload/);
 }
 if(mode==='status-hang')assert.ok(refs>0,'A stalled status call cannot suppress exact reference reads');
 if(mode==='auth')assert.equal(refs,0);
 if(mode.startsWith('wrong-'))assert.equal(results.length,0);
 if(mode==='receipt-completes'){assert.equal(refs,1);assert.equal(receipts.at(-1).extracted_pattern_count,49);assert.equal(status,3);}
 assert.ok(now<=60000);cleanup();
}
(async()=>{for(const mode of ['status-hang','references-hang','server','auth','unmount','receipt-completes','wrong-asset','wrong-project','wrong-request','wrong-generation'])await probe(mode);console.log('Reference observation is bounded during stalled requests, server/auth errors and cleanup.');})().catch(e=>{console.error(e);process.exitCode=1});

// Execute the actual dialog callback against a delayed parsing receipt.
const dialog=path.resolve(__dirname,'../src/features/dashboard/NewMappingDialog.tsx');
const dialogAst=ts.createSourceFile(dialog,fs.readFileSync(dialog,'utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
let callback;
function findCallback(n){
 if(ts.isJsxAttribute(n)&&n.name.getText(dialogAst)==='onUploadStatusChange')callback=n.initializer.expression.getText(dialogAst);
 ts.forEachChild(n,findCallback);
}
findCallback(dialogAst);assert.ok(callback);
const callbackModule=new Module(dialog,module);
callbackModule._compile(ts.transpileModule(`module.exports = setUploadResult => (${callback});`,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,dialog);
let current={asset_id:'asset',upload_request_id:'request',project_id:'501',processing_generation:'generation',
 verified_reference_binding:true,reference_enrichment:{status:'ready'},
 parsed_summary:{bound_where_sql:'T.ID > 0',source_clause_diagnostics:[]},
 import_preview:{table_references:[{resolved_fqn:'DB.S.T'}]}};
const accept=callbackModule.exports(update=>{current=update(current)});
accept({asset_id:'asset',upload_request_id:'request',project_id:'501',processing_generation:'generation',
 reference_enrichment:{status:'queued'},parsed_summary:{bound_where_sql:null,source_clause_diagnostics:[{reason:'old'}]},
 import_preview:{table_references:[]}});
assert.equal(current.parsed_summary.bound_where_sql,'T.ID > 0');
assert.deepEqual(current.parsed_summary.source_clause_diagnostics,[]);
assert.equal(current.import_preview.table_references[0].resolved_fqn,'DB.S.T');
assert.equal(current.reference_enrichment.status,'ready');
const before=current;
accept({asset_id:'asset',upload_request_id:'request',project_id:'501',processing_generation:'wrong'});
assert.equal(current,before);
