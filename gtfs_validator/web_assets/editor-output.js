/* ZIP creation has its own visible state beside the output controls. */
Object.assign(editState,{generating:false,outputNameError:'',lastArtifact:null});

function editResetOutput(){editState.lastArtifact=null;editState.outputNameError='';editElement('output-name').value='';editElement('generation-result').classList.add('hidden');editElement('downloads').replaceChildren();if(typeof editInvalidateValidation==='function')editInvalidateValidation();editValidateOutputName();}
function editOutputName(value){
  let name=String(value||'').trim();if(!name)return {name:'',error:''};
  if(!name.toLowerCase().endsWith('.zip'))name+='.zip';
  if([...name].length>185||new TextEncoder().encode(name).length>255)return {name,error:'This ZIP filename is too long. Use a shorter name.'};
  if(!/^[\p{L}\p{N}_][\p{L}\p{N}_ .()-]{0,180}\.zip$/iu.test(name))return {name,error:'Enter a filename without a folder path. Use letters, numbers, spaces, underscores, hyphens, dots or parentheses.'};
  if(/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\s*$/i.test(name.split('.')[0]))return {name,error:'This filename is reserved on Windows. Choose another name.'};
  const inputs=editState.report?.inputs;
  if([inputs?.destination,inputs?.source].some(input=>input?.path?.replaceAll('\\','/').split('/').pop().toLowerCase()===name.toLowerCase()))return {name,error:'Choose a different name from the original export.'};
  return {name,error:''};
}
function editValidateOutputName(){
  const result=editOutputName(editElement('output-name').value);editState.outputNameError=result.error;
  editElement('output-name-error').textContent=result.error;editElement('output-name').setAttribute('aria-invalid',String(!!result.error));
  editElement('output-name-hint').textContent=result.name&&!result.error?`Output filename: ${result.name}`:'Leave blank for an automatic name. The .zip extension is added if needed.';
  editElement('generate').disabled=editState.busy||editState.dirty||!editCanGenerate()||!!result.error;
  return result;
}
editElement('output-name').addEventListener('input',editValidateOutputName);
function editOutputBusy(busy){
  editElement('output-panel').setAttribute('aria-busy',String(!!editState.generating));
  editElement('output-name').disabled=busy;
  editElement('generate').textContent=editState.generating?'Creating verified ZIP…':'Create verified ZIP';
  editElement('generation-progress').classList.toggle('hidden',!editState.generating);
}
function editOutputProgress(data){
  const stage=data.stage||'Creating verified ZIP';editElement('generation-stage').textContent=stage;
  const meter=editElement('generation-meter');const total=data.total_bytes;const completed=data.completed_bytes;
  if(Number.isFinite(total)&&total>0&&Number.isFinite(completed)){
    meter.setAttribute('value',String(Math.min(100,Math.max(0,completed/total*100))));
    const bytes=value=>value<1024?`${value} B`:value<1048576?`${(value/1024).toLocaleString(undefined,{maximumFractionDigits:1})} KB`:`${(value/1048576).toLocaleString(undefined,{maximumFractionDigits:1})} MB`;
    const detail=`${bytes(completed)} of ${bytes(total)}`;editElement('generation-counter').textContent=detail;meter.setAttribute('aria-valuetext',`${stage}: ${detail}`);
  }else{
    meter.removeAttribute('value');meter.setAttribute('aria-valuetext',stage);editElement('generation-counter').textContent='Working…';
  }
}
function editOutputResult(state,title,message){
  const result=editElement('generation-result');result.classList.remove('hidden');
  result.classList.toggle('success',state==='complete');result.classList.toggle('error',state==='failed');result.classList.toggle('warning',state==='review');
  result.setAttribute('data-state',state);result.setAttribute('role',state==='failed'?'alert':'status');
  result.innerHTML=`<strong>${editEscape(title)}</strong><p>${editEscape(message)}</p>`;
  result.scrollIntoView({block:'nearest'});
}
function editOutputArtifact(artifact){
  editState.lastArtifact=artifact;
  editElement('downloads').innerHTML=`<a class="button" href="/api/editors/${editState.id}/output.zip?revision=${encodeURIComponent(artifact.revision)}" download>Download ${editEscape(artifact.filename)}</a><button type="button" class="button secondary" id="editor-validate-output">Open corrected export in validator</button>`;
  if(typeof editRenderOutputValidation==='function')editRenderOutputValidation(artifact);
  document.querySelector('#editor-validate-output').addEventListener('click',()=>{if(artifact.validation?.run_id&&typeof editOpenOutputLog==='function'){editOpenOutputLog(artifact.validation);return;}for(const id of ['clevercad-path','hastus-path','rail-path'])document.getElementById(id).value='';document.querySelector('#final-path').value=artifact.path;document.querySelector('#return-validator').click();document.querySelector('#run-form').requestSubmit();});
}
async function editGenerate(){
  if(editState.busy||editState.generating)return;
  try{
    if(editState.dirty||!editCanGenerate())throw Error('Preview the current operations successfully before creating the ZIP.');
    const revision=editState.report.revision;const name=editValidateOutputName();if(name.error)throw Error(name.error);
    editState.generating=true;editBusy(true);editElement('generation-result').classList.add('hidden');
    editOutputProgress({stage:'Preparing ZIP creation'});
    editElement('generation-progress').scrollIntoView({block:'nearest'});
    editElement('output-status').textContent=name.name?`Creating ${name.name}…`:'Creating a verified ZIP from the reviewed changes…';
    editElement('status').textContent='Creating the corrected export. Progress appears in the output panel.';
    const started=await editFetch('/'+editState.id+'/generate',{revision,filename:name.name,...(typeof editValidationOptions==='function'?{validation_options:editValidationOptions()}:{})});
    // Older local servers return the artifact directly. They still get an
    // immediate indeterminate indicator and an explicit completion message.
    let artifact=started.path?started:null;
    while(!artifact){
      const data=await editFetch('/'+editState.id+'/generation');
      if(data.revision&&data.revision!==revision)throw Error('The generation result belongs to another preview. Review the current changes before creating the ZIP.');
      if(data.report?.revision===revision){editState.report=data.report;editRenderReview();}
      if(data.status==='complete'){artifact=data.artifact;if(!artifact)throw Error('ZIP creation completed without a downloadable result. Try creating it again.');break;}
      if(data.status==='failed')throw Error(data.error?.message||'ZIP creation failed. Your staged changes are intact.');
      if(data.status!=='running')throw Error('ZIP creation did not start. Your staged changes are intact; try creating it again.');
      editOutputProgress(data);await new Promise(resolve=>setTimeout(resolve,400));
    }
    if(artifact.revision!==revision||editState.dirty||editState.report.revision!==revision)throw Error('The ZIP belongs to an earlier preview. Preview the current staged changes before creating another ZIP.');
    editOutputArtifact(artifact);const validation=artifact.validation;
    const state=validation?.status==='incomplete'?'failed':validation?.decision&&!validation.decision.startsWith('ELIGIBLE')?'review':'complete';
    const title=validation?.status==='incomplete'?'ZIP created — validation incomplete':state==='review'?'ZIP created — validation needs review':validation?'ZIP created and validated':'ZIP created and verified';
    editOutputResult(state,title,artifact.filename);
    editElement('output-status').textContent='Ready to download. Save the ZIP and report before closing the application.';
    editElement('status').textContent=validation?.status==='incomplete'?`ZIP ready; validation incomplete: ${artifact.filename}`:`ZIP ready: ${artifact.filename} · ${validation?.decision||'archive verified'}`;
  }catch(error){
    const previous=editState.lastArtifact?` Previous verified ZIP remains available: ${editState.lastArtifact.filename}.`:'';
    editOutputResult('failed','ZIP could not be created',error.message+previous);
    editElement('output-status').textContent='Your staged changes are intact. Correct the issue and try again.';
    editElement('status').textContent=error.message;
  }finally{editState.generating=false;editBusy(false);editValidateOutputName();}
}
editElement('generate').addEventListener('click',editGenerate);
