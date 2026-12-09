"""Fresh, complete main-validator audits of immutable edited artifacts."""
from datetime import date
import hashlib
import importlib.metadata
import json
from pathlib import Path
import threading
import uuid

from .editor_store import EditConflict,sha256,fields
from .editor import output_directory
from .final_checks import PACKAGE,DEFAULT_JAR
from .input_paths import normalize_path
from .java_runtime import find_java
from .version import __version__

ROLES={'cad':'clevercad_path','hastus':'hastus_path','rail':'rail_path','final':'final_path'}


def options(destination,payload,original=None,role='final'):
    inherited={}
    if original:
        for key,attribute in ROLES.items():
            path=getattr(original,attribute,'')
            if path and Path(path).resolve()==Path(destination).resolve():
                role=key
                inherited={name:getattr(original,name) for name in ('run_agency','run_mobility','validation_date','release_policy','mobility_jar','sort_reference')}
                break
    supplied=payload.get('validation_options',{})
    if not isinstance(supplied,dict):raise EditConflict('Validation options must be an object')
    result={'run_agency':True,'run_mobility':True,'validation_date':date.today().isoformat(),'release_policy':True,'mobility_jar':'','sort_reference':'',**inherited,**supplied}
    result={key:result[key] for key in ('run_agency','run_mobility','validation_date','release_policy','mobility_jar','sort_reference')}
    for key in ('run_agency','run_mobility','release_policy'):
        if not isinstance(result[key],bool):raise EditConflict('Validation switches must be true or false',field=key)
    try:result['validation_date']=date.fromisoformat(result['validation_date']).isoformat()
    except (TypeError,ValueError):raise EditConflict('Choose a valid validation date')
    for key in ('mobility_jar','sort_reference'):result[key]=normalize_path(result[key])
    result.update(role=role,full_validation=True)
    if role!='final':result['run_agency']=False
    return result


def profile_identity(settings):
    issues=[]
    def fingerprint(path):
        path=Path(path).expanduser().resolve()
        try:return {'path':str(path),'sha256':sha256(path)} if path.is_file() else {'path':str(path),'missing':True}
        except OSError as exc:
            issues.append(str(exc));return {'path':str(path),'unavailable':str(exc)}
    value={'settings':dict(settings),'tool_version':__version__,
           'code':[fingerprint(path) for path in sorted(PACKAGE.glob('*.py'))]}
    if settings['run_agency']:
        value['reference']=fingerprint(settings['sort_reference'] or PACKAGE/'routes_sort_order_list.csv')
        value['dependencies']={}
        for name in ('pandas','tzdata'):
            try:value['dependencies'][name]=importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:value['dependencies'][name]='missing'
    if settings['run_mobility']:
        value['jar']=fingerprint(settings['mobility_jar'] or DEFAULT_JAR)
        try:
            java=find_java();value['java']=fingerprint(java) if java else {'missing':True}
        except ValueError as exc:value['java']={'unavailable':str(exc)}
    value['issues']=issues
    digest=hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
    return {'id':digest,**value}


def validate_output(workspace,artifact,settings,original_run_id='',progress=None):
    # Import lazily: web owns the ordinary validation entry point and imports
    # the editor's HTTP routes during startup.
    from .web import Job,JOBS,JOBS_LOCK,_run_job
    role=settings['role'];profile=profile_identity(settings);expected=artifact['sha256']
    if sha256(artifact['path'])!=expected:raise EditConflict('Edited ZIP changed before its validation log could be created')
    arguments={'clevercad_path':'','hastus_path':'','rail_path':'','final_path':''};arguments[ROLES[role]]=artifact['path']
    original=workspace.open_store('before')
    try:context={'original_routes':[fields(row) for row in original.rows('routes.txt')],'original_stops':[row['stop_id'] for row in original.rows('stops.txt')]}
    finally:original.close()
    job=Job(id=uuid.uuid4().hex[:12],**arguments,edited_context=context,**{key:settings[key] for key in ('run_agency','run_mobility','validation_date','release_policy','mobility_jar','sort_reference','full_validation')})
    with JOBS_LOCK:JOBS[job.id]=job
    thread=threading.Thread(target=_run_job,args=(job,),daemon=True);thread.start()
    while thread.is_alive():
        snapshot=job.public(include_report=False)
        if progress:progress('Validating edited export: '+snapshot['progress'])
        thread.join(.15)
    issues=list(profile['issues']);limits=[];validation=job.validations.get(role,{})
    if job.status!='complete' or not job.report:issues.append(job.error or 'The edited-export audit did not complete')
    else:
        if job.report.get('suppressed_findings'):issues.append('The audit suppressed findings; its log is incomplete')
        for name,engine in validation.items():
            requested=name=='technical' or settings.get('run_'+{'agency':'agency','mobility':'mobility'}.get(name,name),False)
            if requested and engine.get('status')!='complete':issues.append(f'{name}: '+str(engine.get('message') or engine.get('status') or 'did not complete'))
            if engine.get('suppressed_findings'):issues.append(name+': findings were suppressed')
            if name=='agency':
                for table in engine.get('files',[]):
                    for level in ('errors','warnings','info'):
                        if table.get('counts',{}).get(level,0)>len(table.get(level,[])):issues.append('OC Transpo evidence was truncated for '+table['file'])
            if name=='mobility':
                for notice in engine.get('notices',[]):
                    total=notice.get('totalNotices',0);shown=len(notice.get('sampleNotices',[]))
                    if total>shown:limits.append({'engine':'mobility','code':notice.get('code'),'total_occurrences':total,'sample_records':shown,'message':'The canonical validator reports complete occurrence counts with sampled record evidence.'})
        for inspection in job.report.get('stats',{}).get('individual_feeds',{}).values():
            if inspection.get('status')!='complete' or inspection.get('validation',{}).get('suppressed_findings'):issues.append('An individual feed inspection is incomplete')
    if sha256(artifact['path'])!=expected:issues.append('The edited ZIP changed during validation')
    if profile_identity(settings)['id']!=profile['id']:issues.append('Validation settings or engine resources changed during the audit')
    context={'output_sha256':expected,'revision':artifact['revision'],'profile_id':profile['id'],'original_run_id':original_run_id,'filename':artifact['filename']}
    if job.report:job.report.setdefault('stats',{})['edited_export']=context
    status='incomplete' if issues else 'complete'
    summary={'status':status,'run_id':job.id,'role':role,'revision':artifact['revision'],'sha256':expected,'profile_id':profile['id'],
             'settings':dict(settings),'decision':job.report.get('decision') if not issues and job.report else 'VALIDATION INCOMPLETE',
             'engine_counts':{name:engine.get('counts') if engine.get('status')=='complete' else None for name,engine in validation.items()},'issues':issues,'evidence_limits':limits,'cache':'fresh audit; no prior validation results reused'}
    summary['engine_statuses']={name:engine.get('status') for name,engine in validation.items()}
    summary['original_run_id']=original_run_id
    log={'edited_export':context,'status':status,'profile':profile,'summary':summary,'audit':job.public()}
    path=output_directory(workspace.id)/('validation-'+job.id+'.json')
    with path.open('x',encoding='utf-8') as stream:json.dump(log,stream,ensure_ascii=False)
    return summary,str(path)
