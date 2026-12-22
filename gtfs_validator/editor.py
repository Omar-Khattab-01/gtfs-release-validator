"""Local editing workspace, immutable previews and verified output artifacts."""
from collections import Counter,defaultdict
import copy
from datetime import date,timedelta
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import uuid
import zipfile

from .editor_schema import ENTITIES,KEYS,KNOWN,REFS,references
from .editor_store import Store,EditConflict,fields,quote,encode,sha256,load_archive,write_archive
from .editor_ops import day,date_selection,services,catalog,effective,calendar_edit,consolidate,remove_routes,remove_services,feed_dates
from .editor_import import Importer
from .engine import validate_feed

_PUBLISHED=None
_PUBLISH_LOCK=threading.Lock()


def output_directory(workspace_id):
    global _PUBLISHED
    with _PUBLISH_LOCK:
        if _PUBLISHED is None:_PUBLISHED=tempfile.TemporaryDirectory(prefix='gtfs-edited-exports-')
        path=Path(_PUBLISHED.name)/workspace_id;path.mkdir(exist_ok=True)
        return path

def dependency_findings(store):
    ids={ns:store.ids(ns) for ns in ENTITIES};issues=[]
    store.db.execute('CREATE TEMP TABLE IF NOT EXISTS _reference_ids (namespace TEXT,value TEXT,PRIMARY KEY(namespace,value)) WITHOUT ROWID')
    store.db.execute('DELETE FROM _reference_ids')
    store.db.executemany('INSERT INTO _reference_ids VALUES (?,?)',((ns,value) for ns,values in ids.items() for value in values))
    for name in store.meta:
        if name=='translations.txt':
            for row in store.rows(name):
                for col,ns,value in references(name,fields(row)):
                    if value not in ids[ns]:issues.append({'kind':'missing_reference','file':name,'row_id':row['_editor_n'],'field':col,'namespace':ns,'value':value})
        else:
            for col,ns in REFS.get(name,{}).items():
                if col not in store.columns(name):continue
                for row in store.db.execute(f'SELECT _editor_n,{quote(col)} AS value FROM {store.table(name)} AS data WHERE {quote(col)}<>\'\' AND NOT EXISTS (SELECT 1 FROM _reference_ids AS ids WHERE ids.namespace=? AND ids.value=data.{quote(col)}) ORDER BY _editor_n',(ns,)):
                    issues.append({'kind':'missing_reference','file':name,'row_id':row['_editor_n'],'field':col,'namespace':ns,'value':row['value']})
        keys=[key for key in KEYS.get(name,()) if key in store.columns(name)]
        if keys:
            columns=','.join(map(quote,keys))
            for row in store.db.execute(f'SELECT {columns},COUNT(*) AS total FROM {store.table(name)} GROUP BY {columns} HAVING COUNT(*)>1'):
                if len(keys)==1 and not row[keys[0]]:continue
                records=list(store.rows(name,' AND '.join(quote(key)+'=?' for key in keys),[row[key] for key in keys]))
                issues.append({'kind':'duplicate_key','file':name,'key':{key:row[key] for key in keys},'count':row['total'],
                               'records':[{'row_id':entry['_editor_n'],'record':fields(entry)} for entry in records[:10]]})
    if store.count('translations.txt') and not store.count('feed_info.txt'):
        issues.append({'kind':'conditional_file','file':'feed_info.txt','required_by':'translations.txt'})
    if store.exists('networks.txt') or store.exists('route_networks.txt'):
        inline=store.distinct('routes.txt','network_id')
        if inline:issues.append({'kind':'mixed_network_formats','file':'routes.txt','field':'network_id','count':len(inline),
                                 'message':'Inline route network IDs and networks.txt/route_networks.txt must not be combined. Choose one representation explicitly.'})
    return issues


def issue_key(item):
    return json.dumps({key:value for key,value in item.items() if key not in {'records','count'}},sort_keys=True)


def validation_signatures(report,store):
    # CSV line numbers move after deletions. Stable staging row IDs distinguish
    # surviving pre-existing defects from defects in added/modified records.
    positions=defaultdict(set)
    for item in report['findings']:
        if item.get('file') in store.meta and isinstance(item.get('row'),int):positions[item['file']].add(item['row'])
    stable={}
    for name,needed in positions.items():
        last=max(needed)
        for number,row in enumerate(store.db.execute(f'SELECT _editor_n FROM {store.table(name)} ORDER BY _editor_n'),2):
            if number in needed:stable[(name,number)]=row['_editor_n']
            if number>=last:break
    return Counter((item['rule_id'],item['severity'],item.get('file'),stable.get((item.get('file'),item.get('row')),item.get('key')),
                    item.get('observed'),item.get('expected')) for item in report['findings'])


def verify_rows(base,work):
    work.db.execute('CREATE INDEX IF NOT EXISTS changes_records ON _changes(file,row_id,seq)')
    verified=0
    for name in set(base.meta)|set(work.meta):
        changes=work.db.execute('SELECT * FROM _changes WHERE file=? ORDER BY row_id,seq',(name,))
        current=None;first=None;last=None
        def check(number,before,after):
            nonlocal verified
            before_row=next(base.rows(name,'_editor_n=?',(number,)),None)
            after_row=next(work.rows(name,'_editor_n=?',(number,)),None)
            clean=lambda record:{key:value for key,value in (record or {}).items() if value!=''} if record is not None else None
            if clean(before)!=clean(fields(before_row) if before_row is not None else None) or clean(after)!=clean(fields(after_row) if after_row is not None else None):
                raise EditConflict('Staged row ledger does not match the resulting data',file=name,row_id=number)
            verified+=1
        for change in changes:
            before=json.loads(change['before']) if change['before'] else None;after=json.loads(change['after']) if change['after'] else None
            if current!=change['row_id']:
                if current is not None:check(current,first,last)
                current=change['row_id'];first=before
            else:
                normalize=lambda item:{key:value for key,value in (item or {}).items() if value!=''} if item is not None else None
                if normalize(last)!=normalize(before):raise EditConflict('Operation change ledger is discontinuous',file=name,row_id=current)
            last=after
        if current is not None:check(current,first,last)
    # SQLite compares every unlogged row and field without allocating Python
    # dictionaries for millions of unchanged stop-time and shape records.
    work.db.commit()
    work.db.execute('ATTACH DATABASE ? AS _editor_original',(str(base.path),))
    try:
        for name in set(base.meta)|set(work.meta):
            columns=set(base.columns(name))|set(work.columns(name))
            for left,right,left_alias,right_alias in ((base,work,'_editor_original','main'),(work,base,'main','_editor_original')):
                if not left.exists(name):continue
                unlogged='NOT EXISTS (SELECT 1 FROM main._changes AS changes WHERE changes.file=? AND changes.row_id=a._editor_n)'
                if right.exists(name):
                    differences=['b._editor_n IS NULL']
                    for col in columns:
                        a='a.'+quote(col) if col in left.columns(name) else "''"
                        b='b.'+quote(col) if col in right.columns(name) else "''"
                        differences.append(f'{a} IS NOT {b}')
                    query=f'SELECT a._editor_n FROM {left_alias}.{left.table(name)} AS a LEFT JOIN {right_alias}.{right.table(name)} AS b ON a._editor_n=b._editor_n WHERE {unlogged} AND ('+' OR '.join(differences)+') LIMIT 1'
                else:query=f'SELECT a._editor_n FROM {left_alias}.{left.table(name)} AS a WHERE {unlogged} LIMIT 1'
                cursor=work.db.execute(query,(name,));bad=cursor.fetchone();cursor.close()
                if bad:raise EditConflict('Unrelated row changed outside the operation ledger',file=name,row_id=bad[0])
    finally:work.db.execute('DETACH DATABASE _editor_original')
    return {'changed_rows_verified':verified,'unlogged_rows':'unchanged','method':'all original rows and fields compared with SQLite; complete per-field operation ledger'}


def verify_archive(path,original,store):
    from .editor_packaging import verify_packaging
    from .editor_text import serialization_plan,verify_csv
    comparisons=[]
    with zipfile.ZipFile(original) as source,zipfile.ZipFile(path) as output:
        if output.testzip():raise EditConflict('Output ZIP integrity check failed')
        omitted={name for name,item in store.meta.items() if item.get('omit')}
        modified=serialization_plan(store,source)
        packaging=verify_packaging(original,path,modified,omitted)
        for info in output.infolist():
            name=info.filename
            if name not in modified and name in source.namelist():
                with source.open(name) as a,output.open(name) as b:
                    while True:
                        left,right=a.read(1024*1024),b.read(1024*1024)
                        if left!=right:raise EditConflict('Unrelated member content changed',file=name)
                        if not left:break
                comparisons.append({'file':name,'content':'byte-identical; original compressed entry preserved'})
            elif name=='locations.geojson':
                actual=json.loads(output.read(name).decode('utf-8-sig'))['features']
                expected_rows=[json.loads(row['feature']) for row in store.rows(name)]
                if actual!=expected_rows:raise EditConflict('GeoJSON output differs from staged records')
                comparisons.append({'file':name,'content':'all features verified'})
            else:comparisons.append(verify_csv(store,source,output,name))
        with tempfile.TemporaryDirectory(prefix='gtfs-editor-extract-') as folder:
            extracted=[]
            for info in output.infolist():
                target=Path(folder)/info.filename
                with output.open(info) as incoming,target.open('xb') as outgoing:shutil.copyfileobj(incoming,outgoing)
                # DOS attributes contain no Unix mode. Never turn those into
                # invented stored permissions; report the host extraction mode.
                stored_mode=stat.S_IMODE(info.external_attr>>16) if info.create_system==3 and info.external_attr>>16 else None
                if os.name!='nt' and stored_mode is not None:target.chmod(stored_mode)
                mode=stat.S_IMODE(target.stat().st_mode)
                if os.name!='nt' and stored_mode is not None and mode!=stored_mode:raise EditConflict('Extracted file mode differs from its stored original mode',file=info.filename)
                extracted.append({'file':info.filename,'mode':format(mode,'04o') if os.name!='nt' else None,'expected_stored_mode':format(stored_mode,'04o') if stored_mode is not None else None})
        additions=sorted(set(output.namelist())-set(source.namelist()))
    zipinfo=shutil.which('zipinfo');tool={'status':'not_available'}
    if zipinfo:
        result=subprocess.run([zipinfo,'-l',str(path)],capture_output=True,text=True,timeout=60)
        tool={'status':'passed','output':result.stdout}
        if result.returncode:
            before=subprocess.run([zipinfo,'-l',str(original)],capture_output=True,text=True,timeout=60)
            normalize=lambda text,filename:text.replace(str(filename),'<archive>')
            if result.returncode!=1 or before.returncode!=1 or normalize(result.stderr,path)!=normalize(before.stderr,original):raise EditConflict('zipinfo archive verification failed')
            tool.update(status='passed_with_original_warning',warning=result.stderr)
    return {'integrity':'passed','member_additions':additions,'member_removals':sorted(omitted),
            'content_comparisons':comparisons,'stored_permissions':'original ZIP platform and permission attributes preserved','packaging':packaging,'zipinfo':tool,
            'extraction':{'status':'passed' if os.name!='nt' else 'POSIX permissions cannot be verified on Windows','files':extracted}}


class EditorWorkspace:
    def __init__(self,destination,source='',progress=None):
        self.id=uuid.uuid4().hex[:12];self.folder=tempfile.TemporaryDirectory(prefix='gtfs-editor-')
        self.root=Path(self.folder.name);self.lock=threading.RLock();self.progress_callback=progress
        self.operations=[];self.revision='';self.report=None;self.artifact=None
        self._preview_state=None
        self.destination=load_archive(destination,self.root/'base.sqlite',progress=progress)
        self.source=load_archive(source,self.root/'source.sqlite',origin='imported',progress=progress) if source else None
        self.progress('Checking the original GTFS',None)
        self.baseline_validation=validate_feed(destination,profile='source-inspection',max_findings=None,progress=self.progress).to_dict()
        base=Store(self.root/'base.sqlite')
        try:
            self.progress('Checking original references and duplicate records',None)
            self.baseline_dependencies=dependency_findings(base)
            self.baseline_signatures=validation_signatures(self.baseline_validation,base)
            active,_=services(base);days=set().union(*active.values())
            self.first_date=min(days) if days else date.today().isoformat()
        finally:base.close()
        self.progress('Preparing the editing workspace',None)
        shutil.copy2(self.root/'base.sqlite',self.root/'work.sqlite')

    def progress(self,message,percent):
        if self.progress_callback:self.progress_callback(message,percent)

    def paths_unchanged(self):
        for item in (self.destination,self.source):
            if item and sha256(item['path'])!=item['sha256']:raise EditConflict('An input archive changed; open a new editing workspace',path=item['path'])

    def preview(self,operations,*,verify=True):
        with self.lock:
            self.progress('Checking unchanged input archives',None)
            self.paths_unchanged()
            if not isinstance(operations,list) or len(operations)>100:raise EditConflict('Stage up to 100 operations')
            ids=[item.get('id') for item in operations if isinstance(item,dict)]
            if len(ids)!=len(operations) or not all(isinstance(value,str) and value for value in ids) or len(set(ids))!=len(ids):raise EditConflict('Each staged operation needs a unique ID')
            reuse=(self.report is not None and (self.report['ready'] or self.report.get('staged') and not self.report['errors']) and self._preview_state is not None
                   and operations[:len(self.operations)]==self.operations
                   and (len(operations)>len(self.operations) or verify and self.report.get('staged') and operations==self.operations))
            retained=len(self.operations) if reuse else 0
            self.artifact=None
            if retained:self.progress(f'Keeping {retained} staged '+('change' if retained==1 else 'changes')+'; preparing the current result',None)
            temporary=self.root/'next.sqlite';temporary.unlink(missing_ok=True);shutil.copy2(self.root/('work.sqlite' if reuse else 'base.sqlite'),temporary)
            work=Store(temporary);base=Store(self.root/'base.sqlite');source=Store(self.root/'source.sqlite') if self.source else None
            notices=copy.deepcopy(self.report['notices']) if reuse else []
            errors=[];selected_dates=set(self._preview_state['selected_dates']) if reuse else set()
            calendar_plans=copy.deepcopy(self._preview_state['calendar_plans']) if reuse else []
            try:
                for name,item in list(work.meta.items()):
                    if item.get('omit'):work.save_meta(name,{key:value for key,value in item.items() if key!='omit'})
                for position,operation in enumerate(operations[retained:],retained):
                    label={'calendar':'Change service dates','remove_routes':'Remove routes','remove_services':'Remove service IDs','consolidate_routes':'Consolidate routes','import':'Import service','feed_dates':'Adjust feed dates','resolve_record':'Resolve a record'}.get(operation.get('type'),'Edit export')
                    self.progress(f'Applying change {position+1} of {len(operations)}: {label}',None)
                    work.operation=operation['id'];work.db.execute('SAVEPOINT staged_operation')
                    snapshot=len(notices)
                    try:
                        kind=operation.get('type')
                        if kind=='remove_routes':remove_routes(work,operation,notices,progress=lambda message:self.progress(message,None))
                        elif kind=='remove_services':remove_services(work,operation,notices,progress=lambda message:self.progress(message,None))
                        elif kind=='consolidate_routes':consolidate(work,operation,notices)
                        elif kind=='calendar':
                            aliases={row['destination_id']:row['source_id'] for row in work.db.execute("SELECT * FROM _crosswalk WHERE namespace='service' AND action='isolated'")}
                            def logical(sid):
                                seen=set()
                                while sid in aliases and sid not in seen:seen.add(sid);sid=aliases[sid]
                                return sid
                            active_before,_=services(work)
                            chosen_sids=set(operation.get('service_ids',[]))
                            dates=date_selection(operation.get('dates',{}),set().union(*(active_before[sid] for sid in chosen_sids)))
                            plan={'operation':operation['id'],'service_ids':{logical(sid) for sid in chosen_sids},'route_ids':set(operation.get('route_ids',[])),
                                  'trip_ids':set(operation.get('trip_ids',[])),'dates':dates,'action':operation.get('action')}
                            selected_dates.update(calendar_edit(work,operation,notices))
                            for previous_plan in calendar_plans:
                                overlap=dates&previous_plan['dates']
                                shares_scope=not (plan['route_ids'] and previous_plan['route_ids'] and not plan['route_ids']&previous_plan['route_ids'])
                                shares_trips=not (plan['trip_ids'] and previous_plan['trip_ids'] and not plan['trip_ids']&previous_plan['trip_ids'])
                                if overlap and shares_scope and shares_trips and plan['service_ids']&previous_plan['service_ids'] and plan['action']!=previous_plan['action']:
                                    notices.append({'kind':'overlapping_calendar_edits','earlier_operation':previous_plan['operation'],'later_operation':plan['operation'],
                                                    'dates':sorted(overlap),'resolution':'Operations apply in their displayed order; the later edit determines the resulting exception.'})
                            calendar_plans.append(plan)
                        elif kind=='feed_dates':feed_dates(work,operation)
                        elif kind=='import':
                            if not source:raise EditConflict('Load a read-only source export before importing')
                            selected_dates.update(Importer(work,source,{**operation,'source_sha256':self.source['sha256']},notices).run())
                        elif kind=='resolve_record':
                            name=operation.get('file');number=operation.get('row_id')
                            if name not in work.meta:raise EditConflict('Select an existing file for record resolution')
                            record=next(work.rows(name,'_editor_n=?',(number,)),None)
                            if not record:raise EditConflict('The selected record no longer exists; refresh the preview')
                            if operation.get('action')=='delete':work.delete(name,record)
                            elif operation.get('action')=='update':
                                updates=operation.get('fields',{})
                                if not isinstance(updates,dict) or any(not isinstance(value,str) for value in updates.values()):raise EditConflict('Field updates must contain text values')
                                work.update(name,record,updates)
                            else:raise EditConflict('Choose update or delete for record resolution')
                        else:raise EditConflict('Unknown editing operation: '+str(kind))
                        work.db.execute('RELEASE staged_operation')
                    except (ValueError,KeyError,TypeError,IndexError) as exc:
                        work.db.execute('ROLLBACK TO staged_operation');work.db.execute('RELEASE staged_operation')
                        # ALTER TABLE metadata changes are transactional too.
                        work.meta={row['name']:json.loads(row['value']) for row in work.db.execute('SELECT * FROM _meta')}
                        del notices[snapshot:]
                        errors.append({'operation':operation['id'],'message':str(exc),'details':getattr(exc,'details',{})})
                work.operation='';work.db.commit()
                references_after=[];introduced_refs=[];ledger={'status':'pending','changed_rows_verified':0,'unlogged_rows':'not checked yet'}
                if verify:
                    self.progress('Checking references and every unchanged row',None)
                    before_keys={issue_key(item):item.get('count',1) for item in self.baseline_dependencies}
                    references_after=dependency_findings(work)
                    introduced_refs=[item for item in references_after if item.get('count',1)>before_keys.get(issue_key(item),0)]
                    invalid_exceptions=[item for item in references_after if item['kind']=='duplicate_key' and item['file']=='calendar_dates.txt']
                    if invalid_exceptions:errors.append({'message':'Dated exceptions contain duplicate service/date records. Resolve the exact rows before generating output.','details':{'findings':invalid_exceptions}})
                    if introduced_refs:errors.append({'message':'The staged edit introduces unresolved references or duplicate records. Resolve these records before output.','details':{'findings':introduced_refs[:100],'count':len(introduced_refs)}})
                    ledger=verify_rows(base,work)
                active,_=services(work)
                for row in work.rows('feed_info.txt'):
                    low=row.get('feed_start_date');high=row.get('feed_end_date')
                    outside=sorted(value for value in selected_dates if (low and value<day(low).isoformat()) or (high and value>day(high).isoformat()))
                    if outside:errors.append({'message':'Selected dates are outside feed_info.txt coverage. Stage an explicit feed-date adjustment.','details':{'dates':outside}})
                candidate=self.root/'preview.zip';candidate.unlink(missing_ok=True)
                mandatory={'agency.txt','routes.txt','trips.txt','stop_times.txt','stops.txt','feed_info.txt'}
                for name in work.meta:
                    if name not in mandatory and base.count(name)>0 and work.count(name)==0 and work.db.execute('SELECT 1 FROM _changes WHERE file=? AND after IS NULL LIMIT 1',(name,)).fetchone():
                        item=dict(work.meta[name]);item['omit']=True;work.save_meta(name,item)
                archive={'status':'pending','stored_permissions':'not checked yet','extraction':{'status':'not checked yet'}}
                validation={'counts':None,'findings':[],'suppressed_findings':0};new_findings=[]
                if verify:
                    self.progress('Writing the staged ZIP',None);write_archive(work,self.destination['path'],candidate)
                    self.progress('Verifying ZIP contents and permissions',None)
                    archive=verify_archive(candidate,self.destination['path'],work)
                    self.progress('Validating the corrected export',None)
                    validation=validate_feed(candidate,profile='source-inspection',max_findings=None,progress=self.progress).to_dict()
                    previous=self.baseline_signatures;after=validation_signatures(validation,work)
                    new_counts=after-previous;new_findings=[]
                    for signature,count in new_counts.items():
                        new_findings.append({'rule_id':signature[0],'severity':signature[1],'file':signature[2],'stable_row_id':signature[3],'observed':signature[4],'expected':signature[5],'count':count})
                    serious=[item for item in new_findings if item['severity'] in {'blocker','error'}]
                    if serious:errors.append({'message':'The edit introduces validation errors. Resolve these before generating output.','details':{'findings':serious}})
                    if validation.get('suppressed_findings') or self.baseline_validation.get('suppressed_findings'):
                        errors.append({'message':'The core validator reached its finding limit; a complete defect comparison is unavailable.'})
                file_changes=[]
                for name in sorted(set(base.meta)|set(work.meta)):
                    counts={'added':0,'removed':0,'updated':0}
                    for row in work.db.execute('SELECT before,after FROM _changes WHERE file=?',(name,)):
                        counts['added' if row['before'] is None else 'removed' if row['after'] is None else 'updated']+=1
                    if any(counts.values()) or base.columns(name)!=work.columns(name):file_changes.append({'file':name,**counts,'before_rows':base.count(name),'after_rows':work.count(name),'before_headers':base.meta.get(name,{}).get('headers',[]),'after_headers':work.meta[name]['headers']})
                old_dates,_=services(base);all_days=set().union(*(old_dates.values()),*(active.values()),selected_dates)
                if all_days:
                    first,last=min(all_days),max(all_days)
                else:first=last=date.today().isoformat()
                # Summaries are per day; complete route detail is requested on demand.
                changed_days=[]
                for left,right in zip(effective(base,sorted(all_days)),effective(work,sorted(all_days))):
                    value=left['date']
                    if left!=right:changed_days.append({'date':value,'before_routes':len(left['routes']),'after_routes':len(right['routes']),'before_trips':left['trip_count'],'after_trips':right['trip_count'],
                                                       'routes_losing_service':sorted({route['route_id'] for route in left['routes']}-{route['route_id'] for route in right['routes']})})
                self.paths_unchanged();work.db.commit()
                revision=hashlib.sha256(encode({'operations':operations,'destination':self.destination['sha256'],'source':self.source['sha256'] if self.source else None}).encode()).hexdigest()[:20]
                report={'revision':revision,'ready':verify and not errors,'staged':not verify,'operations':operations,'errors':errors,'notices':notices,
                             'processing':{'retained_changes':retained,'applied_changes':len(operations)-retained},
                             'record_actions':dict(Counter(row[0] for row in work.db.execute("SELECT action FROM _crosswalk WHERE namespace<>'import_selection'"))),
                             'files':file_changes,'content_verification':ledger,'archive_verification':archive,
                             'dependencies':{'pre_existing':self.baseline_dependencies,'after':references_after,'introduced':introduced_refs},
                             'validation':{'profile':'source-inspection','before_counts':self.baseline_validation['counts'],'after_counts':validation['counts'],'introduced':new_findings,'findings':validation['findings'],'suppressed_findings':validation['suppressed_findings']},
                             'limitations':self.destination['limitations']+(self.source['limitations'] if self.source else []),
                             'calendar':{'first_date':first,'last_date':last,'changed_dates':changed_days},
                             'inputs':{'destination':self.destination,'source':self.source},'output_sha256':sha256(candidate) if verify else None}
            finally:
                work.close();base.close()
                if source:source.close()
            temporary.replace(self.root/'work.sqlite')
            (self.root/('change-report-'+revision+'.json')).unlink(missing_ok=True)
            self.report=report;self.operations=copy.deepcopy(operations);self.revision=revision
            self._preview_state={'selected_dates':selected_dates,'calendar_plans':calendar_plans}
            self.progress('Preview ready' if verify else 'Changes staged; verification runs when creating the ZIP',100)
            return self.report

    def open_store(self,which='destination'):
        name='source.sqlite' if which=='source' else 'base.sqlite' if which=='before' else 'work.sqlite'
        if not (self.root/name).is_file():raise EditConflict('This export was not supplied')
        return Store(self.root/name)

    def changes(self,name='',offset=0):
        store=self.open_store()
        try:
            query=' WHERE file=?' if name else '';args=[name] if name else []
            rows=[]
            for row in store.db.execute('SELECT * FROM _changes'+query+' ORDER BY seq LIMIT 50 OFFSET ?',args+[max(0,offset)]):
                before=json.loads(row['before']) if row['before'] else None;after=json.loads(row['after']) if row['after'] else None
                rows.append({'operation':row['operation'],'file':row['file'],'row_id':row['row_id'],'before':before,'after':after,
                             'fields':[key for key in set(before or {})|set(after or {}) if (before or {}).get(key)!=(after or {}).get(key)]})
            total=store.db.execute('SELECT COUNT(*) FROM _changes'+query,args).fetchone()[0]
            return {'rows':rows,'total':total,'offset':offset}
        finally:store.close()

    def calendar(self,dates,route_ids=None,service_ids=None):
        before=self.open_store('before');after=self.open_store()
        try:return {'before':effective(before,dates,route_ids,service_ids,details=True),'after':effective(after,dates,route_ids,service_ids,details=True)}
        finally:before.close();after.close()

    def exceptions(self,offset=0,search=''):
        store=self.open_store()
        try:
            routes={row['route_id']:fields(row) for row in store.rows('routes.txt')};by_service=defaultdict(Counter)
            for row in store.rows('trips.txt'):by_service[row['service_id']][row['route_id']]+=1
            pairs=Counter((row['service_id'],row['date']) for row in store.rows('calendar_dates.txt'))
            entries=[];total=0
            for row in store.rows('calendar_dates.txt'):
                related=[{**routes.get(rid,{'route_id':rid}),'trip_count':count} for rid,count in by_service[row['service_id']].items()]
                item={**fields(row),'row_id':row['_editor_n'],'duplicate_count':pairs[(row['service_id'],row['date'])],'date':day(row['date']).isoformat(),'routes':related,
                      'trip_count':sum(by_service[row['service_id']].values()),'origin':row['_editor_origin']}
                if search and search.casefold() not in encode(item).casefold():continue
                if offset<=total<offset+50:entries.append(item)
                total+=1
            return {'rows':entries,'total':total,'offset':offset}
        finally:store.close()

    def report_file(self):
        path=self.root/('change-report-'+self.revision+'.json')
        if path.is_file():return path
        store=self.open_store();staged=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
        try:
            with staged.open('x',encoding='utf-8') as stream:
                stream.write('{"summary":');json.dump(self.report,stream,ensure_ascii=False)
                for key,sql in [('changes','SELECT * FROM _changes ORDER BY seq'),('crosswalk','SELECT * FROM _crosswalk')]:
                    stream.write(',"'+key+'":[')
                    for number,row in enumerate(store.db.execute(sql)):
                        if number:stream.write(',')
                        record=dict(row)
                        for field in ('before','after','details'):
                            if record.get(field):record[field]=json.loads(record[field])
                        json.dump(record,stream,ensure_ascii=False)
                    stream.write(']')
                stream.write('}')
            staged.replace(path)
            return path
        finally:store.close()

    def crosswalk_file(self):
        path=self.root/('id-crosswalk-'+self.revision+'.csv')
        if path.is_file():return path
        store=self.open_store();staged=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
        try:
            with staged.open('x',encoding='utf-8-sig',newline='') as stream:
                writer=csv.writer(stream);writer.writerow(['operation','namespace','source_id','destination_id','action','details'])
                for row in store.db.execute("SELECT * FROM _crosswalk WHERE namespace<>'import_selection'"):writer.writerow(list(row.values()))
            staged.replace(path)
            return path
        finally:store.close()

    def output_filename(self,revision,filename=''):
        if not isinstance(filename,str):raise EditConflict('Enter a ZIP filename as text')
        stem=re.sub(r'[^\w .()-]','_',Path(self.destination['path']).stem)[:120].strip(' .') or 'GTFS'
        if not re.match(r'\w',stem):stem='GTFS-'+stem
        name=filename.strip()
        if name and not name.lower().endswith('.zip'):name+='.zip'
        name=name or stem+'-edited-'+self.id+'-'+revision[:6]+'.zip'
        if len(name)>185 or len(name.encode('utf-8'))>255:raise EditConflict('This ZIP filename is too long. Use a shorter name.')
        if not re.fullmatch(r'[\w][\w .()-]{0,180}\.zip',name,re.IGNORECASE) or Path(name).name!=name:
            raise EditConflict('Enter a filename without a folder path. Use letters, numbers, spaces, underscores, hyphens, dots or parentheses.')
        if name.casefold() in {Path(item['path']).name.casefold() for item in (self.destination,self.source) if item}:
            raise EditConflict('Choose a different name from the original export so the corrected ZIP is clearly identified.')
        reserved={'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}
        if name.split('.')[0].rstrip().upper() in reserved:raise EditConflict('This filename is reserved on Windows. Choose another name.')
        return name

    def generate(self,revision,filename='',progress=None):
        with self.lock:
            def update(stage,completed=None,total=None):
                if progress:progress(stage,completed,total)
            def fingerprint(path,stage):
                total=path.stat().st_size;completed=0;result=hashlib.sha256();update(stage,0,total)
                with path.open('rb') as stream:
                    for block in iter(lambda:stream.read(1024*1024),b''):
                        result.update(block);completed+=len(block);update(stage,completed,total)
                return result.hexdigest()
            update('Checking the reviewed changes')
            if not self.report or revision!=self.revision or not self.report['ready']:raise EditConflict('Review a successful current preview before generating output')
            update('Checking that original exports are unchanged')
            self.paths_unchanged();candidate=self.root/'preview.zip'
            if fingerprint(candidate,'Checking the verified preview')!=self.report['output_sha256']:raise EditConflict('The preview artifact changed; preview again')
            name=self.output_filename(revision,filename)
            output=output_directory(self.id)/name
            if output.exists() or output.is_symlink():
                if output.is_symlink() or not output.is_file() or fingerprint(output,'Verifying the existing ZIP')!=self.report['output_sha256']:
                    raise EditConflict('A different file already uses this output name. Choose another ZIP filename; the existing file was not changed.')
                self.artifact={'path':str(output),'filename':name,'sha256':self.report['output_sha256'],'revision':revision}
                update('Verified ZIP ready')
                return self.artifact
            created=False
            try:
                with output.open('xb') as outgoing,candidate.open('rb') as incoming:
                    created=True;completed=0;total=candidate.stat().st_size;update('Copying the verified ZIP',0,total)
                    for block in iter(lambda:incoming.read(1024*1024),b''):
                        outgoing.write(block);completed+=len(block);update('Copying the verified ZIP',completed,total)
                if fingerprint(output,'Verifying the completed ZIP')!=self.report['output_sha256']:raise EditConflict('Generated bytes differ from the verified preview')
            except BaseException:
                if created:output.unlink(missing_ok=True)
                raise
            self.artifact={'path':str(output),'filename':name,'sha256':self.report['output_sha256'],'revision':revision}
            update('Verified ZIP ready')
            return self.artifact
