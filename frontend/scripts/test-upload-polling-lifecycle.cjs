const assert = require('node:assert/strict');
const React = require('react');
const {act, create} = require('react-test-renderer');
const {createLoader} = require('./integrated-test-loader.cjs');
global.IS_REACT_ACT_ENVIRONMENT = true;
const ui = new Proxy({}, {get:(_target,name)=>props=>React.createElement(String(name),props,props.children)});
const load = createLoader({
 '@/components/ui':ui, '@/components/ui/aia-text':ui,
 '@/components/sql/format-sql':{formatSqlForDisplay:sql=>sql},
 '@/api/axiosInstance':{resolveApiBaseUrl:()=>''},
});
const {SqlBundleReviewPanel} = load('features/sttm/mapping/sql-bundle-review-panel');
const {mergeUploadReceipt,markUploadReferencesUnavailable} = load('features/sttm/mapping/sql-upload-recovery');
const identity={asset_id:'asset',project_id:'501',upload_request_id:'request',processing_generation:'generation'};
const ready={...identity,verified_reference_binding:true,reference_enrichment:{status:'ready'},
 parsed_summary:{bound_where_sql:'T.ID > 0',source_clause_diagnostics:[]},import_preview:{table_references:[{resolved_fqn:'DB.S.T'}]}};
for(const status of ['queued','incomplete','failed',undefined]) {
 const merged=mergeUploadReceipt(ready,{...identity,verified_reference_binding:false,
  reference_enrichment:status?{status}:undefined,parsed_summary:{bound_where_sql:null,source_clause_diagnostics:['stale']},import_preview:{table_references:[]}});
 assert.equal(merged.reference_enrichment.status,'ready');
 assert.equal(merged.verified_reference_binding,true);
 assert.deepEqual(merged.parsed_summary,ready.parsed_summary);
 assert.deepEqual(merged.import_preview.table_references,ready.import_preview.table_references);
}
for(const key of ['asset_id','project_id','upload_request_id','processing_generation']) {
 assert.equal(mergeUploadReceipt(ready,{...identity,[key]:'wrong'}),ready);
}
assert.equal(markUploadReferencesUnavailable(ready,'asset','request','generation'),ready);
const incompleteBinding={outer_where_sql:'ID > 0',bound_where_sql:null,source_clause_diagnostics:[{clause:'WHERE',identifier:'ID',reason:'input_columns_unavailable'}]};
const pending={...identity,reference_enrichment:{status:'queued'}};
assert.equal(markUploadReferencesUnavailable(pending,'asset','request','wrong'),pending);
assert.equal(markUploadReferencesUnavailable(pending,'asset','request','generation').reference_enrichment.status,'incomplete');

async function probe(mode) {
 let now=0,id=0,refs=0,statusCalls=0,receipts=[],unavailable=[],references=[];
 const delayedBinding=['binding-later','binding-initial-read'].includes(mode);
 let current=mode==='binding-later'?{...ready,parsed_summary:incompleteBinding}:mode==='binding-initial-read'?{...identity,parsed_summary:incompleteBinding}:mode==='no-where'?{...identity,parsed_summary:{outer_where_sql:null}}:mode==='already-ready'?ready:identity;
 const timers=new Map();
 const saved={fetch:global.fetch,setTimeout:global.setTimeout,clearTimeout:global.clearTimeout,now:Date.now,timeout:AbortSignal.timeout};
 global.setTimeout=(fn,delay)=>{timers.set(++id,{fn,time:now+delay});return id;};
 global.clearTimeout=key=>timers.delete(key);
 Date.now=()=>now;
 AbortSignal.timeout=delay=>{const controller=new AbortController();setTimeout(()=>controller.abort(),delay);return controller.signal;};
 global.fetch=async(url,options)=>{
  const isStatus=url.includes('/requests/');isStatus?statusCalls++:refs++;
  if(mode==='auth')return {ok:false,status:401};
  if((mode==='status-hang'&&isStatus)||(mode==='references-hang'&&!isStatus))return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(Error('timeout')),{once:true}));
  if(mode==='server')return {ok:false,status:500};
  if(isStatus)return {ok:true,status:200,json:async()=>({request_id:'request',status:statusCalls>=3?'completed':'preview_ready',
    result:{...identity,reference_enrichment:{status:'queued'},...(delayedBinding?{parsed_summary:incompleteBinding}:{}),extracted_pattern_count:statusCalls>=3?49:0}})};
  const key={'wrong-asset':'asset_id','wrong-project':'project_id','wrong-request':'upload_request_id','wrong-generation':'processing_generation'}[mode];
  return {ok:true,status:200,json:async()=>({...identity,...(key?{[key]:'wrong'}:{}),status:'ready',
    table_references:mode==='empty-ready'?[]:[{resolved_fqn:'DB.S.T'}],source_where_binding:mode==='no-where'?{}:delayedBinding&&refs===1?incompleteBinding:{bound_where_sql:'T.ID > 0',source_clause_diagnostics:[]}})};
 };
 let rendered;
 const settle=async()=>{for(let count=0;count<20;count++)await Promise.resolve();};
 try {
  await act(async()=>{rendered=create(React.createElement(SqlBundleReviewPanel,{
   result:current,
   onUploadStatusChange:receipt=>{receipts.push(receipt);current=mergeUploadReceipt(current,receipt);},onReferenceChecksUnavailable:(...args)=>unavailable.push(args),
   onReferencesChange:(...args)=>{references.push(args);current=mergeUploadReceipt(current,{...current,verified_reference_binding:true,
    reference_enrichment:{status:args[5]},parsed_summary:{...current.parsed_summary,...args[3]},import_preview:{table_references:args[2]}});},
  }));await settle();});
  if(mode==='unmount') {
   await act(async()=>rendered.unmount());const count=receipts.length;
   await act(async()=>{for(const timer of timers.values())timer.fn();await settle();});
   assert.equal(receipts.length,count);return;
  }
  for(let count=0;count<150&&timers.size;count++) {
   const [key,timer]=[...timers].sort((left,right)=>left[1].time-right[1].time)[0];
   timers.delete(key);now=timer.time;
   await act(async()=>{timer.fn();await settle();});
   if(now>=60000)break;
  }
  if(['references-hang','server'].includes(mode)){assert.ok(refs>1);assert.equal(unavailable.length,1);}
  if(mode.startsWith('wrong-'))assert.equal(references.length,0);
  if(mode==='status-hang'){assert.ok(refs>0);assert.equal(unavailable.length,0,'ready references survive status deadline');}
  if(mode==='auth')assert.equal(refs,0);
  if(['receipt-completes','empty-ready','already-ready'].includes(mode)) {
   assert.equal(receipts.at(-1).extracted_pattern_count,49);
   assert.equal(receipts.at(-1).reference_enrichment.status,'ready','stale terminal queued receipt cannot demote');
   assert.equal(refs,mode==='already-ready'?0:1);
   assert.equal(unavailable.length,0);
   if(mode==='empty-ready')assert.equal(references[0][5],'ready');
  }
  if(delayedBinding){
   assert.equal(refs,2,'ready metadata with missing input columns must keep reading binding');
   assert.equal(current.parsed_summary.bound_where_sql,'T.ID > 0','later valid same-generation binding wins');
   assert.deepEqual(current.parsed_summary.source_clause_diagnostics,[],'stale terminal receipt cannot restore incomplete diagnostics');
   assert.equal(unavailable.length,0);
  }
  if(mode==='no-where')assert.equal(refs,1,'not-applicable WHERE binding cannot cause endless polling');
  assert.ok(now<=60000);
 } finally {
  if(rendered)await act(async()=>rendered.unmount());
  global.fetch=saved.fetch;global.setTimeout=saved.setTimeout;global.clearTimeout=saved.clearTimeout;Date.now=saved.now;AbortSignal.timeout=saved.timeout;
 }
}
(async()=>{
 const modes=['status-hang','references-hang','server','auth','unmount','receipt-completes','wrong-asset','wrong-project','wrong-request','wrong-generation','empty-ready','already-ready','binding-later','binding-initial-read','no-where'];
 for(const mode of modes)await probe(mode);
 const early={...ready,parsed_summary:incompleteBinding};
 const completed=mergeUploadReceipt(early,ready);
 assert.equal(completed.parsed_summary.bound_where_sql,'T.ID > 0');
 assert.deepEqual(completed.parsed_summary.source_clause_diagnostics,[]);
 assert.equal(mergeUploadReceipt(completed,early).parsed_summary.bound_where_sql,'T.ID > 0');
 console.log(`PASS ${modes.length} mounted production polling scenarios plus receipt identity, binding promotion and stale-demotion assertions`);
})().catch(error=>{console.error(error);process.exitCode=1;});
