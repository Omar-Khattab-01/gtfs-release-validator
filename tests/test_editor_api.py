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
                artifact=request(f'/api/editors/{ident}/generate',{'revision':data['report']['revision'],'filename':'corrected.zip'})
                content=request(f'/api/editors/{ident}/output.zip')
                with zipfile.ZipFile(io.BytesIO(content)) as archive:self.assertIsNone(archive.testzip());self.assertEqual(set(FILES),set(archive.namelist()))
                self.assertEqual(1,len(request(f'/api/editors/{ident}/report.json')['changes']))
                self.assertIn(b'source_id',request(f'/api/editors/{ident}/crosswalk.csv'))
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
