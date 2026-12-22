/* Edited-export logs belong to a ZIP SHA, revision and complete profile. */
function editValidationOptions(){
  const value=id=>document.getElementById(id)?.value||'';
  const checked=id=>typeof document.getElementById(id)?.checked==='boolean'?document.getElementById(id).checked:true;
  return {run_agency:checked('run-agency'),run_mobility:checked('run-mobility'),validation_date:value('validation-date')||new Date().toISOString().slice(0,10),mobility_jar:value('mobility-jar'),sort_reference:value('sort-reference'),release_policy:true};
}
function editInvalidateValidation(){
  const panel=editElement('output-validation');panel.classList.add('hidden');panel.replaceChildren();
}
function editRenderOutputValidation(artifact){
  const panel=editElement('output-validation');panel.classList.remove('hidden');
  const validation=artifact.validation;
  if(!validation){editInvalidateValidation();return;}
  const query=new URLSearchParams({revision:artifact.revision,sha256:artifact.sha256,profile_id:validation.profile_id});
  const requested={technical:true,agency:validation.settings?.run_agency,mobility:validation.settings?.run_mobility};
  const labels={technical:'GTFS checks',agency:'OC Transpo',mobility:'MobilityData'};
  panel.innerHTML=`<h4>${validation.status==='complete'?'Edited export validation':'Edited export validation incomplete'}</h4><p><strong>${editEscape(validation.decision)}</strong> · ${editEscape(validation.settings?.validation_date||'')}</p><table><thead><tr><th>Engine</th><th>Status</th><th>Errors</th><th>Warnings</th></tr></thead><tbody>${['technical','agency','mobility'].map(engine=>{
    const counts=validation.engine_counts?.[engine];const status=validation.engine_statuses?.[engine]||(requested[engine]?'unavailable':'not_requested');
    const errors=counts?Number(counts.blocker||0)+Number(counts.error||counts.errors||counts.ERROR||0):'—';
    const warnings=counts?Number(counts.warning||counts.warnings||counts.WARNING||0):'—';
    return `<tr><td>${labels[engine]}</td><td>${editEscape(status.replaceAll('_',' '))}</td><td>${errors}</td><td>${warnings}</td></tr>`;
  }).join('')}</tbody></table>${(validation.issues||[]).map(issue=>`<p class="editor-validation-issue">${editEscape(issue)}</p>`).join('')}${validation.evidence_limits?.length?'<p>MobilityData includes complete occurrence counts with sampled record evidence. Sampling details are included in the log.</p>':''}<details><summary>Output and validation identity</summary><p>ZIP SHA-256: ${editEscape(artifact.sha256)}</p><p>Edit revision: ${editEscape(artifact.revision)}</p><p>Profile: ${editEscape(validation.profile_id)}</p><p>Fresh validation; no previous audit results were reused.</p></details><div class="actions"><button type="button" class="button secondary" id="editor-view-output-log">View full edited export log</button><a class="button secondary" href="/api/editors/${editState.id}/output-validation.json?${query}" download>Download full validation log</a></div>`;
  editElement('view-output-log').addEventListener('click',()=>editOpenOutputLog(validation));
  if(validation.original_run_id){
    const button=document.createElement('button');button.type='button';button.className='button secondary';button.textContent='View original audit';
    button.addEventListener('click',()=>editOpenOutputLog({...validation,run_id:validation.original_run_id}));panel.querySelector('.actions').append(button);
  }
}
async function editOpenOutputLog(validation){
  try{
    document.querySelector('#return-validator').click();
    await poll(validation.run_id);
    selectValidation(validation.role,typeof finalEngine==='string'?finalEngine:'technical');
    document.querySelector('.workspace-tab[data-view="final"]').click();
  }catch(error){editElement('status').textContent='Could not open the edited validation log: '+error.message;}
}

async function editValidateOutput(artifact){
  if(editState.busy||editState.generating)return;
  try{
    if(editState.dirty||!editState.report?.ready||artifact.revision!==editState.report.revision)throw Error('Create the current edited ZIP before running validation.');
    editState.generating=true;editState.outputAction='validate';editBusy(true);editInvalidateValidation();
    editOutputProgress({stage:'Starting optional export validation'});
    editElement('status').textContent='Running validation for the created ZIP…';
    editElement('output-status').textContent='The ZIP is already created. Optional validation is running.';
    await editFetch('/'+editState.id+'/validate',{revision:artifact.revision,sha256:artifact.sha256,validation_options:editValidationOptions()});
    let result;
    for(;;){
      const data=await editFetch('/'+editState.id+'/generation');
      if(data.revision&&data.revision!==artifact.revision)throw Error('The validation result belongs to a different edit revision.');
      if(data.action&&data.action!=='validate')throw Error('The validation request was replaced by another output operation.');
      if(data.status==='failed')throw Error(data.error?.message||'Validation could not complete.');
      if(data.status==='complete'){result=data.artifact;break;}
      if(data.status!=='running')throw Error('Validation did not start.');
      editOutputProgress(data);await new Promise(resolve=>setTimeout(resolve,400));
    }
    if(!result?.validation||result.sha256!==artifact.sha256||result.revision!==artifact.revision)throw Error('Validation completed without a matching output log.');
    editOutputArtifact(result);const validation=result.validation;
    const state=validation.status==='incomplete'?'failed':validation.decision?.startsWith('ELIGIBLE')?'complete':'review';
    editOutputResult(state,validation.status==='incomplete'?'Validation incomplete':state==='review'?'Validation needs review':'Validation complete',result.filename);
    editElement('status').textContent=`Validation: ${validation.decision}`;
    editElement('output-status').textContent='The created ZIP remains ready to download.';
  }catch(error){
    editOutputResult('failed','Validation could not complete',error.message+' The created ZIP remains available.');
    editElement('status').textContent=error.message;
    editElement('output-status').textContent='The created ZIP remains ready to download.';
  }finally{editState.generating=false;editState.outputAction='';editBusy(false);editValidateOutputName();}
}
