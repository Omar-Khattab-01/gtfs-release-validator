/* Calendar-first controls. All actions use the same staged, verified editor. */
Object.assign(editState,{focusDates:[],dayData:null,dayRequest:0,dayLoading:false,manageKind:'routes',manageSelected:new Set()});
const editSort=(a,b)=>String(a).localeCompare(String(b),undefined,{numeric:true});
const editDateLabel=value=>new Intl.DateTimeFormat(undefined,{weekday:'short',month:'short',day:'numeric',year:'numeric',timeZone:'UTC'}).format(new Date(value+'T12:00:00Z'));
function editExportSummary(){
  const routes=editState.catalog?.routes||[];const name=editElement('destination').value.replaceAll('\\','/').split('/').pop().replace(/^["']|["']$/g,'');
  editElement('export-name').innerHTML=`<strong>${editEscape(name)}</strong><span>${editCount(routes.length,'route')} · ${editCount(routes.reduce((sum,route)=>sum+route.trip_count,0),'trip')}</span>`;
  editElement('file-panel').classList.add('hidden');editElement('export-summary').classList.remove('hidden');
}
editElement('change-files').addEventListener('click',()=>{editElement('file-panel').classList.remove('hidden');editElement('export-summary').classList.add('hidden');});
function editRouteBadges(routes){return routes.map(route=>{
  const color=/^[0-9a-f]{6}$/i.test(route.route_color||'')?route.route_color:'475569';
  const text=/^[0-9a-f]{6}$/i.test(route.route_text_color||'')?route.route_text_color:'FFFFFF';
  return `<span class="editor-route-badge" style="background:#${color};color:#${text}" title="${editEscape(route.route_long_name||'')} [${editEscape(route.route_id)}]">${editEscape(route.route_short_name||route.route_id)}</span>`;
}).join('');}
function editFriendlyBusy(busy){
  const dayBusy=busy||editState.dayLoading;
  for(const id of ['day-add-button','manage-remove','use-dates','review-button'])editElement(id).disabled=busy||!editState.id;
  editElement('use-dates').disabled=busy||!editState.calendarDates.size;
  editElement('manage-remove').disabled=busy||!editState.manageSelected.size;
  editElement('day-add-button').disabled=dayBusy||!editState.dayData||!editElement('day-add-service').value||!editState.focusDates.length||editDayAlreadyActive(editElement('day-add-service').value);
  editElement('day-progress').classList.toggle('hidden',!busy||editState.generating);
  for(const node of document.querySelectorAll('[data-edit-day-action]'))node.disabled=dayBusy;
  for(const node of document.querySelectorAll('[data-edit-manage-id], #editor-confirm-removal'))node.disabled=busy;
  for(const id of ['day-scope','day-add-service'])editElement(id).disabled=dayBusy;
  for(const id of ['manage-routes','manage-services'])editElement(id).disabled=busy;
}
editElement('review-button').addEventListener('click',()=>editShow('review'));
editElement('import-shortcut').addEventListener('click',()=>{editElement('operation').value='import';editState.selected.clear();editRenderForm();editShow('stage');});

function editCalendarSelection(){
  editElement('date-count').textContent=editState.calendarDates.size?editCount(editState.calendarDates.size,'selected date'):'No dates selected';
  editElement('use-dates').disabled=editState.busy||!editState.calendarDates.size;
}
async function editLoadCalendar(){
  if(!editState.id||editState.busy)return;
  const request=++editState.calendarRequest;const workspace=editState.id;const serial=editState.pollSerial;
  try{
    const query=new URLSearchParams({month:editElement('month').value||''});
    if(editElement('calendar-route').value)query.set('route_id',editElement('calendar-route').value);
    const data=await editFetch(`/${workspace}/calendar?${query}`);
    if(request!==editState.calendarRequest||workspace!==editState.id||serial!==editState.pollSerial||editState.busy)return;
    editState.calendar=data;editElement('month').value=data.month;
    const blanks=new Date(data.month+'-01T12:00:00Z').getUTCDay();
    editElement('calendar-grid').innerHTML=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'].map(value=>`<div class="schedule-weekday">${value}</div>`).join('')+'<div class="schedule-blank"></div>'.repeat(blanks)+data.after.map((after,index)=>{
      const before=data.before[index];const changed=JSON.stringify(before)!==JSON.stringify(after);
      const selected=editState.calendarDates.has(after.date);const focused=editState.focusDates.includes(after.date);
      return `<div class="editor-day ${changed?'changed':''} ${selected?'selected':''} ${focused?'focused':''}"><div class="editor-day-heading"><button type="button" class="editor-day-number" data-edit-open-day="${after.date}" aria-label="Edit ${editDateLabel(after.date)}">${Number(after.date.slice(-2))}</button><label><input type="checkbox" data-edit-date="${after.date}" aria-label="Select ${after.date}" ${selected?'checked':''}></label></div><button type="button" class="editor-day-content" data-edit-open-day="${after.date}" aria-label="View services on ${after.date}">${after.active_service_ids.slice(0,3).map(sid=>`<span class="editor-service-chip" title="${editEscape(sid)}">${editEscape(sid)}</span>`).join('')||'<span class="editor-no-service">No service</span>'}${after.active_service_ids.length>3?`<span class="editor-more-services">+${after.active_service_ids.length-3} more service IDs</span>`:''}<span class="editor-day-totals">${editCount(after.routes.length,'route')} · ${editCount(after.trip_count,'trip')}</span>${changed?'<span class="editor-day-edited">Edited</span>':''}</button></div>`;
    }).join('');
    editCalendarSelection();if(editState.focusDates.length)await editLoadDay();
  }catch(error){if(request===editState.calendarRequest&&workspace===editState.id&&serial===editState.pollSerial&&!editState.busy)editElement('status').textContent=error.message;}
}
editElement('refresh-calendar').addEventListener('click',editLoadCalendar);
editElement('month').addEventListener('change',editLoadCalendar);
editElement('calendar-route').addEventListener('change',()=>{editState.focusDates=[];editElement('day-panel').classList.add('hidden');editLoadCalendar();});
for(const [id,delta] of [['month-prev',-1],['month-next',1]])editElement(id).addEventListener('click',()=>{
  const [year,month]=editElement('month').value.split('-').map(Number);const target=new Date(Date.UTC(year,month-1+delta,1));editElement('month').value=target.toISOString().slice(0,7);editLoadCalendar();
});
editElement('calendar-grid').addEventListener('change',event=>{
  const value=event.target.dataset.editDate;if(!value)return;
  event.target.checked?editState.calendarDates.add(value):editState.calendarDates.delete(value);
  event.target.closest('.editor-day').classList.toggle('selected',event.target.checked);editCalendarSelection();
});
editElement('calendar-grid').addEventListener('click',event=>{const button=event.target.closest('[data-edit-open-day]');if(button)editOpenDay([button.dataset.editOpenDay]);});
editElement('use-dates').addEventListener('click',()=>editOpenDay([...editState.calendarDates].sort()));
editElement('clear-dates').addEventListener('click',()=>{editState.calendarDates.clear();editCalendarSelection();document.querySelectorAll('[data-edit-date]').forEach(node=>{node.checked=false;node.closest('.editor-day').classList.remove('selected');});});
editElement('day-close').addEventListener('click',()=>editElement('day-panel').close());
editElement('day-panel').addEventListener('close',()=>{editState.focusDates=[];editState.dayLoading=false;editState.dayRequest++;editElement('day-panel').classList.add('hidden');document.querySelectorAll('.editor-day.focused').forEach(node=>node.classList.remove('focused'));});
editElement('day-review').addEventListener('click',()=>{editElement('day-panel').close();editShow('review');});

function editOpenDay(dates){
  if(editState.busy||!dates.length)return;
  editState.focusDates=[...new Set(dates)].sort();editState.dayData=null;
  editElement('day-scope').innerHTML='<option value="">All routes using each service ID</option>'+(editState.catalog?.routes||[]).map(route=>`<option value="${editEscape(route.route_id)}">Only ${editRouteLabel(route)}</option>`).join('');
  editElement('day-scope').value=editElement('calendar-route').value||'';
  editElement('day-service-search').value='';editElement('day-active-search').value='';editElement('day-add-service').value='';editElement('day-panel').classList.remove('hidden');
  if(!editElement('day-panel').open)editElement('day-panel').showModal();editLoadDay();
}
async function editLoadDay(){
  if(editState.busy||!editState.focusDates.length)return;
  const request=++editState.dayRequest;const dates=editState.focusDates;
  editState.dayLoading=true;editState.dayData=null;editFriendlyBusy(editState.busy);
  editElement('day-title').textContent=dates.length===1?editDateLabel(dates[0]):`${dates.length} selected dates`;
  editElement('day-subtitle').textContent=dates.length===1?'Add or remove the schedules running on this day.':dates.map(editDateLabel).join(' · ');
  editElement('day-feedback').textContent='Loading service IDs…';editElement('day-services').replaceChildren();
  try{
    const query=new URLSearchParams();dates.forEach(value=>query.append('date',value));
    if(editElement('day-scope').value)query.set('route_id',editElement('day-scope').value);
    const data=await editFetch(`/${editState.id}/days?${query}`);if(request!==editState.dayRequest)return;
    editState.dayData=data;editRenderDay();editElement('day-feedback').textContent='Changes are staged and previewed automatically. The original ZIP is unchanged.';
  }catch(error){if(request===editState.dayRequest)editElement('day-feedback').textContent=error.message;}
  finally{if(request===editState.dayRequest){editState.dayLoading=false;editFriendlyBusy(editState.busy);}}
}
editElement('day-scope').addEventListener('change',editLoadDay);

function editServiceScope(service){
  const scope=editElement('day-scope').value;
  return scope?(service.routes||[]).filter(route=>route.route_id===scope):(service.routes||[]);
}
function editDaySummary(data){
  const map=new Map();
  for(const day of data.after){
    for(const service of day.services||[]){
      const item=map.get(service.service_id)||{...service,activeDates:[],exceptionDates:[],exceptions:[]};
      item.activeDates.push(day.date);map.set(service.service_id,item);
    }
    for(const exception of day.exceptions||[]){
      const item=map.get(exception.service_id)||{service_id:exception.service_id,routes:[],trip_count:0,activeDates:[],exceptionDates:[],exceptions:[]};
      item.exceptionDates.push(day.date);item.exceptions.push(exception);map.set(exception.service_id,item);
    }
  }
  return [...map.values()].sort((a,b)=>editSort(a.service_id,b.service_id));
}
function editRenderDay(){
  const data=editState.dayData;if(!data)return;
  const original=data.before.reduce((sum,day)=>sum+day.trip_count,0);const current=data.after.reduce((sum,day)=>sum+day.trip_count,0);
  editElement('day-before-after').innerHTML=`<div><small>Original trips${data.after.length>1?' across selected dates':''}</small><strong>${original.toLocaleString()}</strong></div><span aria-hidden="true">→</span><div><small>After your changes</small><strong>${current.toLocaleString()}</strong></div><p>${original===current?'Trip count unchanged':`${editCount(Math.abs(current-original),'trip')} ${current>original?'added':'removed'}`}</p>`;
  const services=new Map((editState.catalog?.services||[]).map(service=>[service.service_id,service]));
  editElement('day-services').innerHTML=editDaySummary(data).map(service=>{
    const available=services.get(service.service_id);const routes=available?editServiceScope(available):service.routes;
    const count=routes.reduce((sum,route)=>sum+route.trip_count,0);const active=service.activeDates.length;
    return `<article class="editor-day-service ${!active?'removed':''}"><div class="editor-service-heading"><strong>${editEscape(service.service_id)}</strong><span class="editor-service-state">${active?(data.after.length===1?'Operating':`${active} of ${data.after.length} dates`):'Removed'}</span></div><p>${editCount(count,'scheduled trip')} · ${editCount(routes.length,'route')}</p><div class="editor-route-badges">${editRouteBadges(routes.slice(0,10))}${routes.length>10?`<small>+${routes.length-10} routes</small>`:''}</div><details><summary>Routes and schedule details</summary>${routes.map(route=>`<p>${editRouteLabel(route)} · ${editCount(route.trip_count,'trip')}</p>`).join('')||'<p>No linked trips in this scope.</p>'}</details><div class="actions"><button type="button" class="button secondary" data-edit-day-action="${active?'remove':'add'}" data-edit-day-service="${editEscape(service.service_id)}">${active?(data.after.length===1?'Remove from this day':'Remove from selected dates'):'Add back'}</button>${service.exceptions.length?`<button type="button" class="text-button" data-edit-day-action="delete_exception" data-edit-day-service="${editEscape(service.service_id)}">Use underlying calendar</button>`:''}</div></article>`;
  }).join('')||'<p class="editor-empty">No service IDs operate on these dates. Choose a schedule from the list to add service.</p>';
  editElement('day-original').innerHTML=data.before.map(day=>`<p><strong>${editDateLabel(day.date)}</strong> · ${editCount(day.trip_count,'trip')} · ${day.active_service_ids.map(editEscape).join(', ')||'No service'}</p>`).join('')+'<h4>Dated exceptions after changes</h4>'+data.after.map(day=>(day.exceptions||[]).map(item=>`<p>${editDateLabel(day.date)} · ${editEscape(item.service_id)} · ${item.exception_type==='1'?'Added':'Removed'} · ${item.origin.startsWith('imported')?'Imported source':item.origin.startsWith('edit:')?'Current edit':'Original export'}</p>`).join('')).join('');
  editFilterDayServices();editRenderAddServices();editFriendlyBusy(editState.busy);
}
function editFilterDayServices(){const needle=editElement('day-active-search').value.toLocaleLowerCase();editElement('day-services').querySelectorAll('.editor-day-service').forEach(node=>node.classList.toggle('hidden',!node.textContent.toLocaleLowerCase().includes(needle)));}
editElement('day-active-search').addEventListener('input',editFilterDayServices);
function editRenderAddServices(){
  const selected=editElement('day-add-service').value;const needle=editElement('day-service-search').value.toLocaleLowerCase();
  const available=(editState.catalog?.services||[]).filter(service=>service.defined!==false&&`${service.service_id} ${(service.routes||[]).map(route=>`${route.route_short_name} ${route.route_long_name}`).join(' ')}`.toLocaleLowerCase().includes(needle));
  editElement('day-add-service').innerHTML='<option value="">Choose a service ID</option>'+available.map(service=>{
    const routes=editServiceScope(service);const disabled=!!editElement('day-scope').value&&!routes.length;
    const count=routes.reduce((sum,route)=>sum+route.trip_count,0);
    return `<option value="${editEscape(service.service_id)}" ${disabled?'disabled':''}>${editEscape(service.service_id)} · ${editCount(count,'trip')}${disabled?' · no trips for selected route':''}</option>`;
  }).join('');
  editElement('day-add-service').value=available.some(service=>service.service_id===selected&&(!editElement('day-scope').value||editServiceScope(service).length))?selected:'';
  editRenderAddInfo();
}
function editRenderAddInfo(){
  const service=(editState.catalog?.services||[]).find(item=>item.service_id===editElement('day-add-service').value);
  const routes=service?editServiceScope(service):[];
  editElement('day-add-info').innerHTML=service?`<p>${editCount(routes.reduce((sum,route)=>sum+route.trip_count,0),'trip')} on ${editCount(routes.length,'route')} for each selected date.</p><div class="editor-route-badges">${editRouteBadges(routes)}</div>${service.first_date?`<p>Existing schedule: ${editEscape(service.first_date)} – ${editEscape(service.last_date)}</p>`:''}`:'Every defined service ID in this export is available here, including schedules not currently running on the selected dates.';
  const already=editDayAlreadyActive(service?.service_id);editElement('day-add-button').textContent=already?'Already operating on these dates':'Add to selected dates';
  editFriendlyBusy(editState.busy);
}
function editDayAlreadyActive(sid){return !!sid&&!!editState.dayData?.after.length&&editState.dayData.after.every(day=>day.active_service_ids.includes(sid));}
editElement('day-service-search').addEventListener('input',editRenderAddServices);
editElement('day-add-service').addEventListener('change',editRenderAddInfo);
function editDayOperation(action,sid){return {id:crypto.randomUUID(),type:'calendar',action,service_ids:[sid],route_ids:editElement('day-scope').value?[editElement('day-scope').value]:[],trip_ids:[],dates:{mode:'dates',dates:[...editState.focusDates]}};}
async function editQuickStage(operation){
  if(editState.busy)return;
  editState.operations.push(operation);editMarkDirty();editRenderOperations();await editPreview({stageOnly:true});
  if(editState.report&&!editState.report.ready&&(!editState.report.staged||editState.report.errors.length))editElement('status').textContent='This change needs attention. Open Review & download for details, or undo it.';
}
editElement('day-add-button').addEventListener('click',async()=>{
  const sid=editElement('day-add-service').value;if(!sid||!editState.focusDates.length)return;
  await editQuickStage(editDayOperation('add',sid));
});
editElement('day-services').addEventListener('click',event=>{
  const button=event.target.closest('[data-edit-day-action]');if(!button||editState.busy)return;
  editQuickStage(editDayOperation(button.dataset.editDayAction,button.dataset.editDayService));
});

function editRemovalImpact(kind,selected,catalog){
  const ids=new Set(selected);const routes=catalog.routes||[];
  if(kind==='routes'){
    const affected=routes.filter(route=>ids.has(route.route_id));
    return {trip_count:affected.reduce((sum,route)=>sum+route.trip_count,0),removed_routes:affected,retained_routes:[]};
  }
  const affected=routes.map(route=>{
    const removed=route.services.filter(service=>ids.has(service.service_id)).reduce((sum,service)=>sum+service.trip_count,0);
    return {...route,removed_trips:removed,remaining_trips:route.trip_count-removed};
  }).filter(route=>route.removed_trips);
  return {trip_count:affected.reduce((sum,route)=>sum+route.removed_trips,0),removed_routes:affected.filter(route=>!route.remaining_trips),retained_routes:affected.filter(route=>route.remaining_trips)};
}
function editRenderManage(){
  if(!editState.catalog)return;
  const serviceMode=editState.manageKind==='services';const needle=editElement('manage-search').value.toLocaleLowerCase();
  for(const kind of ['routes','services']){const button=editElement('manage-'+kind);button.classList.toggle('active',editState.manageKind===kind);button.setAttribute('aria-pressed',String(editState.manageKind===kind));}
  const all=serviceMode?editState.catalog.services:editState.catalog.routes;
  const key=serviceMode?'service_id':'route_id';const existing=new Set(all.map(row=>row[key]));editState.manageSelected=new Set([...editState.manageSelected].filter(id=>existing.has(id)));
  const rows=all.filter(row=>JSON.stringify(row).toLocaleLowerCase().includes(needle)).sort((a,b)=>editSort(serviceMode?a.service_id:a.route_short_name||a.route_id,serviceMode?b.service_id:b.route_short_name||b.route_id));
  editElement('manage-help').textContent=serviceMode?'Deletes the selected service IDs, all their trips and dated exceptions, and any routes left with no trips. Routes that still use another service ID are kept.':'Deletes the selected routes on every date, together with their trips. Shared stops, shapes and schedules are kept when still needed.';
  editElement('manage-list').innerHTML=rows.length?`<table><thead><tr><th>Select</th><th>${serviceMode?'Service ID':'Route'}</th><th>Trips</th><th>${serviceMode?'Routes using this service':'Service IDs'}</th></tr></thead><tbody>${rows.map(row=>`<tr class="${editState.manageSelected.has(row[key])?'selected':''}"><td><input type="checkbox" data-edit-manage-id="${editEscape(row[key])}" aria-label="Select ${editEscape(row[key])}" ${editState.manageSelected.has(row[key])?'checked':''}></td><td><strong>${serviceMode?editEscape(row.service_id):editRouteBadges([row])+' '+editEscape(row.route_long_name||'')}</strong>${serviceMode?'':`<small>${editEscape(row.route_id)}</small>`}</td><td>${row.trip_count.toLocaleString()}</td><td>${serviceMode?editRouteBadges(row.routes||[]):row.services.map(service=>`<span class="editor-inline-service">${editEscape(service.service_id)}</span>`).join('')}</td></tr>`).join('')}</tbody></table>`:'<p class="editor-empty">No matching items.</p>';
  const impact=editRemovalImpact(editState.manageKind,editState.manageSelected,editState.catalog);
  editElement('manage-count').textContent=editState.manageSelected.size?`${editCount(editState.manageSelected.size,serviceMode?'service ID':'route')} selected · ${editCount(impact.trip_count,'trip')}`:'Nothing selected';
  editFriendlyBusy(editState.busy);
}
for(const kind of ['routes','services'])editElement('manage-'+kind).addEventListener('click',()=>{editState.manageKind=kind;editState.manageSelected.clear();editElement('removal-preview').classList.add('hidden');editRenderManage();});
editElement('manage-search').addEventListener('input',editRenderManage);
editElement('manage-list').addEventListener('change',event=>{const id=event.target.dataset.editManageId;if(id===undefined)return;event.target.checked?editState.manageSelected.add(id):editState.manageSelected.delete(id);editElement('removal-preview').classList.add('hidden');editRenderManage();});
editElement('manage-remove').addEventListener('click',()=>{
  if(!editState.manageSelected.size||editState.busy)return;
  const services=editState.manageKind==='services';const ids=[...editState.manageSelected];const impact=editRemovalImpact(editState.manageKind,ids,editState.catalog);
  editElement('removal-preview').classList.remove('hidden');
  editElement('removal-preview').innerHTML=`<h4>Review removal from the whole export</h4><p>${editCount(impact.trip_count,'trip')} and ${editCount(impact.removed_routes.length,'route')} will be removed.</p>${services?'<p>Service IDs: <strong>'+ids.map(editEscape).join(', ')+'</strong></p>':''}<div class="editor-removal-routes">${impact.removed_routes.map(route=>`<p><span class="editor-remove-tag">Remove</span> ${editRouteLabel(route)}</p>`).join('')}${impact.retained_routes.map(route=>`<p><span class="editor-keep-tag">Keep</span> ${editRouteLabel(route)} · ${editCount(route.remaining_trips,'trip')} remaining on other service IDs</p>`).join('')}</div><p class="field-help">You can undo this before downloading. The original archive is unchanged.</p><div class="actions"><button type="button" class="editor-danger" id="editor-confirm-removal">Stage removal</button><button type="button" class="button secondary" id="editor-cancel-removal">Cancel</button></div>`;
  editElement('confirm-removal').addEventListener('click',async()=>{
    const operation={id:crypto.randomUUID(),type:services?'remove_services':'remove_routes',[services?'service_ids':'route_ids']:ids};
    await editQuickStage(operation);editElement('removal-preview').classList.add('hidden');editRenderManage();
  });
  editElement('cancel-removal').addEventListener('click',()=>editElement('removal-preview').classList.add('hidden'));
});
