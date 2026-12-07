const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../gtfs_validator/web_assets/schedule.js'),'utf8');
const escape=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
function setup(fetch){
  const nodes={};
  const node=id=>nodes[id] ||= {value:'',innerHTML:'',textContent:'',open:false,selectedOptions:[{textContent:'HASTUS bus'}],classList:{contains:()=>true},
    events:{},addEventListener(type,fn){this.events[type]=fn;},replaceChildren(){this.innerHTML='';},
    querySelector:node,querySelectorAll:()=>[],showModal(){this.open=true;},close(){this.open=false;},focus(){}};
  const context=vm.createContext({document:{querySelector:node},fetch,escapeHtml:escape,URLSearchParams,currentRunId:'test',setTimeout,clearTimeout});
  vm.runInContext(script,context);
  node('#schedule-source').value='hastus';
  return {node,context};
}
const groups=active=>Object.fromEntries(['bus','line1','lines24','other'].map(key=>[key,{route_count:active&&key==='bus'?1:0,trip_count:active&&key==='bus'?2:0,service_ids:active&&key==='bus'?['SPECIAL']:[],added:[],removed:[],routes:[]}]));
const calendar={month:'2026-10',first_date:'2026-10-01',last_date:'2026-11-30',filtered:true,service_id:'SPECIAL',
  matching_dates:['2026-10-02'],matching_months:['2026-10','2026-11'],first_matching_date:'2026-10-02',last_matching_date:'2026-11-03',
  days:[{date:'2026-10-01',matches_filter:false,groups:groups(false)},{date:'2026-10-02',matches_filter:true,groups:groups(true)}]};

test('Route and service filters reach month and day requests; only matching dates are clickable',async()=>{
  const requests=[];
  const {node,context}=setup(async url=>{
    const query=new URL(url,'http://localhost').searchParams;requests.push(query);
    const result=query.has('catalog')?{routes:[{route_id:'a',route_short_name:'19',route_long_name:'Town'}],services:[{service_id:'SPECIAL',trip_count:2}]}:query.has('date')?{date:query.get('date'),groups:groups(true)}:calendar;
    return {ok:true,json:async()=>result};
  });
  node('#schedule-search').value='19';node('#schedule-service').value='SPECIAL';
  await vm.runInContext('loadSchedule()',context);
  assert.equal('SPECIAL',requests[1].get('service_id'));assert.equal('19',requests[1].get('search'));
  let html=node('#schedule-grid').innerHTML;
  assert.ok(html.includes('schedule-no-match'));assert.ok(!html.includes('data-day="2026-10-01"'));
  assert.ok(html.includes('data-day="2026-10-02"'));assert.ok(node('#schedule-route-options').innerHTML.includes('19'));
  assert.ok(node('#schedule-service').innerHTML.includes('SPECIAL'));
  assert.equal(true,node('#schedule-prev').disabled);assert.equal(false,node('#schedule-next').disabled);
  await vm.runInContext("openScheduleDay('2026-10-02')",context);
  assert.equal('SPECIAL',requests[2].get('service_id'));assert.equal('19',requests[2].get('search'));
  assert.ok(node('#schedule-dialog-body').innerHTML.includes('Service SPECIAL'));
  await vm.runInContext('moveScheduleMonth(1)',context);
  // Navigation reuses the catalog and jumps directly to the next matching month.
  assert.equal('2026-11',requests.at(-1).get('month'));
  assert.equal(1,requests.filter(query=>query.has('catalog')).length);
});

test('An obsolete catalog response cannot overwrite the newly selected export',async()=>{
  let resolveOld;
  const {node,context}=setup(async url=>{
    const query=new URL(url,'http://localhost').searchParams;
    if(query.has('catalog')&&query.get('source')==='hastus')return new Promise(resolve=>{resolveOld=resolve;});
    return {ok:true,json:async()=>query.has('catalog')?{routes:[],services:[{service_id:'RAIL',trip_count:5}]}:{...calendar,filtered:false,matching_months:null}};
  });
  const old=vm.runInContext('loadSchedule()',context);
  node('#schedule-source').value='rail';
  await vm.runInContext('loadSchedule()',context);
  resolveOld({ok:true,json:async()=>({routes:[],services:[{service_id:'OLD',trip_count:9}]})});
  await old;
  assert.ok(node('#schedule-service').innerHTML.includes('RAIL'));
  assert.ok(!node('#schedule-service').innerHTML.includes('OLD'));
});
