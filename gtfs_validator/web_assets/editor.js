const editElement=id=>document.getElementById('editor-'+id);
const editState={id:'',operations:[],report:null,catalog:null,source:null,selected:new Set(),routeChoices:{},consolidation:{},attributes:{},calendarDates:new Set(),busy:false,dirty:true,exceptionOffset:0,changeOffset:0,calendar:null,originalDates:[],pollSerial:0,calendarRequest:0};
function editCanGenerate(){return !!(editState.report?.ready||(editState.report?.staged&&!editState.report.errors?.length));}
const editNames={remove_services:'Remove service IDs from export',calendar:'Change service dates',remove_routes:'Remove routes',consolidate_routes:'Consolidate route IDs',import:'Import selected service',feed_dates:'Adjust declared feed dates',resolve_record:'Resolve a record'};
const editEscape=escapeHtml;
const editList=value=>String(value||'').split(/[\s,;]+/).filter(Boolean);
const editCount=(value,word)=>`${value} ${word}${value===1?'':'s'}`;
function editOperationLabel(id){const index=editState.operations.findIndex(operation=>operation.id===id);return index<0?'Earlier operation':`${index+1}. ${editNames[editState.operations[index].type]||editState.operations[index].type}`;}
const editDate=value=>/^\d{8}$/.test(value)?`${value.slice(0,4)}-${value.slice(4,6)}-${value.slice(6)}`:value;
function editShow(view){
  editState.view=view;
  document.querySelectorAll('[data-editor-section]').forEach(node=>node.classList.toggle('hidden',node.dataset.editorSection!==view));
  document.querySelectorAll('[data-editor-view]').forEach(node=>node.classList.toggle('active',node.dataset.editorView===view));
  if(view==='calendar')editLoadCalendar();if(view==='manage')editRenderManage();if(view==='exceptions')editLoadExceptions();if(view==='review')editLoadChanges();
}
function editOpen(){document.querySelector('#inspect-workflow').classList.add('hidden');editElement('workflow').classList.remove('hidden');document.querySelector('#return-validator').classList.remove('hidden');document.querySelector('#open-editor').classList.add('hidden');}
document.querySelector('#open-editor').addEventListener('click',editOpen);
document.querySelector('#return-validator').addEventListener('click',()=>{editElement('workflow').classList.add('hidden');document.querySelector('#inspect-workflow').classList.remove('hidden');document.querySelector('#return-validator').classList.add('hidden');document.querySelector('#open-editor').classList.remove('hidden');});
document.querySelectorAll('[data-editor-view]').forEach(button=>button.addEventListener('click',()=>editShow(button.dataset.editorView)));

async function editFetch(endpoint='',payload){
  const response=await fetch('/api/editors'+endpoint,{cache:'no-store',...(payload!==undefined?{method:'POST',headers:{'Content-Type':'application/json','X-GTFS-Validator':'1'},body:JSON.stringify(payload)}:{})});
  const data=await response.json();if(!response.ok){const error=new Error(data.error||'Editing request failed');error.status=response.status;throw error;}return data;
}
function editBusy(busy){
  editState.busy=busy;editElement('progress').classList.toggle('hidden',!busy||editState.generating);
  for(const id of ['load','stage','preview','undo','generate','close'])editElement(id).disabled=busy||(!editState.id&&id!=='load');
  editElement('generate').disabled=busy||editState.dirty||!editCanGenerate()||!!editState.outputNameError;
  editElement('undo').disabled=busy||!editState.operations.length;
  if(typeof editFriendlyBusy==='function')editFriendlyBusy(busy);
  if(typeof editOutputBusy==='function')editOutputBusy(busy);
}
function editProgress(data){
  const elapsed=Math.max(0,Math.floor(Number(data.elapsed_seconds)||0));
  for(const [text,bar,clock] of [['progress-text','progress-bar','progress-time'],['day-progress-text','day-progress-bar','day-progress-time']]){
    editElement(text).textContent=data.progress||'Preparing the current request…';
    editElement(clock).textContent=`${Math.floor(elapsed/60)}:${String(elapsed%60).padStart(2,'0')} elapsed`;
    const value=data.percent;const measured=typeof value==='number'&&Number.isFinite(value);
    editElement(bar).classList.toggle('editor-indeterminate',!measured);
    if(measured){const percent=Math.min(100,Math.max(0,value));editElement(bar).style.width=percent+'%';editElement(bar).setAttribute('aria-valuenow',percent);}
    else{editElement(bar).style.width='';editElement(bar).removeAttribute('aria-valuenow');}
  }
}
function editRequest(message){
  const context={workspace:editState.id,serial:++editState.pollSerial,requestId:crypto.randomUUID()};
  editProgress({progress:message,percent:null,elapsed_seconds:0});return context;
}
function editCheckRequest(context,data){
  if(context&&(context.serial!==editState.pollSerial||(context.workspace&&context.workspace!==editState.id))){const error=new Error('Editing request replaced');error.cancelled=true;throw error;}
  if(context?.requestId&&data?.request_id&&data.request_id!==context.requestId)throw new Error('The workspace is processing a different request. Your changes are staged; refresh the preview.');
}
async function editPoll(context={workspace:editState.id,serial:editState.pollSerial}){
  for(;;){
    editCheckRequest(context);
    const data=await editFetch('/'+context.workspace+'?summary=1');editCheckRequest(context,data);editProgress(data);
    if(data.status!=='running'){
      if(data.error)throw new Error(data.error.message);
      const complete=await editFetch('/'+context.workspace);editCheckRequest(context,complete);return complete;
    }
    await new Promise(resolve=>setTimeout(resolve,650));
  }
}
async function editCatalogs(context){
  const workspace=editState.id;const catalog=await editFetch(`/${workspace}/catalog`);editCheckRequest(context);
  const source=editState.sourcePath?await editFetch(`/${workspace}/catalog?source=source`):null;editCheckRequest(context);
  editState.catalog=catalog;editState.source=source;
  const selected=editElement('calendar-route').value;
  editElement('calendar-route').innerHTML='<option value="">All routes</option>'+editState.catalog.routes.map(route=>`<option value="${editEscape(route.route_id)}">${editRouteLabel(route)}</option>`).join('');
  editElement('calendar-route').value=editState.catalog.routes.some(route=>route.route_id===selected)?selected:'';
  editRenderForm();if(typeof editExportSummary==='function')editExportSummary();
}
function editRouteLabel(route){return editEscape(`${route.route_short_name||'—'} · ${route.route_long_name||''} [${route.route_id}]`);}
editElement('load').addEventListener('click',async()=>{
  if(editState.busy)return;
  if(editState.id&&editState.operations.length){editElement('status').textContent='Your staged work is still open. Download its report and close this workspace before opening different exports.';return;}
  const context=editRequest('Opening the selected exports');context.workspace='';
  try{
    editBusy(true);editElement('status').textContent='Opening exports…';
    if(editState.id){await editFetch('/'+editState.id+'/close',{});editState.id='';}
    const result=await editFetch('',{destination_path:editElement('destination').value,source_path:editElement('source').value,validation_options:typeof editValidationOptions==='function'?editValidationOptions():{},original_run_id:typeof currentRunId==='string'?currentRunId:'',request_id:context.requestId});editCheckRequest(context);
    editState.id=result.id;editState.sourcePath=editElement('source').value;editState.operations=[];editState.report=null;editState.selected.clear();editState.routeChoices={};editState.dirty=true;editState.calendarDates.clear();editState.focusDates=[];editState.manageSelected=new Set();editElement('month').value='';
    context.workspace=result.id;await editPoll(context);if(typeof editResetOutput==='function')editResetOutput();await editCatalogs(context);editElement('body').classList.remove('hidden');editRenderOperations();
    const first=editState.catalog.services.map(service=>service.first_date).filter(Boolean).sort()[0];editElement('month').value=first?.slice(0,7)||'';
    editElement('status').textContent='Workspace ready. Choose a day or route to edit.';editElement('downloads').replaceChildren();
    editElement('dirty').textContent='Choose an edit, or refresh the preview to prepare an unchanged export.';
    editElement('output-status').textContent='Apply an edit or refresh the preview before creating the ZIP.';
    editBusy(false);editShow('calendar');
  }catch(error){if(error.cancelled)return;editElement('status').textContent=error.message;editBusy(false);}
});
editElement('close').addEventListener('click',async()=>{try{await editFetch('/'+editState.id+'/close',{});editState.id='';editState.operations=[];editState.report=null;editElement('body').classList.add('hidden');if(typeof editResetOutput==='function')editResetOutput();editElement('status').textContent='Editing workspace closed.';editElement('file-panel').classList.remove('hidden');editElement('export-summary').classList.add('hidden');editBusy(false);}catch(error){editElement('status').textContent=error.message;}});
document.querySelectorAll('[data-editor-browse]').forEach(button=>button.addEventListener('click',async()=>{
  try{button.disabled=true;const response=await fetch('/api/pick-file',{method:'POST',headers:{'Content-Type':'application/json','X-GTFS-Validator':'1'},body:JSON.stringify({kind:'zip'})});const data=await response.json();if(!response.ok)throw new Error(data.error);if(data.path)document.getElementById(button.dataset.editorBrowse).value=data.path;}catch(error){editElement('status').textContent=error.message;}finally{button.disabled=false;}
}));

function editMarkDirty(){editElement('review').querySelector('[data-editor-stale]')?.remove?.();editElement('review').insertAdjacentHTML('afterbegin','<p class="editor-error" data-editor-stale>This preview is from an earlier staged list. Preview all changes again.</p>');document.querySelectorAll('[data-editor-report-download]').forEach(link=>{link.removeAttribute('href');link.textContent='Preview again to download the current report';});editState.dirty=true;editElement('dirty').textContent='Changes are staged. Preview all changes before creating output.';editElement('generate').disabled=true;editElement('downloads').replaceChildren();editState.lastArtifact=null;editElement('generation-result').classList.add('hidden');if(typeof editInvalidateValidation==='function')editInvalidateValidation();}
function editRenderOperations(){
  editElement('operations').innerHTML=editState.operations.map((operation,index)=>`<article class="editor-op"><strong>${index+1}. ${editEscape(editNames[operation.type]||operation.type)}</strong><p>${editEscape((operation.route_ids||Object.keys(operation.mapping||{})).join(', '))}${operation.service_ids?.length?' · '+editEscape(operation.service_ids.join(', ')):''}</p><div class="actions"><button type="button" class="button secondary" data-edit-op="${index}" data-edit-action="edit">Edit</button><button type="button" class="button secondary" data-edit-op="${index}" data-edit-action="up" ${!index?'disabled':''}>Move up</button><button type="button" class="button secondary" data-edit-op="${index}" data-edit-action="down" ${index===editState.operations.length-1?'disabled':''}>Move down</button><button type="button" class="button secondary" data-edit-op="${index}" data-edit-action="remove">Remove</button></div></article>`).join('')||'<p class="quiet">No operations staged.</p>';
  editElement('change-count').textContent=editState.operations.length?editCount(editState.operations.length,'staged change'):'No changes yet';
  editElement('operations-summary').textContent=`Change list (${editState.operations.length})`;
  editBusy(editState.busy);
}
editElement('operations').addEventListener('click',event=>{
  const button=event.target.closest('[data-edit-op]');if(!button||editState.busy)return;const index=Number(button.dataset.editOp);const action=button.dataset.editAction;
  if(action==='edit'){
    editDetail('Edit staged operation',`<p>Edit the values below; the operation keeps its position. A new preview will verify the result.</p><textarea id="editor-operation-json" aria-label="Staged operation JSON">${editEscape(JSON.stringify(Object.fromEntries(Object.entries(editState.operations[index]).filter(([key])=>key!=='id')),null,2))}</textarea><button type="button" id="editor-save-operation">Save staged operation</button>`);
    document.querySelector('#editor-save-operation').addEventListener('click',()=>{try{const value=JSON.parse(document.querySelector('#editor-operation-json').value);value.id=editState.operations[index].id;editState.operations[index]=value;editMarkDirty();editRenderOperations();editElement('detail-dialog').close();}catch(error){editElement('status').textContent=error.message;}});return;
  }
  if(action==='remove')editState.operations.splice(index,1);
  else {const other=index+(action==='up'?-1:1);[editState.operations[index],editState.operations[other]]=[editState.operations[other],editState.operations[index]];}
  editMarkDirty();editRenderOperations();
});
editElement('undo').addEventListener('click',()=>{editState.operations.pop();editMarkDirty();editRenderOperations();if(['calendar','manage'].includes(editState.view))editPreview({stageOnly:true});});
function editFormRoutes(){return (editElement('operation').value==='import'?editState.source:editState.catalog)?.routes||[];}
function editRenderForm(){
  editElement('source-dates').replaceChildren();
  const kind=editElement('operation').value;const importing=kind==='import';const dates=kind==='calendar'||importing;
  for(const [id,visible] of [['route-controls',!['feed_dates','resolve_record'].includes(kind)],['calendar-controls',kind==='calendar'],['schedule-controls',dates],['date-controls',dates],['consolidation',kind==='consolidate_routes'],['import-choices',importing],['feed-dates',kind==='feed_dates'],['resolve',kind==='resolve_record'],['advanced',dates]])editElement(id).classList.toggle('hidden',!visible);
  editElement('route-help').textContent=importing?'Select source routes. No other routes will be pulled in through a shared service ID.':'Select exact destination route IDs. Public route numbers do not establish identity.';
  const needle=editElement('route-search').value.toLocaleLowerCase();
  const routes=editFormRoutes().filter(route=>`${route.route_id} ${route.route_short_name} ${route.route_long_name}`.toLocaleLowerCase().includes(needle)).sort((a,b)=>String(a.route_short_name||a.route_id).localeCompare(String(b.route_short_name||b.route_id),undefined,{numeric:true}));
  editElement('route-picker').innerHTML=routes.map(route=>`<label><input type="checkbox" data-edit-route="${editEscape(route.route_id)}" ${editState.selected.has(route.route_id)?'checked':''}><span><strong>${editRouteLabel(route)}</strong><small>${editCount(route.trip_count,'trip')} · ${editCount(route.services.length,'schedule')}</small></span></label>`).join('')||'<p>No routes available. Supply a source export to import routes.</p>';
  editElement('route-count').textContent=editCount(editState.selected.size,'selected route ID');
  editRenderSchedules();editRenderChoices();
  editElement('date-mode').querySelector('option[value="all"]').disabled=!importing;
  if(!importing&&editElement('date-mode').value==='all')editElement('date-mode').value='dates';editDatesMode();
}
function editRenderSchedules(){
  const options=new Map();
  const whole=editElement('whole-service').checked&&editElement('operation').value==='calendar';
  const routes=editFormRoutes().filter(route=>whole||!editState.selected.size||editState.selected.has(route.route_id));
  for(const route of routes)for(const service of route.services){const previous=options.get(service.service_id);options.set(service.service_id,{...service,trip_count:(previous?.trip_count||0)+service.trip_count});}
  if(whole)for(const service of editState.catalog?.services||[])options.set(service.service_id,service);
  const selected=new Set([...editElement('services').selectedOptions].map(option=>option.value));
  editElement('services').innerHTML=[...options.values()].sort((a,b)=>a.service_id.localeCompare(b.service_id,undefined,{numeric:true})).map(service=>`<option value="${editEscape(service.service_id)}" ${selected.has(service.service_id)?'selected':''}>${editEscape(service.service_id)} · ${editCount(service.trip_count,'trip')} · ${editCount(service.date_count,'date')}</option>`).join('');
}
function editRenderChoices(){
  const destination=editState.catalog?.routes||[];
  const options=destination.map(route=>`<option value="${editEscape(route.route_id)}">${editRouteLabel(route)}</option>`).join('');
  const selected=editFormRoutes().filter(route=>editState.selected.has(route.route_id));
  editElement('consolidation').innerHTML=selected.map(route=>`<div class="editor-route-choice"><strong>${editRouteLabel(route)}</strong><label>Retained destination route<select data-edit-retain="${editEscape(route.route_id)}"><option value="">Choose retained route</option>${options}</select></label><label>Route attributes to keep<select data-edit-attributes="${editEscape(route.route_id)}"><option value="target">Use retained route attributes</option><option value="source">Use ${editEscape(route.route_id)} attributes</option></select></label><div data-edit-route-differences="${editEscape(route.route_id)}"></div></div>`).join('');
  editElement('import-choices').innerHTML='<button type="button" class="button secondary" id="editor-separate-all">Keep all selected routes separate</button>'+selected.map(route=>`<div class="editor-route-choice"><strong>${editRouteLabel(route)}</strong><label>Destination route choice<select data-edit-attach="${editEscape(route.route_id)}"><option value="">Choose explicitly</option><option value="@separate">Keep a separate route entry</option>${destination.map(target=>`<option value="${editEscape(target.route_id)}">Attach to ${editRouteLabel(target)}</option>`).join('')}</select></label><div data-edit-import-difference="${editEscape(route.route_id)}"></div></div>`).join('');
  document.querySelectorAll('[data-edit-attach]').forEach(select=>{select.value=editState.routeChoices[select.dataset.editAttach]||'';select.addEventListener('change',()=>{editState.routeChoices[select.dataset.editAttach]=select.value;editImportDifferences();});});
  document.querySelectorAll('[data-edit-retain]').forEach(select=>{select.value=editState.consolidation[select.dataset.editRetain]||'';select.addEventListener('change',()=>{editState.consolidation[select.dataset.editRetain]=select.value;editRenderDifferences();});});
  document.querySelectorAll('[data-edit-attributes]').forEach(select=>{select.value=editState.attributes[select.dataset.editAttributes]||'target';select.addEventListener('change',()=>editState.attributes[select.dataset.editAttributes]=select.value);});
  document.querySelector('#editor-separate-all')?.addEventListener('click',()=>{selected.forEach(route=>editState.routeChoices[route.route_id]='@separate');editRenderChoices();});
  editRenderDifferences();editImportDifferences();
}
function editImportDifferences(){
  document.querySelectorAll('[data-edit-import-difference]').forEach(node=>{
    const source=editState.source?.routes.find(route=>route.route_id===node.dataset.editImportDifference);const target=editState.catalog?.routes.find(route=>route.route_id===editState.routeChoices[source?.route_id]);
    if(!source||!target){node.replaceChildren();return;}
    const keys=[...new Set([...Object.keys(source),...Object.keys(target)])].filter(key=>!['services','trip_count'].includes(key)&&source[key]!==target[key]);
    node.innerHTML=`<details><summary>${keys.length} differences from the selected destination route</summary><p>Attachment retains the destination route attributes.</p><table><thead><tr><th>Field</th><th>Source</th><th>Destination</th></tr></thead><tbody>${keys.map(key=>`<tr><td>${editEscape(key)}</td><td>${editEscape(source[key])}</td><td>${editEscape(target[key])}</td></tr>`).join('')}</tbody></table></details>`;
  });
}
function editRenderDifferences(){
  document.querySelectorAll('[data-edit-route-differences]').forEach(node=>{
    const source=editState.catalog?.routes.find(route=>route.route_id===node.dataset.editRouteDifferences);const target=editState.catalog?.routes.find(route=>route.route_id===editState.consolidation[source?.route_id]);
    if(!target){node.replaceChildren();return;}
    const keys=Object.keys(source).filter(key=>!['services','trip_count','route_id'].includes(key)&&source[key]!==target[key]);
    node.innerHTML=`<details><summary>${keys.length} route attribute differences</summary><table><thead><tr><th>Field</th><th>Redundant route</th><th>Retained route</th></tr></thead><tbody>${keys.map(key=>`<tr><td>${editEscape(key)}</td><td>${editEscape(source[key])}</td><td>${editEscape(target[key])}</td></tr>`).join('')}</tbody></table></details>`;
  });
}
editElement('operation').addEventListener('change',()=>{editState.selected.clear();editState.originalDates=[];editRenderForm();});
editElement('route-search').addEventListener('input',editRenderForm);
editElement('whole-service').addEventListener('change',editRenderSchedules);
editElement('route-picker').addEventListener('change',event=>{const id=event.target.dataset.editRoute;if(id===undefined)return;event.target.checked?editState.selected.add(id):editState.selected.delete(id);editRenderForm();});
['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].forEach((label,index)=>editElement('weekdays').insertAdjacentHTML('beforeend',`<label><input type="checkbox" value="${index}" checked>${label}</label>`));
function editDatesMode(){const mode=editElement('date-mode').value;editElement('range').classList.toggle('hidden',mode!=='range');editElement('single-dates').classList.toggle('hidden',mode!=='dates');}
editElement('date-mode').addEventListener('change',editDatesMode);
editElement('add-date-button').addEventListener('click',()=>{const dates=new Set(editList(editElement('date-list').value));if(editElement('add-date').value)dates.add(editElement('add-date').value);editElement('date-list').value=[...dates].sort().join('\n');editElement('source-dates').replaceChildren();});
function editDateSpec(){return {mode:editElement('date-mode').value,dates:editList(editElement('date-list').value).map(editDate),start:editElement('start').value,end:editElement('end').value,weekdays:[...editElement('weekdays').querySelectorAll('input:checked')].map(input=>Number(input.value)),exclude:editList(editElement('exclusions').value).map(editDate)};}
function editSelectedDates(spec,available=[]){
  let dates=spec.mode==='all'?[...available]:spec.dates;
  if(spec.mode==='range'){
    if(!spec.start||!spec.end||spec.start>spec.end)throw Error('Choose an ordered date range.');
    const start=Date.parse(spec.start+'T00:00:00Z'),end=Date.parse(spec.end+'T00:00:00Z');if((end-start)/86400000>3660)throw Error('Choose a range of at most ten years.');
    dates=[];for(let value=start;value<=end;value+=86400000){const current=new Date(value);if(spec.weekdays.includes((current.getUTCDay()+6)%7))dates.push(current.toISOString().slice(0,10));}
  }
  return [...new Set(dates)].filter(value=>!spec.exclude.includes(value)).sort();
}
editElement('preview-dates').addEventListener('click',async()=>{try{
  const selected=[...editElement('services').selectedOptions].map(option=>option.value);if(!selected.length)throw Error('Select schedules to preview.');
  const source=editElement('operation').value==='import'?'source':'destination';const query=new URLSearchParams({source});selected.forEach(sid=>query.append('service_id',sid));
  const data=await editFetch(`/${editState.id}/dates?${query}`);const spec=editDateSpec();
  editElement('source-dates').innerHTML=Object.entries(data.services).map(([sid,dates])=>{const requested=editSelectedDates(spec,dates);const actual=requested.filter(value=>dates.includes(value));return `<details><summary>${editEscape(sid)} · ${editCount(actual.length,'operating date')} · ${editCount(requested.length,'selected date')}</summary><p>${editEscape(actual.join(', ')||'No current operation on these dates')}</p>${source==='source'&&actual.length!==requested.length?'<p>Dates with no source operation will not be imported.</p>':''}</details>`;}).join('');
}catch(error){editElement('status').textContent=error.message;}});

editElement('stage').addEventListener('click',async()=>{try{
  const type=editElement('operation').value;const operation={id:crypto.randomUUID(),type};const routes=[...editState.selected];
  if(type==='remove_routes'||type==='import')operation.route_ids=routes;
  if(['remove_routes','consolidate_routes','import'].includes(type)&&!routes.length)throw Error('Select exact route IDs first.');
  if(type==='consolidate_routes'){
    operation.mapping={};operation.attributes={};
    for(const rid of routes){const target=editState.consolidation[rid];if(!target)throw Error('Choose a retained route for '+rid);operation.mapping[rid]=target;const choice=editState.attributes[rid]==='source'?rid:target;if(operation.attributes[target]&&operation.attributes[target]!==choice)throw Error('Choose one consistent route attribute record for '+target);operation.attributes[target]=choice;}
  }
  if(type==='calendar'||type==='import'){
    operation.service_ids=[...editElement('services').selectedOptions].map(option=>option.value);if(!operation.service_ids.length)throw Error('Choose the service IDs / schedules to use.');
    operation.dates=editDateSpec();if(operation.dates.mode!=='all'&&!editSelectedDates(operation.dates).length)throw Error('Select dates.');
    operation.trip_ids=editList(editElement('trip-ids').value);
    if(type==='calendar'){
      operation.action=editElement('calendar-action').value;operation.route_ids=editElement('whole-service').checked?[]:routes;
      if(!editElement('whole-service').checked&&!routes.length&&!operation.trip_ids.length)throw Error('Select routes/trips or explicitly apply to the entire service.');
      if(editState.originalDates.length)operation.original_dates=editState.originalDates;
    }else{
      operation.route_choices={};for(const rid of routes){const choice=editState.routeChoices[rid];if(!choice)throw Error('Choose separate or attach for '+rid);operation.route_choices[rid]=choice==='@separate'?{mode:'separate'}:{mode:'attach',target_id:choice};}
      operation.id_mappings=editElement('id-mappings').value.trim()?JSON.parse(editElement('id-mappings').value):{};
      operation.exclude_optional_rows=editElement('optional-exclusions').value.trim()?JSON.parse(editElement('optional-exclusions').value):{};
      operation.allow_duplicates=editElement('allow-duplicates').checked;
    }
  }
  if(type==='feed_dates'){operation.start=editElement('feed-start').value;operation.end=editElement('feed-end').value;operation.publisher={feed_publisher_name:editElement('publisher-name').value,feed_publisher_url:editElement('publisher-url').value,feed_lang:editElement('publisher-language').value};if(!operation.start||!operation.end)throw Error('Choose explicit feed start and end dates.');}
  if(type==='resolve_record'){operation.file=editElement('resolve-file').value.trim();operation.row_id=Number(editElement('resolve-row').value);operation.action=editElement('resolve-action').value;operation.fields=editElement('resolve-fields').value.trim()?JSON.parse(editElement('resolve-fields').value):{};if(!operation.file||operation.row_id<1)throw Error('Choose the flagged file and staging record ID.');}
  editState.originalDates=[];editShow('stage');await editQuickStage(operation);
}catch(error){editElement('status').textContent=error.message;}});

async function editPreview({stageOnly=false}={}){
  if(editState.busy)return;
  const context=editRequest('Preparing the current staged changes');const operations=JSON.parse(JSON.stringify(editState.operations));
  const checkStaged=()=>{if(JSON.stringify(operations)!==JSON.stringify(editState.operations))throw new Error('The staged list changed during processing. Refresh the preview for the current changes.');};
  try{
    editBusy(true);editElement('status').textContent='Preparing the current staged changes…';
    await editFetch('/'+context.workspace+(stageOnly?'/stage':'/preview'),{operations,request_id:context.requestId});
    const data=await editPoll(context);checkStaged();await editCatalogs(context);checkStaged();
    editState.report=data.report;editState.dirty=false;editRenderReview();editRenderOperations();
    editElement('dirty').textContent=data.report.staged?'Changes staged. Verification runs when creating the ZIP.':'Preview matches the current staged operations.';
    editElement('month').value||=editState.report.calendar.first_date.slice(0,7);
    editElement('status').textContent=data.report.staged&&!data.report.errors.length?'Changes staged. Continue editing, or create the verified ZIP.':data.report.ready?'Preview verified. Review the changes before creating a ZIP.':'Resolve the listed issues. All operations remain staged.';
    editBusy(false);if(editState.view==='calendar')await editLoadCalendar();if(editState.view==='manage')editRenderManage();
  }catch(error){if(error.cancelled)return;editElement('status').textContent=error.message;editState.dirty=true;editBusy(false);}
}
editElement('preview').addEventListener('click',editPreview);
function editRenderReview(){
  const report=editState.report;if(!report)return;
  const selected=editElement('change-file').value;editElement('change-file').innerHTML='<option value="">All changed files</option>'+report.files.map(file=>`<option>${editEscape(file.file)}</option>`).join('');editElement('change-file').value=selected;
  if(report.staged){
    editElement('review').innerHTML=`<p><strong>Changes staged · not yet verified</strong></p><p>Continue editing, or choose Create verified ZIP to run the complete reference, content, validation and archive checks.</p>${report.errors.map(error=>`<div class="editor-error"><strong>${editEscape(error.message)}</strong><pre>${editEscape(JSON.stringify(error.details||{},null,2))}</pre></div>`).join('')}<div class="table-wrap"><table><thead><tr><th>File</th><th>Rows before → after</th><th>Added</th><th>Removed</th><th>Field updates</th></tr></thead><tbody>${report.files.map(file=>`<tr><td>${editEscape(file.file)}</td><td>${file.before_rows} → ${file.after_rows}</td><td>${file.added}</td><td>${file.removed}</td><td>${file.updated}</td></tr>`).join('')}</tbody></table></div><details><summary>Calendar impact</summary><pre>${editEscape(JSON.stringify(report.calendar.changed_dates,null,2))}</pre></details>`;
    editElement('output-status').textContent=report.errors[0]?.message||'Create verified ZIP will check and validate all staged changes before offering the download.';
    if(typeof editValidateOutputName==='function')editValidateOutputName();return;
  }
  editElement('review').innerHTML=`<div class="${report.ready?'editor-success':'editor-error'}"><strong>${report.ready?(report.limitations.length?'Preview checked · review coverage notes':'Preview verified'):'Needs resolution'}</strong><p>${report.files.length} changed files · ${report.content_verification.changed_rows_verified} changed rows verified</p></div><p>${editEscape(Object.entries(report.record_actions||{}).map(([action,count])=>count+' '+action).join(' · '))}</p>${report.errors.map(error=>`<div class="editor-error"><strong>${editEscape(error.message)}</strong>${error.operation?'<p>Operation '+editEscape(editOperationLabel(error.operation))+'</p>':''}<details><summary>Conflicting records / details</summary><pre>${editEscape(JSON.stringify(error.details||{},null,2))}</pre></details></div>`).join('')}<div class="table-wrap"><table><thead><tr><th>File</th><th>Rows before → after</th><th>Added</th><th>Removed</th><th>Field updates</th></tr></thead><tbody>${report.files.map(file=>`<tr><td>${editEscape(file.file)}</td><td>${file.before_rows} → ${file.after_rows}</td><td>${file.added}</td><td>${file.removed}</td><td>${file.updated}</td></tr>`).join('')}</tbody></table></div><details><summary>Calendar impact and routes losing service</summary><pre>${editEscape(JSON.stringify(report.calendar.changed_dates,null,2))}</pre></details><details><summary>Preview checks before / after</summary><p>These checks protect the staged edit. The generated ZIP receives a separate full validation log using the selected validation settings.</p><p>Before: ${editEscape(JSON.stringify(report.validation.before_counts))}</p><p>After: ${editEscape(JSON.stringify(report.validation.after_counts))}</p><pre>${editEscape(JSON.stringify(report.validation.introduced,null,2))}</pre><p>Existing findings are retained separately from introduced findings.</p></details><details><summary>Dependency checks</summary><pre>${editEscape(JSON.stringify(report.dependencies,null,2))}</pre></details><details><summary>Import and operation report (${report.notices.length})</summary><pre>${editEscape(JSON.stringify(report.notices,null,2))}</pre></details><details><summary>Content and ZIP permission verification</summary><p>Stored files: ${editEscape(report.archive_verification.stored_permissions)}</p><p>Extraction: ${editEscape(report.archive_verification.extraction.status)}</p><pre>${editEscape(JSON.stringify(report.archive_verification,null,2))}</pre></details>${report.limitations.length?`<details open><summary>Files with limited relationship coverage</summary>${report.limitations.map(item=>`<p><strong>${editEscape(item.file)}</strong> · ${editEscape(item.message)}</p>`).join('')}</details>`:''}<div class="actions"><a href="/api/editors/${editState.id}/report.json" data-editor-report-download download>Download complete change report</a><a href="/api/editors/${editState.id}/crosswalk.csv" data-editor-report-download download>Download ID crosswalk</a></div>`;
  editElement('output-status').textContent=report.ready?'Content, registered references and archive permissions verified.':report.errors[0]?.message||'Resolve the preview issues.';
}
async function editLoadChanges(){if(!editState.id||editState.busy)return;try{
  const query=new URLSearchParams({file:editElement('change-file').value,offset:editState.changeOffset});const data=await editFetch(`/${editState.id}/changes?${query}`);
  editElement('changes').innerHTML=data.rows.map(row=>`<details class="editor-op"><summary>${editEscape(row.file)} · record ${row.row_id} · ${row.before===null?'Added':row.after===null?'Removed':'Updated'} · operation ${editEscape(editOperationLabel(row.operation))}</summary><table class="editor-field-changes"><thead><tr><th>Field</th><th>Before</th><th>After</th></tr></thead><tbody>${[...new Set([...Object.keys(row.before||{}),...Object.keys(row.after||{})])].map(field=>`<tr class="${row.fields.includes(field)?'evidence-row':''}"><td>${editEscape(field)}</td><td>${editEscape(row.before?.[field]??'—')}</td><td>${editEscape(row.after?.[field]??'—')}</td></tr>`).join('')}</tbody></table></details>`).join('')||'<p>No changed rows in this view.</p>';
  editElement('changes-page').textContent=`${data.total?data.offset+1:0}–${Math.min(data.offset+50,data.total)} of ${data.total}`;editElement('changes-prev').disabled=!data.offset;editElement('changes-next').disabled=data.offset+50>=data.total;
}catch(error){editElement('status').textContent=error.message;}}
editElement('change-file').addEventListener('change',()=>{editState.changeOffset=0;editLoadChanges();});
for(const [name,delta] of [['changes-prev',-50],['changes-next',50]])editElement(name).addEventListener('click',()=>{editState.changeOffset+=delta;editLoadChanges();});

function editDetail(title,html){editElement('detail-title').textContent=title;editElement('detail-body').innerHTML=html;editElement('detail-dialog').showModal();}
editElement('detail-close').addEventListener('click',()=>editElement('detail-dialog').close());
async function editLoadExceptions(){if(!editState.id||editState.busy)return;try{
  const query=new URLSearchParams({offset:editState.exceptionOffset,search:editElement('exception-search').value});const data=await editFetch(`/${editState.id}/exceptions?${query}`);editState.exceptions=data.rows;
  editElement('exceptions').innerHTML=data.rows.map((row,index)=>`<article class="editor-exception"><div><strong>${editEscape(row.date)} · ${row.exception_type==='1'?'Added':'Removed'} · ${editEscape(row.service_id)}</strong><p>${row.routes.map(route=>`${editRouteLabel(route)} · ${editCount(route.trip_count,'trip')}`).join('<br>')||'No linked routes'}</p><small>${editCount(row.trip_count,'affected trip')} · Staging record ${row.row_id}${row.duplicate_count>1?' · Duplicate service/date':''} · ${row.origin.startsWith('imported')?'Imported source':row.origin.startsWith('edit:')?'Current edit':'Original destination'}</small></div><div class="actions"><button type="button" class="button secondary" data-edit-exception="${index}" data-edit-exception-action="change">Modify</button><button type="button" class="button secondary" data-edit-exception="${index}" data-edit-exception-action="delete">Delete exception</button></div></article>`).join('')||'<p>No matching dated exceptions.</p>';
  editElement('exceptions-page').textContent=`${data.total?data.offset+1:0}–${Math.min(data.total,data.offset+50)} of ${data.total}`;editElement('exceptions-prev').disabled=!data.offset;editElement('exceptions-next').disabled=data.offset+50>=data.total;
}catch(error){editElement('status').textContent=error.message;}}
editElement('exceptions').addEventListener('click',event=>{if(editState.busy)return;const button=event.target.closest('[data-edit-exception]');if(!button)return;const row=editState.exceptions[Number(button.dataset.editException)];if(row.duplicate_count>1){if(button.dataset.editExceptionAction==='delete'){editState.operations.push({id:crypto.randomUUID(),type:'resolve_record',file:'calendar_dates.txt',row_id:row.row_id,action:'delete'});editMarkDirty();editRenderOperations();editElement('status').textContent='Exact duplicate record deletion staged. Preview the effective service before creating output.';}else{editElement('operation').value='resolve_record';editElement('resolve-file').value='calendar_dates.txt';editElement('resolve-row').value=row.row_id;editElement('resolve-action').value='update';editElement('resolve-fields').value=JSON.stringify({date:row.date.replaceAll('-',''),exception_type:row.exception_type},null,2);editRenderForm();}editShow('stage');return;}editElement('operation').value='calendar';editState.selected=new Set(row.routes.map(route=>route.route_id));editElement('whole-service').checked=true;editElement('calendar-action').value=button.dataset.editExceptionAction==='delete'?'delete_exception':row.exception_type==='1'?'add':'remove';editElement('date-mode').value='dates';editElement('date-list').value=row.date;editState.originalDates=[row.date];editRenderForm();[...editElement('services').options].forEach(option=>option.selected=option.value===row.service_id);editShow('stage');editElement('status').textContent='Review the scope and action, then stage and preview the change. Deleting this exception '+(row.exception_type==='2'?'may restore service from the weekly calendar.':'may remove service on this date.');});
let editSearchTimer;editElement('exception-search').addEventListener('input',()=>{clearTimeout(editSearchTimer);editState.exceptionOffset=0;editSearchTimer=setTimeout(editLoadExceptions,220);});
for(const [name,delta] of [['exceptions-prev',-50],['exceptions-next',50]])editElement(name).addEventListener('click',()=>{editState.exceptionOffset+=delta;editLoadExceptions();});

for(const id of ['services','date-list','start','end','exclusions','date-mode'])editElement(id).addEventListener('input',()=>editElement('source-dates').replaceChildren());
editElement('weekdays').addEventListener('change',()=>editElement('source-dates').replaceChildren());
