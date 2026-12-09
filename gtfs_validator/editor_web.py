"""Loopback API for isolated, asynchronous editing workspaces."""
from dataclasses import dataclass,field
from datetime import date,timedelta
import threading
import uuid

from .editor import EditorWorkspace
from .editor_store import EditConflict
from .editor_ops import catalog,services,day
from .input_paths import normalize_path


@dataclass
class EditorTask:
    id:str=field(default_factory=lambda:uuid.uuid4().hex[:12])
    status:str='running'
    progress:str='Opening editing workspace'
    percent:int=0
    error:dict|None=None
    workspace:object=None
    lock:object=field(default_factory=threading.RLock)
    def update(self,message,percent):
        with self.lock:self.progress,self.percent=message,percent
    def public(self):
        with self.lock:
            return {'id':self.id,'status':self.status,'progress':self.progress,'percent':self.percent,'error':self.error,
                    'report':self.workspace.report if self.workspace and self.status!='running' else None,
                    'artifact':self.workspace.artifact if self.workspace and self.status!='running' else None,
                    'destination':self.workspace.destination if self.workspace else None,'source':self.workspace.source if self.workspace else None}

TASKS={};LOCK=threading.RLock()


def worker(task,action):
    try:
        action()
        with task.lock:task.status='ready';task.percent=100;task.error=None
    except Exception as exc:
        with task.lock:task.status='failed';task.error={'message':str(exc),'details':getattr(exc,'details',{})}


def get(handler,path,query):
    if not path.startswith('/api/editors/'):return False
    parts=path.strip('/').split('/');task=TASKS.get(parts[2]) if len(parts)>2 else None
    if not task:handler._json(404,{'error':'Editing workspace not found'});return True
    value=lambda key,default='':query.get(key,[default])[0]
    task.lock.acquire()
    try:
        if len(parts)==3:handler._json(200,task.public());return True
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
            month=value('month') or ((workspace.report or {}).get('calendar',{}).get('first_date') or date.today().isoformat())[:7]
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
            from pathlib import Path
            handler._download_file(Path(workspace.artifact['path']));return True
        else:handler._json(404,{'error':'Unknown editing view'});return True
        handler._json(200,result)
    except (ValueError,KeyError,TypeError,OSError) as exc:handler._json(422,{'error':str(exc),'details':getattr(exc,'details',{})})
    finally:task.lock.release()
    return True


def post(handler,path,payload):
    if path=='/api/editors':
        destination=normalize_path(payload.get('destination_path'))
        if not destination:raise EditConflict('Select a destination ZIP to edit')
        with LOCK:
            if len(TASKS)>=4:raise EditConflict('Close an existing editing workspace before opening another')
            task=EditorTask();TASKS[task.id]=task
        def load():task.workspace=EditorWorkspace(destination,normalize_path(payload.get('source_path')),task.update)
        threading.Thread(target=worker,args=(task,load),daemon=True).start()
        handler._json(202,{'id':task.id});return
    parts=path.strip('/').split('/');task=TASKS.get(parts[2]) if len(parts)>2 else None
    if not task:raise EditConflict('Editing workspace not found')
    with task.lock:
        if task.status=='running':raise EditConflict('Wait for the current preview to finish')
        if len(parts)<4:raise EditConflict('Choose a workspace action')
        if parts[3]=='close':
            with LOCK:TASKS.pop(task.id,None)
            if task.workspace:task.workspace.folder.cleanup()
            handler._json(200,{'closed':True});return
        if not task.workspace:raise EditConflict('Open a valid editing workspace first')
        if parts[3]=='preview':
            task.status='running';task.error=None;task.percent=2
            threading.Thread(target=worker,args=(task,lambda:task.workspace.preview(payload.get('operations',[]))),daemon=True).start()
            handler._json(202,{'id':task.id});return
        if parts[3]=='generate':
            artifact=task.workspace.generate(payload.get('revision'),payload.get('filename',''))
            handler._json(200,artifact);return
    raise EditConflict('Unknown workspace action')
