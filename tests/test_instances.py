from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile

from test_validator import FILES,write_feed


class IndependentInstancesTests(unittest.TestCase):
    def test_two_cli_processes_validate_edit_and_offload_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);feeds=[root/'A.zip',root/'B.zip'];write_feed(feeds[0])
            write_feed(feeds[1],extra={name:text.replace('r19','r20').replace(',19,',',20,').replace('t1','t2').replace('shape19','shape20') for name,text in FILES.items()})
            original=[path.read_bytes() for path in feeds];processes=[];streams=[];bases=[]
            env={**os.environ,'GTFS_VALIDATOR_CACHE_DIR':str(root/'cache')}
            def request(base,path,payload=None):
                req=urllib.request.Request(base+path,data=json.dumps(payload).encode() if payload is not None else None,headers={'Content-Type':'application/json','X-GTFS-Validator':'1'})
                with urllib.request.urlopen(req,timeout=15) as response:
                    body=response.read();return json.loads(body) if 'application/json' in response.headers.get('Content-Type','') else body
            def wait(base,path,key='status'):
                deadline=time.monotonic()+30
                while time.monotonic()<deadline:
                    data=request(base,path)
                    if data[key] not in {'queued','running'}:return data
                    time.sleep(.02)
                self.fail('Instance did not complete its operation')
            def validate(pair):
                base,path=pair
                ident=request(base,'/api/runs',{'final_path':str(path),'save_indexes':True})['id']
                result=wait(base,'/api/runs/'+ident)
                self.assertEqual('complete',result['status'],result.get('error'))
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),result['report']['sha256'])
                return result
            def generate(pair):
                base,path=pair
                ident=request(base,'/api/editors',{'destination_path':str(path),'validation_options':{'run_agency':False,'run_mobility':False,'validation_date':'2026-10-01'}})['id']
                self.assertEqual('ready',wait(base,'/api/editors/'+ident)['status'])
                request(base,f'/api/editors/{ident}/preview',{'operations':[]});preview=wait(base,'/api/editors/'+ident)
                self.assertTrue(preview['report']['ready'],preview.get('error'))
                request(base,f'/api/editors/{ident}/generate',{'revision':preview['report']['revision'],'filename':'independent.zip'})
                result=wait(base,f'/api/editors/{ident}/generation');self.assertEqual('complete',result['status'],result.get('error'))
                artifact=result['artifact'];self.assertNotIn('validation',artifact)
                data=request(base,f'/api/editors/{ident}/output.zip');self.assertEqual(artifact['sha256'],hashlib.sha256(data).hexdigest())
                request(base,f'/api/editors/{ident}/validate',{'revision':artifact['revision'],'sha256':artifact['sha256']})
                validated=wait(base,f'/api/editors/{ident}/generation');self.assertEqual('complete',validated['status'],validated.get('error'))
                artifact=validated['artifact'];self.assertEqual('complete',artifact['validation']['status'])
                log=request(base,f'/api/editors/{ident}/output-validation.json')
                self.assertEqual(artifact['sha256'],log['edited_export']['output_sha256'])
                with zipfile.ZipFile(io.BytesIO(data)) as output,zipfile.ZipFile(path) as source:
                    self.assertIsNone(output.testzip());self.assertEqual(source.namelist(),output.namelist())
                    for item in output.infolist():
                        self.assertEqual(source.read(item.filename),output.read(item.filename))
                        self.assertEqual(3,item.create_system);self.assertEqual(stat.S_IFREG|0o644,item.external_attr>>16)
                return ident,artifact
            try:
                for number in range(2):
                    log=root/f'instance-{number}.log';stream=log.open('w');streams.append(stream)
                    process=subprocess.Popen([sys.executable,'-u','-m','gtfs_validator','serve','--port','0'],env=env,stdout=stream,stderr=subprocess.STDOUT);processes.append(process)
                    deadline=time.monotonic()+15
                    while time.monotonic()<deadline:
                        text=log.read_text();match=re.search(r'available at (http://127\.0\.0\.1:\d+)',text)
                        if match:bases.append(match[1]);break
                        self.assertIsNone(process.poll(),text);time.sleep(.02)
                    else:self.fail('Server did not bind: '+log.read_text())
                instances=[request(base,'/api/instance') for base in bases]
                self.assertEqual(2,len({item['port'] for item in instances}));self.assertEqual(2,len({item['instance_id'] for item in instances}))
                self.assertEqual([p.pid for p in processes],[item['pid'] for item in instances])
                with ThreadPoolExecutor(2) as pool:results=list(pool.map(validate,zip(bases,feeds)))
                for number,result in enumerate(results):
                    self.assertEqual(instances[number]['instance_id'],result['instance_id'])
                    with self.assertRaises(urllib.error.HTTPError) as error:request(bases[1-number],'/api/runs/'+result['id'])
                    self.assertEqual(404,error.exception.code)
                self.assertEqual(2,len(json.loads((root/'cache/source-paths.json').read_text())['sources']))
                for database in (root/'cache').glob('index-*.sqlite'):
                    with closing(sqlite3.connect(database)) as db:self.assertEqual('ok',db.execute('PRAGMA quick_check').fetchone()[0])
                with ThreadPoolExecutor(2) as pool:reopened=list(pool.map(validate,zip(bases,reversed(feeds))))
                self.assertTrue(all('Reused saved audit' in item['audit_cache_status'] for item in reopened))
                with ThreadPoolExecutor(2) as pool:outputs=list(pool.map(generate,zip(bases,feeds)))
                self.assertNotEqual(outputs[0][1]['path'],outputs[1][1]['path']);self.assertNotEqual(outputs[0][1]['sha256'],outputs[1][1]['sha256'])
                with self.assertRaises(urllib.error.HTTPError):request(bases[1],f'/api/editors/{outputs[0][0]}/output.zip')
                digest=hashlib.sha256(original[0]).hexdigest();name=f'index-v2-{digest}.sqlite'
                # Ensure A has a live saved snapshot, then offload that cache
                # from B and force a new stop-time SQL query in A.
                run=results[0]['id'];request(bases[0],f'/api/runs/{run}/viewer?source=final&table=stop_times.txt')
                cleanup=request(bases[1],'/api/cache/offload',{'name':name})
                self.assertIn(name,cleanup['cleanup']['removed'])
                page=request(bases[0],f'/api/runs/{run}/viewer?source=final&table=stop_times.txt&offset=1')
                self.assertEqual('2',page['rows'][0]['stop_sequence'])
                self.assertEqual(original,[path.read_bytes() for path in feeds])
                for number,result in enumerate(results):
                    text=(root/f'instance-{number}.log').read_text()
                    self.assertIn(f'PID {processes[number].pid}',text);self.assertIn(f'port {instances[number]["port"]}',text)
                    self.assertIn(f'Run {result["id"]} complete:',text)
                    self.assertNotIn(f'Run {results[1-number]["id"]} started',text)
            finally:
                for process in processes:
                    if process.poll() is None:process.terminate()
                for process in processes:
                    try:process.wait(timeout=10)
                    except subprocess.TimeoutExpired:process.kill();process.wait()
                for stream in streams:stream.close()
