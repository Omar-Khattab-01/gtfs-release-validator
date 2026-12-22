import copy
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from gtfs_validator.editor_web import TASKS
from gtfs_validator.engine import validate_feed
from gtfs_validator.web import ValidatorHandler,JOBS
from test_validator import FILES,write_feed


class QuietHandler(ValidatorHandler):
    def log_message(self,*args):pass


class EditedValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.path=self.root/'original.zip'
        self.write_routes()
        self.before_jobs=set(JOBS);self.editors=[]
        self.server=ThreadingHTTPServer(('127.0.0.1',0),QuietHandler);self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        for ident in self.editors:
            task=TASKS.pop(ident,None)
            if task and task.workspace:task.workspace.folder.cleanup()
        for ident in set(JOBS)-self.before_jobs:JOBS.pop(ident,None)
        self.temp.cleanup()
    def write_routes(self,count=2,stops=None):
        routes=FILES['routes.txt'].splitlines()[0]+'\n'+''.join(f'{"rA" if i==0 else "rB" if i==1 else "r"+str(i)},OCT,{7+i},Route {i},3,,\n' for i in range(count))
        extra={'routes.txt':routes,'feed_info.txt':FILES['feed_info.txt'].replace('https://www.octranspo.com','not-a-url'),
               'trips.txt':FILES['trips.txt'].replace('r19,','rA,')+FILES['trips.txt'].split('\n',1)[1].replace('r19,','rB,').replace('t1,','t2,'),
               'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,')}
        if stops:extra['stops.txt']=stops
        write_feed(self.path,extra=extra)
    def request(self,endpoint,payload=None):
        req=urllib.request.Request(self.base+endpoint,data=json.dumps(payload).encode() if payload is not None else None,
            headers={'Content-Type':'application/json','X-GTFS-Validator':'1'})
        with urllib.request.urlopen(req,timeout=15) as response:
            data=response.read();return json.loads(data) if 'application/json' in response.headers.get('Content-Type','') else data
    def wait(self,endpoint,field='status'):
        for _ in range(600):
            data=self.request(endpoint)
            if data[field] not in {'queued','running'}:return data
            time.sleep(.02)
        self.fail('Validation did not finish')
    def open(self,original=''):
        payload={'destination_path':str(self.path)}
        if original:payload['original_run_id']=original
        else:payload['validation_options']={'run_agency':True,'run_mobility':False,'validation_date':'2026-10-01'}
        ident=self.request('/api/editors',payload)['id'];self.editors.append(ident)
        self.assertEqual('ready',self.wait('/api/editors/'+ident)['status']);return ident
    def preview(self,ident,operations):
        self.request(f'/api/editors/{ident}/preview',{'operations':operations});data=self.wait('/api/editors/'+ident)
        self.assertEqual('ready',data['status'],data.get('error'));self.assertTrue(data['report']['ready'],data['report']['errors']);return data['report']
    def generate(self,ident,report,*,validate=True,**extra):
        self.request(f'/api/editors/{ident}/generate',{'revision':report['revision'],**extra});data=self.wait(f'/api/editors/{ident}/generation')
        self.assertEqual('complete',data['status'],data.get('error'));artifact=data['artifact'];self.assertNotIn('validation',artifact)
        if not validate:return artifact
        payload={'revision':artifact['revision'],'sha256':artifact['sha256']}
        if 'validation_options' in extra:payload['validation_options']=extra['validation_options']
        self.request(f'/api/editors/{ident}/validate',payload);data=self.wait(f'/api/editors/{ident}/generation')
        self.assertEqual('complete',data['status'],data.get('error'));return data['artifact']
    def log(self,ident,artifact):
        query=urllib.parse.urlencode({'revision':artifact['revision'],'sha256':artifact['sha256'],'profile_id':artifact['validation']['profile_id']})
        return self.request(f'/api/editors/{ident}/output-validation.json?{query}')
    def color_messages(self,log):
        table=next(table for table in log['audit']['validations']['final']['agency']['files'] if table['file']=='routes.txt')
        return [item['message'] for level in ('errors','warnings') for item in table[level] if 'route_color' in item['message'] or 'route_text_color' in item['message']]

    def test_open_stage_and_create_never_run_validators_even_when_all_engines_are_enabled(self):
        jobs=set(JOBS);original=self.path.read_bytes()
        with patch('gtfs_validator.engine.validate_feed',side_effect=AssertionError('No specification checks during editing')) as core,patch('gtfs_validator.editor_validation.validate_output',side_effect=AssertionError('No full audit during ZIP creation')) as audit,patch('gtfs_validator.web.agency_checks',side_effect=AssertionError('No OC Transpo during creation')) as agency,patch('gtfs_validator.web.mobility_checks',side_effect=AssertionError('No canonical validator during creation')) as mobility:
            payload={'destination_path':str(self.path),'validation_options':{'run_agency':True,'run_mobility':True,'mobility_jar':'unavailable.jar'}}
            ident=self.request('/api/editors',payload)['id'];self.editors.append(ident);self.assertEqual('ready',self.wait('/api/editors/'+ident)['status'])
            operation={'id':'remove-a','type':'remove_routes','route_ids':['rA']}
            self.request(f'/api/editors/{ident}/stage',{'operations':[operation]});staged=self.wait('/api/editors/'+ident)['report']
            artifact=self.generate(ident,staged,validate=False,validation_options={'run_agency':True,'run_mobility':True})
            for engine in (core,audit,agency,mobility):engine.assert_not_called()
        report=self.request('/api/editors/'+ident)['report'];self.assertTrue(report['ready']);self.assertEqual('not_run',report['validation']['status'])
        self.assertIsNone(report['validation']['after_counts']);self.assertNotIn('validation',artifact);self.assertEqual(jobs,set(JOBS))
        with zipfile.ZipFile(artifact['path']) as archive:
            self.assertIsNone(archive.testzip());self.assertNotIn(b'rA,',archive.read('routes.txt'));self.assertIn(b'rB,',archive.read('routes.txt'))
        with self.assertRaises(urllib.error.HTTPError):self.request(f'/api/editors/{ident}/output-validation.json')
        self.assertEqual(original,self.path.read_bytes())

    def test_explicit_field_edit_is_verified_without_spec_checks_then_optional_validation_reports_it(self):
        ident=self.open();operation={'id':'requested-time','type':'resolve_record','file':'stop_times.txt','row_id':1,'action':'update','fields':{'arrival_time':'invalid-time'}}
        report=self.preview(ident,[operation]);self.assertEqual('not_run',report['validation']['status'])
        artifact=self.generate(ident,report,validate=False);before=Path(artifact['path']).read_bytes()
        self.assertNotIn('validation',artifact)
        self.request(f'/api/editors/{ident}/validate',{'revision':artifact['revision'],'sha256':artifact['sha256']})
        result=self.wait(f'/api/editors/{ident}/generation');self.assertEqual('complete',result['status'],result.get('error'))
        audited=result['artifact'];log=self.log(ident,audited)
        self.assertTrue(any(row['rule_id']=='TIME002' for row in log['audit']['validations']['final']['technical']['findings']))
        self.assertEqual(before,Path(artifact['path']).read_bytes());self.assertEqual(artifact['sha256'],audited['sha256'])

    def test_validation_of_an_old_revision_or_different_sha_cannot_start(self):
        ident=self.open();report=self.preview(ident,[]);artifact=self.generate(ident,report,validate=False)
        jobs=set(JOBS)
        with patch('gtfs_validator.editor_validation.validate_output') as audit:
            for payload in ({'revision':artifact['revision'],'sha256':'wrong-sha'},{'revision':'old-revision','sha256':artifact['sha256']}):
                with self.assertRaises(urllib.error.HTTPError):self.request(f'/api/editors/{ident}/validate',payload)
            audit.assert_not_called()
        self.assertEqual(jobs,set(JOBS));self.assertEqual(artifact,self.request('/api/editors/'+ident)['artifact'])

    def test_optional_validation_is_single_flight_and_failure_keeps_the_created_zip(self):
        ident=self.open();report=self.preview(ident,[]);artifact=self.generate(ident,report,validate=False)
        before=Path(artifact['path']).read_bytes();entered=threading.Event();release=threading.Event()
        payload={'revision':artifact['revision'],'sha256':artifact['sha256']}
        def fail(*args):
            entered.set();release.wait(10);raise OSError('Optional audit unavailable')
        with patch('gtfs_validator.editor_validation.validate_output',side_effect=fail) as audit:
            try:
                self.request(f'/api/editors/{ident}/validate',payload);self.assertTrue(entered.wait(5))
                self.assertEqual('running',self.request(f'/api/editors/{ident}/validate',payload)['generation']['status'])
                self.assertEqual(before,self.request(f'/api/editors/{ident}/output.zip'))
                for action,body in [('generate',{'revision':report['revision']}),('close',{}),('stage',{'operations':[]})]:
                    with self.assertRaises(urllib.error.HTTPError) as error:self.request(f'/api/editors/{ident}/{action}',body)
                    self.assertEqual(409,error.exception.code)
                with self.assertRaises(urllib.error.HTTPError):self.request(f'/api/editors/{ident}/output-validation.json')
                audit.assert_called_once()
            finally:release.set()
            result=self.wait(f'/api/editors/{ident}/generation')
        self.assertEqual('failed',result['status']);self.assertIn('Optional audit unavailable',result['error']['message'])
        self.assertEqual(artifact,self.request('/api/editors/'+ident)['artifact']);self.assertEqual(before,self.request(f'/api/editors/{ident}/output.zip'))
        self.assertEqual([],TASKS[ident].workspace.operations);self.assertEqual('not_run',TASKS[ident].workspace.report['validation']['status'])

    def test_quick_stage_then_generate_and_requested_validation_refresh_their_separate_reports(self):
        ident=self.open();before=self.path.read_bytes();operation={'id':'remove-a','type':'remove_routes','route_ids':['rA']}
        self.request(f'/api/editors/{ident}/stage',{'operations':[operation]});staged=self.wait('/api/editors/'+ident)['report']
        self.assertTrue(staged['staged']);self.assertFalse(staged['ready'])
        self.assertTrue(self.request(f'/api/editors/{ident}/report.json')['summary']['staged'])
        artifact=self.generate(ident,staged,filename='From staged edits')
        report=self.request('/api/editors/'+ident)['report'];self.assertTrue(report['ready']);self.assertFalse(report['staged'])
        self.assertEqual(report,self.request(f'/api/editors/{ident}/generation')['report'])
        self.assertEqual(report['output_sha256'],artifact['sha256'])
        self.assertFalse(self.request(f'/api/editors/{ident}/report.json')['summary']['staged'])
        messages=self.color_messages(self.log(ident,artifact));self.assertTrue(any('rB' in message for message in messages));self.assertFalse(any('rA' in message for message in messages))
        self.assertEqual(before,self.path.read_bytes())

    def test_generation_blocks_deferred_reference_errors_and_keeps_staged_records(self):
        ident=self.open();operation={'id':'bad-reference','type':'resolve_record','file':'trips.txt','row_id':1,'action':'update','fields':{'route_id':'missing-route'}}
        self.request(f'/api/editors/{ident}/stage',{'operations':[operation]});staged=self.wait('/api/editors/'+ident)['report']
        self.assertTrue(staged['staged']);self.assertFalse(staged['errors'])
        self.request(f'/api/editors/{ident}/generate',{'revision':staged['revision'],'filename':'Should not exist.zip'})
        failed=self.wait(f'/api/editors/{ident}/generation');self.assertEqual('failed',failed['status']);self.assertFalse(failed['report']['ready'])
        self.assertIn('unresolved references',str(failed['report']['errors']))
        self.assertIsNone(self.request('/api/editors/'+ident)['artifact'])
        self.assertEqual([operation],TASKS[ident].workspace.operations)

    def test_hastus_source_messages_are_reassessed_without_changing_the_raw_log_or_original_audit(self):
        raw_log=('Error: Route 7 is missing its main and secondary colour values.\n'
                 'Error: Route 8 is missing its main and secondary colour values.\n'
                 'Warning: Station 3034 (10017) is marked with usage station but is missing an english station description.\n'
                 'Warning: Something unfamiliar needs review.\n')
        info=zipfile.ZipInfo('error_warning.txt');info.create_system=3;info.external_attr=(stat.S_IFREG|0o644)<<16
        with zipfile.ZipFile(self.path,'a') as archive:archive.writestr(info,raw_log)
        original_bytes=self.path.read_bytes()
        run=self.request('/api/runs',{'hastus_path':str(self.path),'run_agency':True,'run_mobility':False,'validation_date':'2026-10-01'})['id']
        original=copy.deepcopy(self.wait('/api/runs/'+run))
        self.assertEqual(4,original['report']['stats']['individual_feeds']['hastus']['hastus_diagnostics']['counts']['messages'])
        ident=self.open(run)
        for operations in ([{'id':'remove-A','type':'remove_routes','route_ids':['rA']}],
                           [{'id':'correct-A','type':'resolve_record','file':'routes.txt','row_id':1,'action':'update','fields':{'route_color':'0072CE','route_text_color':'FFFFFF'}}], []):
            with self.subTest(operations=operations):
                artifact=self.generate(ident,self.preview(ident,operations));log=self.log(ident,artifact)
                self.assertEqual('hastus',artifact['validation']['role']);self.assertEqual('complete',log['status'])
                inspection=log['audit']['report']['stats']['individual_feeds']['hastus'];diagnostics=inspection['hastus_diagnostics']
                active=diagnostics['log']['messages'];resolved=diagnostics['log'].get('resolved_messages',[])
                self.assertEqual(3 if operations else 4,len(active));self.assertEqual(1 if operations else 0,len(resolved))
                self.assertTrue(any(entry.get('public_route')=='8' for entry in active))
                self.assertTrue(any(entry.get('stop_id')=='10017' for entry in active))
                self.assertTrue(any(entry['kind']=='unknown' for entry in active))
                if operations:self.assertEqual('7',resolved[0]['public_route'])
                findings=[item['message'] for item in inspection['validation']['findings'] if item['rule_id']=='OIG001']
                self.assertEqual(not operations,any('Route 7 ' in item for item in findings))
                self.assertTrue(any('Route 8 ' in item for item in findings))
                with zipfile.ZipFile(artifact['path']) as archive:self.assertEqual(raw_log.encode(),archive.read('error_warning.txt'))
                self.assertEqual(original,self.request('/api/runs/'+run));self.assertEqual(original_bytes,self.path.read_bytes())

    def test_removed_route_findings_follow_output_bytes_and_undo_without_changing_original_audit(self):
        original_bytes=self.path.read_bytes()
        run=self.request('/api/runs',{'final_path':str(self.path),'run_agency':True,'run_mobility':False,'validation_date':'2026-10-01'})['id']
        original=self.wait('/api/runs/'+run);self.assertEqual('complete',original['status']);original=copy.deepcopy(original)
        ident=self.open(run);remove={'id':'remove-A','type':'remove_routes','route_ids':['rA']}
        report=self.preview(ident,[remove]);artifact=self.generate(ident,report);log=self.log(ident,artifact)
        self.assertEqual('complete',log['status']);self.assertEqual('2026-10-01',log['profile']['settings']['validation_date'])
        colors=self.color_messages(log);self.assertTrue(any('rB' in message for message in colors));self.assertFalse(any('rA' in message for message in colors))
        self.assertEqual(artifact['sha256'],log['edited_export']['output_sha256']);self.assertEqual(artifact['revision'],log['edited_export']['revision'])
        tables=log['audit']['validations']['final']['agency']['files'];self.assertTrue(next(table for table in tables if table['file']=='feed_info.txt')['errors'])
        self.assertEqual(original,self.request('/api/runs/'+run));self.assertEqual(original_bytes,self.path.read_bytes())
        old=copy.deepcopy(artifact);old_audit=copy.deepcopy(log['audit'])
        undone_report=self.preview(ident,[]);undone=self.generate(ident,undone_report);undo_log=self.log(ident,undone)
        self.assertNotEqual(old['sha256'],undone['sha256']);self.assertTrue(any('rA' in message for message in self.color_messages(undo_log)))
        with self.assertRaises(urllib.error.HTTPError):self.log(ident,old)
        restaged=self.generate(ident,self.preview(ident,[remove]));restaged_log=self.log(ident,restaged)
        self.assertEqual(old['sha256'],restaged['sha256']);self.assertEqual(old['validation']['profile_id'],restaged['validation']['profile_id'])
        self.assertNotEqual(old['validation']['run_id'],restaged['validation']['run_id']);self.assertFalse(any('rA' in message for message in self.color_messages(restaged_log)))
        self.assertEqual(old_audit,self.request('/api/runs/'+old['validation']['run_id']))
        self.assertEqual(original,self.request('/api/runs/'+run))

    def test_correcting_A_keeps_B_and_new_unresolved_findings_in_the_full_log(self):
        ident=self.open();report=self.preview(ident,[{'id':'correct-A','type':'resolve_record','file':'routes.txt','row_id':1,'action':'update','fields':{'route_color':'0072CE','route_text_color':'FFFFFF','route_long_name':''}}])
        artifact=self.generate(ident,report);log=self.log(ident,artifact);colors=self.color_messages(log)
        self.assertFalse(any('rA' in message for message in colors));self.assertTrue(any('rB' in message for message in colors))
        routes=next(table for table in log['audit']['validations']['final']['agency']['files'] if table['file']=='routes.txt')
        self.assertTrue(any('route_long_name' in item['message'] and 'rA' in item['message'] for item in routes['warnings']+routes['errors']))
        self.assertFalse(log['summary']['decision'].startswith('ELIGIBLE'))

    def test_requested_full_log_keeps_more_than_100_findings_and_250_agency_records(self):
        bad_stops=FILES['stops.txt']+''.join(f'bad{i},Stop,invalid,-75.6,0,,0\n' for i in range(160))
        self.write_routes(160,stops=bad_stops);ident=self.open();report=self.preview(ident,[])
        self.assertEqual('not_run',report['validation']['status'])
        artifact=self.generate(ident,report);log=self.log(ident,artifact);technical=log['audit']['validations']['final']['technical']
        self.assertGreater(len(technical['findings']),100)
        routes=next(table for table in log['audit']['validations']['final']['agency']['files'] if table['file']=='routes.txt')
        self.assertGreater(sum(len(routes[level]) for level in ('errors','warnings')),250)
        self.assertTrue(all(routes['counts'][level]==len(routes[level]) for level in ('errors','warnings','info')))
        self.assertIsNone(log['audit']['validations']['final']['agency']['sample_limit_per_file'])

    def test_validation_failure_is_explicit_and_a_changed_profile_cannot_return_an_old_log(self):
        ident=self.open();report=self.preview(ident,[])
        with patch('gtfs_validator.web.agency_checks',side_effect=OSError('Test agency validator unavailable')):
            failed=self.generate(ident,report);failed_log=self.log(ident,failed)
        self.assertEqual('incomplete',failed_log['status']);self.assertEqual('VALIDATION INCOMPLETE',failed['validation']['decision']);self.assertIsNone(failed['validation']['engine_counts']['agency'])
        self.assertTrue(any('unavailable' in issue for issue in failed['validation']['issues']))
        recovered=self.generate(ident,report,validation_options={'validation_date':'2026-11-01'})
        self.assertEqual(failed['sha256'],recovered['sha256']);self.assertNotEqual(failed['validation']['profile_id'],recovered['validation']['profile_id'])
        self.assertEqual('complete',self.log(ident,recovered)['status'])
        with self.assertRaises(urllib.error.HTTPError):self.log(ident,failed)

    def test_canonical_occurrence_counts_and_sampling_are_disclosed_without_filtering(self):
        ident=self.open();report=self.preview(ident,[])
        canonical={'status':'complete','counts':{'ERROR':0,'WARNING':15,'INFO':0},'notices':[{'code':'test_warning','severity':'WARNING','totalNotices':15,'sampleNotices':[{'filename':'routes.txt','fieldName':'route_color'}]}]}
        with patch('gtfs_validator.web.mobility_checks',return_value=(canonical,None)):
            artifact=self.generate(ident,report,validation_options={'run_mobility':True});log=self.log(ident,artifact)
        self.assertEqual(15,log['audit']['validations']['final']['mobility']['counts']['WARNING'])
        self.assertEqual(15,artifact['validation']['evidence_limits'][0]['total_occurrences']);self.assertFalse(artifact['validation']['decision'].startswith('ELIGIBLE'))

    def test_full_core_validation_does_not_apply_the_10000_finding_cap(self):
        stops=FILES['stops.txt']+''.join(f'bad{i},Stop,invalid,-75.6,0,,0\n' for i in range(10020))
        self.write_routes(stops=stops);result=validate_feed(self.path,max_findings=None)
        self.assertGreater(len(result.findings),10000);self.assertEqual(0,result.suppressed_findings)
