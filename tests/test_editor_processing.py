import copy
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
import zipfile

from gtfs_validator.editor import EditorWorkspace,dependency_findings,verify_rows
from gtfs_validator.editor_store import Store,EditConflict,load_archive,quote
from gtfs_validator.editor_web import TASKS
from gtfs_validator.web import ValidatorHandler
from test_validator import FILES,write_feed


def change(ident,value):
    return {'id':ident,'type':'calendar','service_ids':['WKD'],'action':'remove','dates':{'mode':'dates','dates':[value]}}


class EditorProcessingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'original.zip';write_feed(self.source)

    def workspace(self):
        workspace=EditorWorkspace(self.source);self.addCleanup(workspace.folder.cleanup);return workspace

    def test_loading_reports_rows_and_checks_crc_of_known_and_unknown_members(self):
        header=FILES['stop_times.txt'].splitlines()[0]+'\n'
        rows=''.join(f't1,05:00:00,05:00:00,10017,{i+1},0,0,1\n' for i in range(10001))
        write_feed(self.source,extra={'stop_times.txt':header+rows,'opaque.bin':'preserve me'})
        original=self.source.read_bytes();events=[]
        load_archive(self.source,self.root/'loaded.sqlite',progress=lambda *event:events.append(event))
        self.assertGreaterEqual(len([message for message,percent in events if message.startswith('Reading stop_times.txt:')]),2)
        self.assertTrue(any('Indexing stop_times.txt' in message and percent is None for message,percent in events))
        self.assertEqual(original,self.source.read_bytes())
        for number,name in enumerate(('stop_times.txt','opaque.bin')):
            data=bytearray(original)
            with zipfile.ZipFile(self.source) as archive:info=archive.getinfo(name)
            filename,extra=struct.unpack_from('<HH',data,info.header_offset+26)
            data[info.header_offset+30+filename+extra+info.compress_size//2]^=1
            corrupt=self.root/f'corrupt-{number}.zip';corrupt.write_bytes(data)
            with self.subTest(name=name),self.assertRaises((zipfile.BadZipFile,EditConflict)):
                load_archive(corrupt,self.root/f'bad-{number}.sqlite')
            self.assertEqual(bytes(data),corrupt.read_bytes())

    def test_appending_keeps_verified_changes_and_matches_a_complete_replay(self):
        workspace=self.workspace();one=change('one','2026-10-13');two=change('two','2026-10-14')
        workspace.preview([one])
        from gtfs_validator.editor import calendar_edit
        with patch('gtfs_validator.editor.calendar_edit',wraps=calendar_edit) as apply:
            report=workspace.preview([one,two]);self.assertEqual(1,apply.call_count)
        self.assertEqual({'retained_changes':1,'applied_changes':1},report['processing'])
        replay=self.workspace().preview([one,two]);self.assertEqual(replay['output_sha256'],report['output_sha256'])
        undone=workspace.preview([one]);self.assertEqual(0,undone['processing']['retained_changes'])
        edited=copy.deepcopy(one);edited['dates']['dates']=['2026-10-15']
        self.assertEqual(0,workspace.preview([edited,two])['processing']['retained_changes'])

    def test_quick_staging_defers_zip_and_full_checks_until_verification(self):
        workspace=self.workspace();one=change('one','2026-10-13');two=change('two','2026-10-14')
        original=self.source.read_bytes()
        with patch('gtfs_validator.engine.validate_feed',side_effect=AssertionError('Unexpected complete validation')),patch('gtfs_validator.editor.write_archive',side_effect=AssertionError('Unexpected ZIP rebuild')):
            staged=workspace.preview([one],verify=False)
            self.assertTrue(staged['staged']);self.assertFalse(staged['ready']);self.assertIsNone(staged['output_sha256'])
            self.assertFalse((workspace.root/'preview.zip').exists())
            staged_report=workspace.report_file();self.assertTrue(json.loads(staged_report.read_text())['summary']['staged'])
            self.assertEqual(0,workspace.calendar(['2026-10-13'])['after'][0]['trip_count'])
            appended=workspace.preview([one,two],verify=False)
            self.assertEqual({'retained_changes':1,'applied_changes':1},appended['processing'])
        with self.assertRaises(EditConflict):workspace.generate(workspace.revision)
        from gtfs_validator.editor import calendar_edit
        with patch('gtfs_validator.editor.calendar_edit',wraps=calendar_edit) as apply:
            verified=workspace.preview([one,two]);self.assertEqual(0,apply.call_count)
        self.assertTrue(verified['ready'],verified['errors']);self.assertFalse(verified['staged'])
        self.assertTrue(json.loads(workspace.report_file().read_text())['summary']['ready'])
        self.assertTrue(workspace.generate(workspace.revision)['sha256'])
        undone=workspace.preview([one],verify=False);self.assertEqual(0,undone['processing']['retained_changes'])
        self.assertEqual(1,workspace.calendar(['2026-10-14'])['after'][0]['trip_count'])
        self.assertEqual(original,self.source.read_bytes())

    def test_full_checks_reject_tampering_after_unverified_staging(self):
        workspace=self.workspace();one=change('one','2026-10-13');workspace.preview([one],verify=False)
        work=workspace.open_store()
        try:work.db.execute(f'UPDATE {work.table("stops.txt")} SET stop_name=? WHERE _editor_n=1',('unlogged',))
        finally:work.close()
        with self.assertRaisesRegex(EditConflict,'Unrelated row changed'):workspace.preview([one])
        self.assertTrue(workspace.report['staged']);self.assertFalse(workspace.report['ready'])

    def test_an_omitted_table_can_be_restored_by_a_later_change(self):
        workspace=self.workspace();remove={'id':'delete-exception','type':'resolve_record','file':'calendar_dates.txt','row_id':1,'action':'delete'}
        first=workspace.preview([remove]);self.assertTrue(first['ready'],first['errors'])
        with zipfile.ZipFile(workspace.root/'preview.zip') as archive:self.assertNotIn('calendar_dates.txt',archive.namelist())
        second=workspace.preview([remove,change('add-removal','2026-10-13')]);self.assertTrue(second['ready'],second['errors'])
        with zipfile.ZipFile(workspace.root/'preview.zip') as archive:self.assertIn(b'20261013',archive.read('calendar_dates.txt'))
        self.assertEqual(self.workspace().preview([remove,change('add-removal','2026-10-13')])['output_sha256'],second['output_sha256'])

    def test_sql_field_verification_rejects_unlogged_updates_additions_and_deletions(self):
        for action in ('update','add','delete'):
            with self.subTest(action=action):
                workspace=self.workspace();base=workspace.open_store('before');work=workspace.open_store()
                try:
                    if action=='update':work.db.execute(f'UPDATE {work.table("stops.txt")} SET stop_name=? WHERE _editor_n=1',('unexpected name',))
                    elif action=='add':work.db.execute(f'INSERT INTO {work.table("stops.txt")} (stop_id,stop_name) VALUES (?,?)',('new','unlogged'))
                    else:work.db.execute(f'DELETE FROM {work.table("stops.txt")} WHERE _editor_n=1')
                    with self.assertRaisesRegex(EditConflict,'Unrelated row changed'):verify_rows(base,work)
                finally:base.close();work.close()

    def test_incremental_preview_still_checks_unchanged_rows_and_keeps_previous_report_on_failure(self):
        workspace=self.workspace();one=change('one','2026-10-13');original=self.source.read_bytes()
        previous=copy.deepcopy(workspace.preview([one]))
        store=workspace.open_store()
        try:store.db.execute(f'UPDATE {store.table("stops.txt")} SET stop_name=? WHERE _editor_n=1',('tampered',))
        finally:store.close()
        with self.assertRaisesRegex(EditConflict,'Unrelated row changed'):workspace.preview([one,change('two','2026-10-14')])
        self.assertEqual(previous,workspace.report);self.assertEqual([one],workspace.operations);self.assertEqual(original,self.source.read_bytes())

    def test_sql_references_keep_missing_and_polymorphic_findings(self):
        write_feed(self.source,extra={'trips.txt':FILES['trips.txt'].replace('r19,','missing-route,'),
                                    'translations.txt':'table_name,field_name,language,translation,record_id,record_sub_id,field_value\ntrips,trip_headsign,fr,Test,missing-trip,,\n'})
        workspace=self.workspace();issues=workspace.baseline_dependencies
        self.assertTrue(any(issue.get('namespace')=='route' and issue.get('value')=='missing-route' for issue in issues))
        self.assertTrue(any(issue.get('namespace')=='trip' and issue.get('value')=='missing-trip' for issue in issues))

    def test_new_preview_resets_status_immediately_and_status_polling_omits_the_report(self):
        class Quiet(ValidatorHandler):
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Quiet);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        ident=None;release=threading.Event();entered=threading.Event()
        def request(path,payload=None):
            req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}'+path,data=json.dumps(payload).encode() if payload is not None else None,headers={'Content-Type':'application/json','X-GTFS-Validator':'1'})
            with urllib.request.urlopen(req,timeout=10) as response:return json.load(response)
        def wait():
            for _ in range(500):
                data=request('/api/editors/'+ident)
                if data['status']!='running':return data
                time.sleep(.01)
            self.fail('Editor timed out')
        real=EditorWorkspace.preview
        def paused(*args,**kwargs):
            entered.set()
            if not release.wait(3):raise RuntimeError('Test did not release preview')
            return real(*args,**kwargs)
        try:
            ident=request('/api/editors',{'destination_path':str(self.source),'request_id':'open-request'})['id']
            opened=wait();self.assertEqual('Workspace ready',opened['progress']);self.assertIsNone(opened['report'])
            self.assertFalse((TASKS[ident].workspace.root/'preview.zip').exists())
            TASKS[ident].update('Old operation label',70)
            with patch.object(EditorWorkspace,'preview',paused):
                request(f'/api/editors/{ident}/preview',{'operations':[change('one','2026-10-13')],'request_id':'new-request'})
                self.assertTrue(entered.wait(1));current=request(f'/api/editors/{ident}?summary=1')
                self.assertEqual('new-request',current['request_id']);self.assertEqual('Preparing the current staged changes',current['progress'])
                self.assertIsNone(current['percent']);self.assertIsNone(current['report']);self.assertGreaterEqual(current['elapsed_seconds'],0)
                release.set();self.assertEqual('ready',wait()['status'])
            self.assertIsNone(request(f'/api/editors/{ident}?summary=1')['report'])
            self.assertTrue(request('/api/editors/'+ident)['report']['ready'])
        finally:
            release.set();server.shutdown();server.server_close();thread.join()
            if ident in TASKS:
                task=TASKS.pop(ident)
                if task.workspace:task.workspace.folder.cleanup()
