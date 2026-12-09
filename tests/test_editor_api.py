from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile

from gtfs_validator.editor_web import TASKS
from gtfs_validator.editor import EditorWorkspace,output_directory
from gtfs_validator.web import ValidatorHandler,JOBS
from test_validator import FILES,write_feed


class EditorApiTests(unittest.TestCase):
    def test_staging_calendar_output_report_and_existing_validation_through_http(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'destination.zip';write_feed(path);original=path.read_bytes()
            server=ThreadingHTTPServer(('127.0.0.1',0),ValidatorHandler)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{server.server_port}'
            def request(endpoint,payload=None,header=True):
                req=urllib.request.Request(base+endpoint,data=json.dumps(payload).encode() if payload is not None else None,
                        headers={'Content-Type':'application/json',**({'X-GTFS-Validator':'1'} if header else {})})
                with urllib.request.urlopen(req,timeout=30) as response:
                    content=response.read()
                    return json.loads(content) if 'application/json' in response.headers.get('Content-Type','') else content
            def complete(ident):
                for _ in range(150):
                    data=request('/api/editors/'+ident)
                    if data['status']!='running':
                        self.assertEqual('ready',data['status'],data.get('error'));return data
                    time.sleep(.03)
                self.fail('Editing API timed out')
            def generated(ident,success=True):
                for _ in range(150):
                    data=request(f'/api/editors/{ident}/generation')
                    if data['status']!='running':
                        self.assertEqual('complete' if success else 'failed',data['status'],data.get('error'));return data
                    time.sleep(.02)
                self.fail('ZIP generation API timed out')
            ident=None;run=None
            try:
                with self.assertRaises(urllib.error.HTTPError) as denied:request('/api/editors',{'destination_path':str(path)},False)
                self.assertEqual(403,denied.exception.code)
                ident=request('/api/editors',{'destination_path':'"'+str(path)+'"'})['id'];complete(ident)
                self.assertEqual('r19',request(f'/api/editors/{ident}/catalog')['routes'][0]['route_id'])
                operation={'id':'one','type':'calendar','service_ids':['WKD'],'action':'remove','dates':{'mode':'dates','dates':['2026-10-13']}}
                request(f'/api/editors/{ident}/preview',{'operations':[operation]});data=complete(ident)
                self.assertTrue(data['report']['ready'],data['report']['errors'])
                calendar=request(f'/api/editors/{ident}/calendar?month=2026-10&route_id=r19')
                self.assertEqual(1,calendar['before'][12]['trip_count']);self.assertEqual(0,calendar['after'][12]['trip_count'])
                days=request(f'/api/editors/{ident}/days?date=2026-10-13&date=2026-10-14')
                self.assertEqual(['2026-10-13','2026-10-14'],[day['date'] for day in days['after']])
                self.assertEqual([],days['after'][0]['services']);self.assertEqual('WKD',days['after'][1]['services'][0]['service_id'])
                self.assertEqual(2,request(f'/api/editors/{ident}/exceptions')['total'])
                self.assertEqual(1,request(f'/api/editors/{ident}/changes')['total'])
                from unittest.mock import patch
                entered=threading.Event();release=threading.Event();calls=[];real_generate=EditorWorkspace.generate
                def paused(workspace,*args,**kwargs):
                    calls.append(args);kwargs['progress']('Checking the verified preview',0,1234);entered.set()
                    if not release.wait(3):raise RuntimeError('Test did not release generation')
                    return real_generate(workspace,*args,**kwargs)
                with patch.object(EditorWorkspace,'generate',paused):
                    try:
                        started=request(f'/api/editors/{ident}/generate',{'revision':data['report']['revision'],'filename':'corrected'})
                        self.assertEqual('running',started['generation']['status']);self.assertTrue(entered.wait(1))
                        progress=request(f'/api/editors/{ident}/generation');self.assertEqual('Checking the verified preview',progress['stage']);self.assertEqual(1234,progress['total_bytes'])
                        duplicate=request(f'/api/editors/{ident}/generate',{'revision':data['report']['revision'],'filename':'corrected.zip'})
                        self.assertEqual('running',duplicate['generation']['status']);self.assertEqual(1,len(calls))
                        for endpoint,payload in [('preview',{'operations':[]}),('close',{}),('generate',{'revision':data['report']['revision'],'filename':'different.zip'})]:
                            with self.assertRaises(urllib.error.HTTPError) as blocked:request(f'/api/editors/{ident}/{endpoint}',payload)
                            self.assertEqual(409,blocked.exception.code)
                    finally:release.set()
                    artifact=generated(ident)['artifact']
                self.assertEqual('corrected.zip',artifact['filename'])
                content=request(f'/api/editors/{ident}/output.zip')
                with zipfile.ZipFile(io.BytesIO(content)) as archive:self.assertIsNone(archive.testzip());self.assertEqual(set(FILES),set(archive.namelist()))
                self.assertEqual(1,len(request(f'/api/editors/{ident}/report.json')['changes']))
                self.assertIn(b'source_id',request(f'/api/editors/{ident}/crosswalk.csv'))
                with self.assertRaises(urllib.error.HTTPError) as invalid:request(f'/api/editors/{ident}/generate',{'revision':artifact['revision'],'filename':'bad/name'})
                self.assertEqual(422,invalid.exception.code);self.assertEqual(content,request(f'/api/editors/{ident}/output.zip'))
                previous=artifact;conflict=output_directory(TASKS[ident].workspace.id)/'taken.zip';conflict.write_bytes(b'Keep this file')
                request(f'/api/editors/{ident}/generate',{'revision':artifact['revision'],'filename':'taken.zip'})
                failure=generated(ident,False);self.assertIn('already uses',failure['error']['message'])
                self.assertEqual(b'Keep this file',conflict.read_bytes());self.assertEqual(content,request(f'/api/editors/{ident}/output.zip'))
                self.assertEqual([operation],TASKS[ident].workspace.operations);self.assertTrue(TASKS[ident].workspace.report['ready'])
                request(f'/api/editors/{ident}/generate',{'revision':artifact['revision'],'filename':'Recovered export'})
                artifact=generated(ident)['artifact'];self.assertEqual('Recovered export.zip',artifact['filename'])
                request(f'/api/editors/{ident}/generate',{'revision':artifact['revision'],'filename':'corrected'})
                artifact=generated(ident)['artifact']
                self.assertEqual({key:previous[key] for key in ('path','filename','sha256','revision')},{key:artifact[key] for key in ('path','filename','sha256','revision')})
                self.assertNotEqual(previous['validation']['run_id'],artifact['validation']['run_id'])
                run=request('/api/runs',{'final_path':artifact['path']})['id']
                for _ in range(100):
                    result=request('/api/runs/'+run)
                    if result['status']!='running' and result['status']!='queued':break
                    time.sleep(.03)
                self.assertEqual('complete',result['status'],result['error'])
                self.assertEqual(original,path.read_bytes())
                request(f'/api/editors/{ident}/close',{});self.assertNotIn(ident,TASKS)
            finally:
                server.shutdown();server.server_close();thread.join()
                if ident in TASKS:
                    task=TASKS.pop(ident)
                    if task.workspace:task.workspace.folder.cleanup()
                if run:JOBS.pop(run,None)


if __name__=='__main__':unittest.main()
