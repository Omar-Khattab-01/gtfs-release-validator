const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../gtfs_validator/web_assets/editor.js'),'utf8');
const friendly=fs.readFileSync(path.join(__dirname,'../gtfs_validator/web_assets/editor-ui.js'),'utf8');
const escape=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
function setup(){
  const nodes={};const node=id=>nodes[id] ||= {value:'',innerHTML:'',textContent:'',disabled:false,events:{},style:{},selectedOptions:[],options:[],
    classList:{add(){},remove(){},toggle(){}},addEventListener(type,fn){this.events[type]=fn;},
    insertAdjacentHTML(){},replaceChildren(){this.innerHTML='';},querySelectorAll(){return[];},querySelector(){return{};},setAttribute(){},showModal(){this.open=true;},close(){this.open=false;},scrollIntoView(){}};
  const context=vm.createContext({document:{getElementById:node,querySelector:node,querySelectorAll:()=>[]},escapeHtml:escape,crypto:{randomUUID:()=> 'operation-1'},setTimeout,clearTimeout});
  vm.runInContext(source,context);vm.runInContext(friendly,context);return {context,node};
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
