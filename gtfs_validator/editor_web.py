"""Loopback API for isolated, asynchronous editing workspaces."""
from dataclasses import dataclass,field
from datetime import date,timedelta
import threading
import time
import uuid

from .editor import EditorWorkspace
from .editor_store import EditConflict,sha256
from .editor_ops import catalog,services,day
from .input_paths import normalize_path
from . import editor_validation


@dataclass
class EditorTask:
    id:str=field(default_factory=lambda:uuid.uuid4().hex[:12])
    status:str='running'
    progress:str='Opening editing workspace'
    percent:float|None=None
    request_id:str=field(default_factory=lambda:uuid.uuid4().hex)
    action:str='open'
    started_at:float=field(default_factory=time.monotonic)
    elapsed_seconds:float=0
    error:dict|None=None
    workspace:object=None
    generation:dict=field(default_factory=lambda:{'status':'idle'})
    generation_request:tuple|None=None
    validation_options:dict=field(default_factory=dict)
    original_run_id:str=''
    validation_log:str=''
    lock:object=field(default_factory=threading.RLock)
    def update(self,message,percent):
        with self.lock:self.progress,self.percent=message,percent
    def generation_update(self,stage,completed=None,total=None):
        with self.lock:self.generation.update(stage=stage,completed_bytes=completed,total_bytes=total)
    def public(self,include_report=True):
        with self.lock:
            return {'id':self.id,'status':self.status,'progress':self.progress,'percent':self.percent,'error':self.error,
                    'request_id':self.request_id,'action':self.action,'elapsed_seconds':round(time.monotonic()-self.started_at,1) if self.status=='running' else self.elapsed_seconds,
                    'report':self.workspace.report if include_report and self.workspace and self.status!='running' else None,
                    'artifact':self.workspace.artifact if self.workspace and self.status!='running' else None,
                    'destination':self.workspace.destination if self.workspace else None,'source':self.workspace.source if self.workspace else None,
                    'generation':dict(self.generation),'validation_options':dict(self.validation_options),'original_run_id':self.original_run_id}

TASKS={};LOCK=threading.RLock()


def worker(task,action):
    try:
        action()
        with task.lock:
            task.status='ready';task.progress='Workspace ready' if task.action=='open' else 'Changes staged; verification pending' if task.action=='stage' else 'Preview ready'
            task.percent=100;task.error=None;task.elapsed_seconds=round(time.monotonic()-task.started_at,1)
    except Exception as exc:
        with task.lock:
            task.status='failed';task.error={'message':str(exc),'details':getattr(exc,'details',{})}
            task.elapsed_seconds=round(time.monotonic()-task.started_at,1)


def generate_worker(task,revision,filename):
    previous=task.workspace.artifact
    try:
        if task.workspace.report and task.workspace.report.get('staged'):
            if revision!=task.workspace.revision:raise EditConflict('The staged changes have changed. Review the current edit list.')
            callback=task.workspace.progress_callback
            try:
                task.workspace.progress_callback=lambda message,percent:task.generation_update(message)
                report=task.workspace.preview(task.workspace.operations)
            finally:task.workspace.progress_callback=callback
            if not report['ready']:raise EditConflict('The staged changes need resolution. Open Review & download for the conflicting records.',findings=report['errors'])
        artifact=task.workspace.generate(revision,filename,progress=task.generation_update)
        with task.lock:
            task.workspace.artifact=artifact;task.validation_log=''
            task.generation.update(status='complete',stage='ZIP created; edits and archive preservation verified',artifact=artifact,error=None,report=task.workspace.report)
    except Exception as exc:
        with task.lock:
            task.workspace.artifact=previous
            task.generation.update(status='failed',stage='ZIP creation failed',error={'message':str(exc),'details':getattr(exc,'details',{})},report=task.workspace.report)


def validate_worker(task,artifact):
    """Full validation runs only after an explicit request for this ZIP."""
    try:
        validation,log=editor_validation.validate_output(task.workspace,artifact,task.validation_options,task.original_run_id,task.generation_update)
        result={**artifact,'validation':validation}
        with task.lock:
            task.workspace.artifact=result;task.validation_log=log
            task.generation.update(status='complete',stage='Validation complete' if validation['status']=='complete' else 'Validation incomplete',artifact=result,error=None,report=task.workspace.report)
    except Exception as exc:
        with task.lock:
            task.workspace.artifact=artifact
            task.generation.update(status='failed',stage='Validation failed; the created ZIP is unchanged',artifact=artifact,error={'message':str(exc),'details':getattr(exc,'details',{})})


def get(handler,path,query):
    if not path.startswith('/api/editors/'):return False
    parts=path.strip('/').split('/');task=TASKS.get(parts[2]) if len(parts)>2 else None
    if not task:handler._json(404,{'error':'Editing workspace not found'});return True
    value=lambda key,default='':query.get(key,[default])[0]
    task.lock.acquire()
    try:
        if len(parts)==3:handler._json(200,task.public(include_report=value('summary')!='1'));return True
        if parts[3]=='generation':handler._json(200,dict(task.generation));return True
        if task.status=='running' or not task.workspace:raise EditConflict('Wait for the editing workspace to finish its current operation')
        workspace=task.workspace;command=parts[3]
        if command=='catalog':
            store=workspace.open_store(value('source','destination'))
            try:result=catalog(store)
            finally:store.close()
        elif command=='dates':
            store=workspace.open_store(value('source','destination'))
            try:
                active,known=services(store);selected=query.get('service_id') or (value('service_ids').split(',') if value('service_ids') else sorted(known))
                result={'services':{sid:sorted(active[sid]) for sid in selected if sid in known}}
            finally:store.close()
        elif command=='calendar':
            month=value('month') or ((workspace.report or {}).get('calendar',{}).get('first_date') or workspace.first_date)[:7]
            start=day(month+'-01');end=(start.replace(day=28)+timedelta(days=4)).replace(day=1)
            dates=[(start+timedelta(days=offset)).isoformat() for offset in range((end-start).days)]
            result=workspace.calendar(dates,query.get('route_id'),query.get('service_id'));result['month']=month
        elif command=='days':
            dates=sorted({day(value).isoformat() for value in query.get('date',[])})
            if not dates or len(dates)>3661:raise EditConflict('Select between one and 3661 dates')
            result=workspace.calendar(dates,query.get('route_id'))
        elif command=='exceptions':result=workspace.exceptions(int(value('offset','0')),value('search'))
        elif command=='changes':result=workspace.changes(value('file'),int(value('offset','0')))
        elif command=='report.json':handler._download_file(workspace.report_file());return True
        elif command=='crosswalk.csv':handler._download_file(workspace.crosswalk_file());return True
        elif command=='output.zip':
            if not workspace.artifact or workspace.artifact['revision']!=workspace.revision:raise EditConflict('Generate the current reviewed preview first')
            if value('revision') and value('revision')!=workspace.revision:raise EditConflict('This download belongs to an older preview')
            if sha256(workspace.artifact['path'])!=workspace.artifact['sha256']:raise EditConflict('The generated ZIP changed after verification. Generate a new verified output.')
            from pathlib import Path
            handler._download_file(Path(workspace.artifact['path']));return True
        elif command=='output-validation.json':
            if task.generation['status']=='running':raise EditConflict('Edited export validation is still running. Wait for its current log.')
            artifact=workspace.artifact;validation=(artifact or {}).get('validation',{})
            if not artifact or artifact['revision']!=workspace.revision or not task.validation_log:raise EditConflict('Choose Validate corrected export to create a full validation log for this ZIP')
            for key,expected in [('revision',workspace.revision),('sha256',artifact['sha256']),('profile_id',validation.get('profile_id'))]:
                if value(key) and value(key)!=expected:raise EditConflict('This validation log belongs to a different output or validation profile')
            from pathlib import Path
            handler._download_file(Path(task.validation_log));return True
        else:handler._json(404,{'error':'Unknown editing view'});return True
        handler._json(200,result)
    except (ValueError,KeyError,TypeError,OSError) as exc:handler._json(422,{'error':str(exc),'details':getattr(exc,'details',{})})
    finally:task.lock.release()
    return True


def post(handler,path,payload):
    request_id=payload.get('request_id') or uuid.uuid4().hex
    if not isinstance(request_id,str) or len(request_id)>100:raise EditConflict('Invalid editing request identifier')
    if path=='/api/editors':
        destination=normalize_path(payload.get('destination_path'))
        if not destination:raise EditConflict('Select a destination ZIP to edit')
        from .web import _find_job
        original_id=str(payload.get('original_run_id') or '')
        original=_find_job(original_id) if original_id else None
        if original:
            from pathlib import Path
            if not any(Path(getattr(original,attribute)).resolve()==Path(destination).resolve() for attribute in editor_validation.ROLES.values() if getattr(original,attribute,'')):original=None
        validation_options=editor_validation.options(destination,payload,original)
        with LOCK:
            if len(TASKS)>=4:raise EditConflict('Close an existing editing workspace before opening another')
            task=EditorTask(validation_options=validation_options,original_run_id=original_id if original else '',request_id=request_id);TASKS[task.id]=task
        def load():task.workspace=EditorWorkspace(destination,normalize_path(payload.get('source_path')),task.update)
        threading.Thread(target=worker,args=(task,load),daemon=True).start()
        handler._json(202,{'id':task.id,'request_id':task.request_id});return
    parts=path.strip('/').split('/');task=TASKS.get(parts[2]) if len(parts)>2 else None
    if not task:raise EditConflict('Editing workspace not found')
    with task.lock:
        if task.status=='running':raise EditConflict('Wait for the current preview to finish')
        if len(parts)<4:raise EditConflict('Choose a workspace action')
        requested_options=task.validation_options
        if parts[3] in {'generate','validate'} and not task.workspace:raise EditConflict('Open a valid editing workspace first')
        if parts[3]=='validate' and (not task.workspace.artifact or payload.get('sha256')!=task.workspace.artifact['sha256']):raise EditConflict('This validation request belongs to a different ZIP')
        if parts[3]=='validate' and 'validation_options' in payload:
            if not isinstance(payload['validation_options'],dict):raise EditConflict('Validation options must be an object')
            requested_options=editor_validation.options(task.workspace.destination['path'],{'validation_options':{**task.validation_options,**payload['validation_options']}},role=task.validation_options['role'])
        if task.generation['status']=='running':
            filename=payload.get('filename','')
            if isinstance(filename,str):
                filename=filename.strip()
                if filename and not filename.lower().endswith('.zip'):filename+='.zip'
            if parts[3]=='validate' and task.workspace.artifact:filename=task.workspace.artifact['filename']
            if parts[3] in {'generate','validate'} and task.generation_request==(parts[3],payload.get('revision'),filename,requested_options):
                handler._json(202,{'id':task.id,'generation':dict(task.generation)});return
            handler._json(409,{'error':'An output operation is in progress. Wait for it to finish before changing the workspace.'});return
        if parts[3]=='close':
            with LOCK:TASKS.pop(task.id,None)
            if task.workspace:task.workspace.folder.cleanup()
            handler._json(200,{'closed':True});return
        if not task.workspace:raise EditConflict('Open a valid editing workspace first')
        if parts[3] in {'preview','stage'}:
            task.generation={'status':'idle'};task.generation_request=None
            task.validation_log=''
            operations=payload.get('operations',[])
            task.status='running';task.error=None;task.percent=None;task.progress='Preparing the current staged changes'
            task.request_id=request_id;task.action=parts[3];task.started_at=time.monotonic();task.elapsed_seconds=0
            verify=parts[3]=='preview'
            threading.Thread(target=worker,args=(task,lambda:task.workspace.preview(operations,**({} if verify else {'verify':False}))),daemon=True).start()
            handler._json(202,{'id':task.id,'request_id':task.request_id});return
        if parts[3]=='generate':
            revision,filename=payload.get('revision'),payload.get('filename','')
            if not isinstance(revision,str) or not isinstance(filename,str):raise EditConflict('Choose a reviewed revision and a text ZIP filename')
            task.workspace.output_filename(revision,filename)
            filename=filename.strip()
            if filename and not filename.lower().endswith('.zip'):filename+='.zip'
            task.generation_request=('generate',revision,filename,dict(requested_options))
            task.generation={'status':'running','action':'generate','stage':'Preparing ZIP creation','completed_bytes':None,'total_bytes':None,'error':None,'revision':revision,'filename':filename}
            threading.Thread(target=generate_worker,args=(task,revision,filename),daemon=True).start()
            handler._json(202,{'id':task.id,'generation':dict(task.generation)});return
        if parts[3]=='validate':
            artifact=task.workspace.artifact;revision=payload.get('revision')
            if not artifact or revision!=task.workspace.revision or artifact['revision']!=revision:raise EditConflict('Create the current edited ZIP before running validation')
            if payload.get('sha256')!=artifact['sha256']:raise EditConflict('This validation request belongs to a different ZIP')
            task.validation_options=requested_options;task.validation_log=''
            artifact={key:value for key,value in artifact.items() if key!='validation'};task.workspace.artifact=artifact
            task.generation_request=('validate',revision,artifact['filename'],dict(requested_options))
            task.generation={'status':'running','action':'validate','stage':'Starting optional export validation','completed_bytes':None,'total_bytes':None,'error':None,'revision':revision,'filename':artifact['filename']}
            threading.Thread(target=validate_worker,args=(task,artifact),daemon=True).start()
            handler._json(202,{'id':task.id,'generation':dict(task.generation)});return
    raise EditConflict('Unknown workspace action')
