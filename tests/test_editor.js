const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../gtfs_validator/web_assets/editor.js'),'utf8');
const friendly=fs.readFileSync(path.join(__dirname,'../gtfs_validator/web_assets/editor-ui.js'),'utf8');
const output=fs.readFileSync(path.join(__dirname,'../gtfs_validator/web_assets/editor-output.js'),'utf8');
const validation=fs.readFileSync(path.join(__dirname,'../gtfs_validator/web_assets/editor-validation.js'),'utf8');
const escape=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
function setup(){
  const nodes={};const node=id=>{
    if(nodes[id])return nodes[id];const classes=new Set();
    return nodes[id]={value:'',innerHTML:'',textContent:'',disabled:false,events:{},style:{},selectedOptions:[],options:[],attributes:{},
      classList:{add(...items){items.forEach(item=>classes.add(item));},remove(...items){items.forEach(item=>classes.delete(item));},toggle(item,force){const present=force??!classes.has(item);present?classes.add(item):classes.delete(item);return present;},contains(item){return classes.has(item);}},addEventListener(type,fn){this.events[type]=fn;},
      insertAdjacentHTML(){},replaceChildren(){this.innerHTML='';},querySelectorAll(){return[];},querySelector(){return{};},setAttribute(key,value){this.attributes[key]=String(value);},removeAttribute(key){delete this.attributes[key];},showModal(){this.open=true;},close(){this.open=false;},scrollIntoView(){},click(){this.clicked=true;return this.events.click?.();}};
  };
  const context=vm.createContext({document:{getElementById:node,querySelector:node,querySelectorAll:()=>[]},escapeHtml:escape,crypto:{randomUUID:()=> 'operation-1'},TextEncoder,URLSearchParams,setTimeout,clearTimeout});
  vm.runInContext(source,context);vm.runInContext(friendly,context);vm.runInContext(output,context);vm.runInContext(validation,context);return {context,node};
}

test('Editor range selection is inclusive, respects weekdays/exclusions, and crosses DST without shifting dates',()=>{
  const {context}=setup();
  const dates=vm.runInContext("editSelectedDates({mode:'range',start:'2026-10-30',end:'2026-11-03',weekdays:[0,1,5,6],exclude:['2026-11-01']})",context);
  assert.deepEqual(Array.from(dates),['2026-10-31','2026-11-02','2026-11-03']);
  const all=vm.runInContext("editSelectedDates({mode:'all',exclude:['2026-10-12']},['2026-10-12','2026-10-13'])",context);
  assert.deepEqual(Array.from(all),['2026-10-13']);
});

test('Staging a change disables generation and clears links from the previous preview',()=>{
  const {context,node}=setup();
  vm.runInContext("editState.id='workspace';editState.report={ready:true};editState.dirty=false;editBusy(false)",context);
  assert.equal(false,node('editor-generate').disabled);
  node('editor-downloads').innerHTML='old download';vm.runInContext('editMarkDirty()',context);
  assert.equal(true,node('editor-generate').disabled);assert.equal('',node('editor-downloads').innerHTML);
  assert.equal(true,vm.runInContext('editState.dirty',context));
});

test('Editor progress shows real step measurements or an indeterminate indicator with elapsed time',()=>{
  const {context,node}=setup();
  context.progress={progress:'Reading stop_times.txt: 5,000 rows',percent:42,elapsed_seconds:7.9};vm.runInContext('editProgress(progress)',context);
  assert.equal('42%',node('editor-progress-bar').style.width);assert.equal('42',node('editor-progress-bar').attributes['aria-valuenow']);
  assert.equal('0:07 elapsed',node('editor-progress-time').textContent);
  context.progress={progress:'Checking references',percent:null,elapsed_seconds:63};vm.runInContext('editProgress(progress)',context);
  assert.equal(undefined,node('editor-progress-bar').attributes['aria-valuenow']);assert.ok(node('editor-progress-bar').classList.contains('editor-indeterminate'));
  assert.equal('1:03 elapsed',node('editor-day-progress-time').textContent);
});

test('A late status response cannot replace the progress for a newer editor request',async()=>{
  const {context,node}=setup();let resolve;
  context.fetch=()=>new Promise(done=>resolve=done);
  vm.runInContext("editState.id='workspace';editState.pollSerial=1;editState.busy=true",context);
  const pending=vm.runInContext("editPoll({workspace:'workspace',serial:1,requestId:'old-request'})",context);
  vm.runInContext("editState.pollSerial=2;editProgress({progress:'Current change',percent:null})",context);
  resolve({ok:true,json:async()=>({status:'ready',request_id:'old-request',progress:'Old operation',percent:100})});
  await assert.rejects(pending,error=>error.cancelled===true);
  assert.equal('Current change',node('editor-progress-text').textContent);assert.equal(true,vm.runInContext('editState.busy',context));
});

test('Late calendar responses and errors leave the current edit and month alone',async()=>{
  for(const fail of [false,true]){
    const {context,node}=setup();let resolve;
    context.fetch=()=>new Promise(done=>resolve=done);
    vm.runInContext("editState.id='workspace';editState.pollSerial=1",context);node('editor-month').value='2026-10';
    const pending=vm.runInContext('editLoadCalendar()',context);
    vm.runInContext('editState.pollSerial=2',context);node('editor-month').value='2026-11';node('editor-status').textContent='Current change';
    resolve({ok:!fail,json:async()=>fail?{error:'Earlier operation'}:{month:'2026-10',before:[],after:[]}});await pending;
    assert.equal('2026-11',node('editor-month').value);assert.equal('Current change',node('editor-status').textContent);
  }
});

test('Opening the calendar does not rebuild an unchanged ZIP',async()=>{
  const {context,node}=setup();const requests=[];
  context.editFetch=async(endpoint,payload)=>{requests.push(endpoint);return {id:'new-workspace'};};
  context.editPoll=async()=>({status:'ready'});
  context.editCatalogs=async()=>vm.runInContext("editState.catalog={routes:[],services:[{first_date:'2027-01-04'}]}",context);
  context.editShow=()=>{};
  await node('editor-load').events.click();
  assert.deepEqual(requests,['']);assert.equal('2027-01',node('editor-month').value);
  assert.equal(null,vm.runInContext('editState.report',context));assert.equal(true,node('editor-generate').disabled);
  assert.match(node('editor-status').textContent,/Workspace ready/);
});

test('Changes staged during a preview cannot be marked reviewed by the earlier result',async()=>{
  const {context,node}=setup();let resolve;
  context.editFetch=async()=>({});context.editPoll=()=>new Promise(done=>resolve=done);
  vm.runInContext("editState.id='workspace';editState.operations=[{id:'one',type:'calendar'}]",context);
  const pending=vm.runInContext('editPreview()',context);await new Promise(setImmediate);
  vm.runInContext("editState.operations.push({id:'two',type:'calendar'})",context);
  resolve({report:{ready:true}});await pending;
  assert.equal(true,vm.runInContext('editState.dirty',context));assert.equal(2,vm.runInContext('editState.operations.length',context));
  assert.equal(true,node('editor-generate').disabled);assert.match(node('editor-status').textContent,/staged list changed/);
});

test('Undo removes only the last staged operation and preserves the earlier work',()=>{
  const {context,node}=setup();
  vm.runInContext("editState.id='workspace';editState.operations=[{id:'first',type:'calendar'},{id:'second',type:'import'}]",context);
  node('editor-undo').events.click();
  assert.equal(1,vm.runInContext('editState.operations.length',context));
  assert.equal('first',vm.runInContext('editState.operations[0].id',context));
  assert.equal(true,node('editor-generate').disabled);
});

test('Route IDs and source text are escaped in the staged list',()=>{
  const {context,node}=setup();
  vm.runInContext("editState.operations=[{id:'safe',type:'remove_routes',route_ids:['<script>bad</script>']}]",context);
  vm.runInContext('editRenderOperations()',context);
  assert.ok(node('editor-operations').innerHTML.includes('&lt;script&gt;'));
  assert.ok(!node('editor-operations').innerHTML.includes('<script>'));
});

test('Calendar date actions use the visible day scope, independent of the advanced form',()=>{
  const {context,node}=setup();
  vm.runInContext("editState.focusDates=['2026-10-14','2026-10-15'];editState.originalDates=['2026-10-13']",context);
  node('editor-whole-service').checked=true;node('editor-calendar-action').value='delete_exception';node('editor-trip-ids').value='old-trip';node('editor-day-scope').value='r19';
  let operation=vm.runInContext("editDayOperation('remove','WKD')",context);
  assert.equal('remove',operation.action);assert.deepEqual(Array.from(operation.route_ids),['r19']);
  assert.deepEqual(Array.from(operation.dates.dates),['2026-10-14','2026-10-15']);assert.equal(undefined,operation.original_dates);
  assert.deepEqual(Array.from(operation.trip_ids),[]);
  node('editor-day-scope').value='';operation=vm.runInContext("editDayOperation('add','SAT')",context);
  assert.deepEqual(Array.from(operation.route_ids),[]);assert.deepEqual(Array.from(operation.service_ids),['SAT']);
});

test('Changing a source date selection clears the stale operating-date preview',()=>{
  const {node}=setup();node('editor-source-dates').innerHTML='old date preview';
  node('editor-date-list').events.input();assert.equal('',node('editor-source-dates').innerHTML);
});

test('Service removal preview keeps routes with other schedules and counts only selected trips',()=>{
  const {context}=setup();
  const impact=vm.runInContext("editRemovalImpact('services',['SPECIAL'],{routes:[{route_id:'shared',trip_count:12,services:[{service_id:'SPECIAL',trip_count:3},{service_id:'WKD',trip_count:9}]},{route_id:'only',trip_count:4,services:[{service_id:'SPECIAL',trip_count:4}]},{route_id:'empty-before',trip_count:0,services:[]}]})",context);
  assert.equal(7,impact.trip_count);assert.equal('only',impact.removed_routes[0].route_id);
  assert.equal(1,impact.removed_routes.length);assert.equal('shared',impact.retained_routes[0].route_id);assert.equal(9,impact.retained_routes[0].remaining_trips);
});

test('Day service cards include removed exceptions so the user can add them back',()=>{
  const {context}=setup();
  const services=vm.runInContext("editDaySummary({after:[{date:'2026-10-12',services:[{service_id:'SAT',trip_count:8,routes:[]}],exceptions:[{service_id:'WKD',exception_type:'2'}]},{date:'2026-10-13',services:[{service_id:'WKD',trip_count:10,routes:[]}],exceptions:[]}]})",context);
  const weekday=services.find(service=>service.service_id==='WKD');
  assert.deepEqual(Array.from(weekday.activeDates),['2026-10-13']);assert.deepEqual(Array.from(weekday.exceptionDates),['2026-10-12']);
  assert.equal(2,services.length);
});

test('Route badges reject arbitrary style text from exports',()=>{
  const {context}=setup();
  const html=vm.runInContext("editRouteBadges([{route_id:'<route>',route_short_name:'19',route_color:'red;background:url(https://bad)',route_text_color:'FFFFFF'}])",context);
  assert.ok(html.includes('background:#475569'));assert.ok(!html.includes('https://bad'));assert.ok(html.includes('&lt;route&gt;'));
});

test('The day picker prevents adding a schedule already active on every selected date',()=>{
  const {context,node}=setup();
  vm.runInContext("editState.focusDates=['2026-10-13','2026-10-14'];editState.dayData={after:[{active_service_ids:['WKD']},{active_service_ids:['WKD','SPECIAL']}]}",context);
  node('editor-day-add-service').value='WKD';vm.runInContext('editFriendlyBusy(false)',context);
  assert.equal(true,node('editor-day-add-button').disabled);
  node('editor-day-add-service').value='SPECIAL';vm.runInContext('editFriendlyBusy(false)',context);
  assert.equal(false,node('editor-day-add-button').disabled);
  vm.runInContext('editState.dayLoading=true;editFriendlyBusy(false)',context);assert.equal(true,node('editor-day-add-button').disabled);
});

test('Generating shows progress immediately, blocks duplicate clicks, and announces the verified filename',async()=>{
  const {context,node}=setup();let resolveStart;let requests=0;
  const artifact={path:'/tmp/test-only.zip',filename:'Custom export.zip',revision:'reviewed'};
  context.fetch=async url=>{
    if(url.endsWith('/generate')){requests++;return new Promise(resolve=>resolveStart=resolve);}
    return {ok:true,json:async()=>({status:'complete',revision:'reviewed',artifact})};
  };
  vm.runInContext("editState.id='workspace';editState.report={ready:true,revision:'reviewed'};editState.operations=[{id:'keep',type:'calendar'}];editState.dirty=false",context);
  node('editor-output-name').value='Custom export';const pending=vm.runInContext('editGenerate()',context);
  assert.equal(true,node('editor-generate').disabled);assert.equal(true,node('editor-output-name').disabled);
  assert.equal('Creating ZIP…',node('editor-generate').textContent);assert.equal('true',node('editor-output-panel').attributes['aria-busy']);
  assert.equal(false,node('editor-generation-progress').classList.contains('hidden'));assert.equal(undefined,node('editor-generation-meter').attributes.value);
  await vm.runInContext('editGenerate()',context);assert.equal(1,requests);
  resolveStart({ok:true,json:async()=>({id:'workspace'})});await pending;
  assert.equal('complete',node('editor-generation-result').attributes['data-state']);assert.match(node('editor-generation-result').innerHTML,/ZIP created.*Custom export.zip/);
  assert.match(node('editor-downloads').innerHTML,/Download Custom export.zip/);assert.equal(false,node('editor-generate').disabled);
  assert.equal('false',node('editor-output-panel').attributes['aria-busy']);assert.equal(1,vm.runInContext('editState.operations.length',context));
  assert.equal(false,vm.runInContext('editState.dirty',context));
});

test('Create ZIP never reads validation settings or starts an audit; validation requires its separate button',async()=>{
  const {context,node}=setup();const requests=[];
  const artifact={path:'/tmp/created.zip',filename:'created.zip',revision:'current',sha256:'current-sha'};
  const audited={...artifact,validation:{status:'complete',run_id:'audit',profile_id:'profile',decision:'NEEDS REVIEW',settings:{run_agency:true,run_mobility:true}}};
  let validating=false;
  context.editFetch=async(endpoint,payload)=>{
    requests.push({endpoint,payload});
    if(endpoint.endsWith('/generate'))return {};
    if(endpoint.endsWith('/validate')){validating=true;return {};}
    return {status:'complete',action:validating?'validate':'generate',revision:'current',artifact:validating?audited:artifact};
  };
  context.editValidationOptions=()=>{throw Error('Creation must not read validator settings');};
  vm.runInContext("editState.id='workspace';editState.report={ready:true,revision:'current'};editState.dirty=false",context);
  await vm.runInContext('editGenerate()',context);
  assert.deepEqual(requests.map(request=>request.endpoint),['/workspace/generate','/workspace/generation']);
  assert.equal(undefined,requests[0].payload.validation_options);assert.equal(false,validating);
  assert.equal(true,node('editor-output-validation').classList.contains('hidden'));
  assert.match(node('editor-generation-result').innerHTML,/ZIP created/);
  assert.match(node('editor-downloads').innerHTML,/Download created.zip/);assert.match(node('editor-downloads').innerHTML,/Validate corrected export/);
  context.editValidationOptions=()=>({run_agency:true,run_mobility:true});
  await node('#editor-validate-output').events.click();
  assert.equal(true,validating);const request=requests.find(request=>request.endpoint.endsWith('/validate'));
  assert.equal('current-sha',request.payload.sha256);assert.equal('current',request.payload.revision);
  assert.equal(true,request.payload.validation_options.run_mobility);
  assert.match(node('editor-output-validation').innerHTML,/NEEDS REVIEW/);
  assert.match(node('editor-downloads').innerHTML,/Download created.zip/);
});

test('An optional validation failure preserves the created download and staged edits',async()=>{
  const {context,node}=setup();let release;let calls=0;
  vm.runInContext("editState.id='workspace';editState.report={ready:true,revision:'current'};editState.operations=[{id:'remove',type:'remove_routes'}];editState.dirty=false;editOutputArtifact({path:'/tmp/created.zip',filename:'created.zip',revision:'current',sha256:'current-sha'})",context);
  const download=node('editor-downloads').innerHTML;
  context.editFetch=async endpoint=>{calls++;if(endpoint.endsWith('/validate'))return new Promise(resolve=>release=resolve);return {status:'failed',action:'validate',revision:'current',error:{message:'Audit unavailable'}};};
  context.created={path:'/tmp/created.zip',filename:'created.zip',revision:'current',sha256:'current-sha'};
  const pending=vm.runInContext('editValidateOutput(created)',context);
  assert.equal(true,node('#editor-validate-output').disabled);assert.equal(true,node('editor-generate').disabled);
  assert.equal('Create ZIP',node('editor-generate').textContent);
  assert.match(node('editor-generation-hint').textContent,/created ZIP remains available to download/);
  assert.equal('Current export validation step',node('editor-generation-meter').attributes['aria-label']);
  await vm.runInContext('editValidateOutput(created)',context);assert.equal(1,calls);
  release({});await pending;
  assert.equal(download,node('editor-downloads').innerHTML);assert.equal(false,node('#editor-validate-output').disabled);
  assert.equal(false,node('editor-generate').disabled);assert.equal(1,vm.runInContext('editState.operations.length',context));
  assert.match(node('editor-generation-result').innerHTML,/Validation could not complete.*Audit unavailable.*ZIP remains available/);
  assert.equal(true,node('editor-output-validation').classList.contains('hidden'));
});

test('ZIP failures are visible at the output controls and retain the previous download and staged edits',async()=>{
  const {context,node}=setup();
  vm.runInContext("editState.id='workspace';editState.report={ready:true,revision:'reviewed'};editState.operations=[{id:'keep',type:'calendar'}];editState.dirty=false;editOutputArtifact({path:'/tmp/previous.zip',filename:'previous.zip',revision:'reviewed'})",context);
  const previous=node('editor-downloads').innerHTML;
  context.fetch=async url=>({ok:true,json:async()=>url.endsWith('/generate')?{id:'workspace'}:{status:'failed',revision:'reviewed',error:{message:'Disk is full'}}});
  await vm.runInContext('editGenerate()',context);
  assert.equal('failed',node('editor-generation-result').attributes['data-state']);assert.match(node('editor-generation-result').innerHTML,/Disk is full/);
  assert.match(node('editor-generation-result').innerHTML,/Previous verified ZIP remains available: previous.zip/);assert.equal(previous,node('editor-downloads').innerHTML);
  assert.equal(false,node('editor-generate').disabled);assert.equal(false,node('editor-output-name').disabled);
  assert.equal(1,vm.runInContext('editState.operations.length',context));assert.equal(true,vm.runInContext('editState.report.ready',context));
  context.fetch=async url=>({ok:true,json:async()=>url.endsWith('/generate')?{id:'workspace'}:{status:'complete',revision:'reviewed',artifact:{path:'/tmp/recovered.zip',filename:'recovered.zip',revision:'reviewed'}}});
  node('editor-output-name').value='recovered';node('editor-output-name').events.input();await vm.runInContext('editGenerate()',context);
  assert.match(node('editor-downloads').innerHTML,/Download recovered.zip/);
});

test('Custom filename changes validate without invalidating the reviewed GTFS changes',()=>{
  const {context,node}=setup();vm.runInContext("editState.id='workspace';editState.report={ready:true,revision:'reviewed'};editState.dirty=false",context);
  for(const value of ['a new export','with_underscores.zip','Schedule (Dec 09).ZIP','long_'+'a'.repeat(155)]){
    node('editor-output-name').value=value;node('editor-output-name').events.input();
    assert.equal(false,node('editor-generate').disabled,value);assert.equal('',node('editor-output-name-error').textContent);
    assert.equal(false,vm.runInContext('editState.dirty',context));assert.equal('reviewed',vm.runInContext('editState.report.revision',context));
  }
  for(const value of ['../bad.zip','C:\\folder\\file.zip','CON','bad".zip','a'.repeat(190)]){
    node('editor-output-name').value=value;node('editor-output-name').events.input();assert.equal(true,node('editor-generate').disabled,value);assert.ok(node('editor-output-name-error').textContent);
  }
  node('editor-output-name').value='Fixed name';node('editor-output-name').events.input();assert.equal(false,node('editor-generate').disabled);
  assert.equal('Output filename: Fixed name.zip',node('editor-output-name-hint').textContent);
});

test('Generation shows measured byte progress for a step and indeterminate progress for unmeasured checks',()=>{
  const {context,node}=setup();
  vm.runInContext("editOutputProgress({stage:'Copying the verified ZIP',completed_bytes:1048576,total_bytes:2097152})",context);
  assert.equal('50',node('editor-generation-meter').attributes.value);assert.equal('1 MB of 2 MB',node('editor-generation-counter').textContent);
  vm.runInContext("editOutputProgress({stage:'Checking original exports'})",context);
  assert.equal(undefined,node('editor-generation-meter').attributes.value);assert.equal('Working…',node('editor-generation-counter').textContent);
});

test('Edited validation shows current SHA and profile, keeps unresolved findings, and opens the existing full audit',async()=>{
  const {context,node}=setup();const artifact={path:'/tmp/edited.zip',filename:'edited.zip',revision:'revision-A',sha256:'sha-A',validation:{status:'complete',run_id:'edited-audit',role:'final',profile_id:'profile-A',decision:'NEEDS REVIEW',settings:{run_agency:true,run_mobility:false,validation_date:'2026-10-01'},engine_statuses:{technical:'complete',agency:'complete',mobility:'not_requested'},engine_counts:{technical:{error:0,warning:1},agency:{errors:2,warnings:3},mobility:null},issues:[]}};
  vm.runInContext("editState.id='workspace';editState.report={ready:true,revision:'revision-A'};editState.dirty=false",context);
  context.fetch=async url=>({ok:true,json:async()=>url.endsWith('/validate')?{id:'workspace'}:{status:'complete',revision:'revision-A',artifact}});
  context.outputArtifact=artifact;await vm.runInContext('editValidateOutput(outputArtifact)',context);
  assert.equal('review',node('editor-generation-result').attributes['data-state']);assert.match(node('editor-generation-result').innerHTML,/needs review/);
  assert.match(node('editor-output-validation').innerHTML,/sha-A/);assert.match(node('editor-output-validation').innerHTML,/profile-A/);
  assert.match(node('editor-output-validation').innerHTML,/output-validation.json\?revision=revision-A/);assert.match(node('editor-output-validation').innerHTML,/NEEDS REVIEW/);
  const opened=[];context.poll=async id=>opened.push(id);context.selectValidation=(source,engine)=>opened.push(source);
  await node('editor-view-output-log').events.click();assert.deepEqual(opened,['edited-audit','final']);
  vm.runInContext('editMarkDirty()',context);assert.ok(!node('editor-output-validation').innerHTML.includes('sha-A'));assert.ok(!node('editor-output-validation').innerHTML.includes('output-validation.json'));
});

test('A failed full validator never appears clean while the verified ZIP remains downloadable',async()=>{
  const {context,node}=setup();const artifact={path:'/tmp/edited.zip',filename:'edited.zip',revision:'revision-A',sha256:'sha-A',validation:{status:'incomplete',run_id:'failed-audit',role:'final',profile_id:'profile-A',decision:'VALIDATION INCOMPLETE',settings:{run_agency:true,run_mobility:false},engine_statuses:{technical:'complete',agency:'failed',mobility:'not_requested'},engine_counts:{technical:{error:0,warning:0},agency:null,mobility:null},issues:['Agency validator unavailable']}};
  vm.runInContext("editState.id='workspace';editState.report={ready:true,revision:'revision-A'};editState.dirty=false",context);
  context.fetch=async url=>({ok:true,json:async()=>url.endsWith('/validate')?{id:'workspace'}:{status:'complete',revision:'revision-A',artifact}});
  context.outputArtifact=artifact;await vm.runInContext('editValidateOutput(outputArtifact)',context);
  assert.equal('failed',node('editor-generation-result').attributes['data-state']);assert.match(node('editor-generation-result').innerHTML,/Validation incomplete/);
  assert.match(node('editor-output-validation').innerHTML,/Agency validator unavailable/);assert.match(node('editor-output-validation').innerHTML,/VALIDATION INCOMPLETE/);
  assert.match(node('editor-output-validation').innerHTML,/<td>failed<\/td><td>—<\/td>/);assert.match(node('editor-downloads').innerHTML,/Download edited.zip/);
});

test('Friendly edits stage quickly without requesting ZIP verification and remain labelled unverified',async()=>{
  const {context,node}=setup();const requests=[];
  context.editFetch=async(endpoint,payload)=>{requests.push(endpoint);return{};};
  context.editPoll=async()=>({report:{revision:'stage-rev',staged:true,ready:false,errors:[],files:[],calendar:{first_date:'2026-10-01',changed_dates:[]}}});
  context.editCatalogs=async()=>{};context.editRenderManage=()=>{};
  vm.runInContext("editState.id='workspace';editState.view='manage';editState.operations=[{id:'remove',type:'remove_routes',route_ids:['r19']}]",context);
  await vm.runInContext('editPreview({stageOnly:true})',context);
  assert.deepEqual(requests,['/workspace/stage']);assert.equal(false,node('editor-generate').disabled);
  assert.match(node('editor-review').innerHTML,/not yet verified/);assert.doesNotMatch(node('editor-review').innerHTML,/Preview verified/);
  assert.match(node('editor-status').textContent,/Changes staged/);assert.equal(false,vm.runInContext('editState.dirty',context));
});

test('Creating a ZIP from staged changes refreshes the verified report returned by generation',async()=>{
  const {context,node}=setup();const checked={revision:'current',ready:true,staged:false,errors:[]};const requests=[];
  context.editRenderReview=()=>{};
  context.editFetch=async(endpoint)=>{requests.push(endpoint);return endpoint.endsWith('/generate')?{}:{status:'complete',revision:'current',report:checked,artifact:{revision:'current',filename:'Corrected.zip',path:'/tmp/Corrected.zip'}};};
  vm.runInContext("editState.id='workspace';editState.report={revision:'current',ready:false,staged:true,errors:[]};editState.operations=[{id:'remove'}];editState.dirty=false",context);
  await vm.runInContext('editGenerate()',context);
  assert.deepEqual(requests,['/workspace/generate','/workspace/generation']);assert.equal(true,vm.runInContext('editState.report.ready',context));
  assert.match(node('editor-generation-result').innerHTML,/ZIP created/);assert.match(node('editor-downloads').innerHTML,/Corrected.zip/);
});

test('Deferred reference verification failure replaces the pending report and blocks another unresolved generation',async()=>{
  const {context,node}=setup();context.editRenderReview=()=>{};
  context.editFetch=async(endpoint)=>endpoint.endsWith('/generate')?{}:{status:'failed',revision:'current',report:{revision:'current',ready:false,staged:false,errors:[{message:'Unresolved reference'}]},error:{message:'Resolve the staged reference'}};
  vm.runInContext("editState.id='workspace';editState.report={revision:'current',ready:false,staged:true,errors:[]};editState.operations=[{id:'remove'}];editState.dirty=false",context);
  await vm.runInContext('editGenerate()',context);
  assert.equal(true,node('editor-generate').disabled);assert.match(node('editor-generation-result').innerHTML,/Resolve the staged reference/);
  assert.equal(1,vm.runInContext('editState.operations.length',context));assert.equal('',node('editor-downloads').innerHTML);
});

test('Advanced consolidation also uses quick staging and exposes changed-file filters before ZIP creation',async()=>{
  const {context,node}=setup();const requests=[];
  context.editFetch=async(endpoint,payload)=>{requests.push(endpoint);return{};};
  context.editPoll=async()=>({report:{revision:'consolidated',staged:true,ready:false,errors:[],files:[{file:'trips.txt',before_rows:2,after_rows:2,added:0,removed:0,updated:1}],calendar:{first_date:'2026-10-01',changed_dates:[]}}});
  context.editCatalogs=async()=>{};
  vm.runInContext("editState.id='workspace';editState.selected=new Set(['duplicate']);editState.consolidation={duplicate:'retained'};editState.attributes={duplicate:'target'}",context);
  node('editor-operation').value='consolidate_routes';
  await node('editor-stage').events.click();
  assert.deepEqual(requests,['/workspace/stage']);assert.equal(false,node('editor-generate').disabled);
  assert.equal('retained',vm.runInContext('editState.operations[0].mapping.duplicate',context));
  assert.match(node('editor-change-file').innerHTML,/trips.txt/);assert.match(node('editor-review').innerHTML,/not yet verified/);
});
