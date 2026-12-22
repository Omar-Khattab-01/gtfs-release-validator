import csv
import hashlib
import io
import json
from pathlib import Path
import stat
import struct
import tempfile
import unittest
import zipfile

from gtfs_validator.editor import EditorWorkspace
from gtfs_validator.editor_store import EditConflict
from test_validator import FILES,write_feed


class Unseekable(io.BytesIO):
    def seek(self,*args):raise io.UnsupportedOperation('stream')


def compressed(path,name):
    with zipfile.ZipFile(path) as archive,open(path,'rb') as raw:
        info=archive.getinfo(name);raw.seek(info.header_offset);header=raw.read(30);n,e=struct.unpack_from('<HH',header,26);raw.seek(n+e,1)
        return raw.read(info.compress_size),raw_extra(path,info)


def raw_extra(path,info):
    with open(path,'rb') as raw:
        raw.seek(info.header_offset);header=raw.read(30);n,e=struct.unpack_from('<HH',header,26);raw.seek(n,1);return raw.read(e)


class EditorPreservationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name);self.path=self.root/'original.zip'

    def write(self,extra=None,*,descriptor=False,zip64=False,unix=False):
        files={**FILES,**(extra or {})};buffer=Unseekable() if descriptor else io.BytesIO()
        with zipfile.ZipFile(buffer,'w') as archive:
            archive.comment=b'Original archive comment\x00\xff'
            for index,(name,text) in enumerate(files.items()):
                info=zipfile.ZipInfo(name,(2026,10,16,10,12,14));info.create_system=3 if unix else 0
                info.external_attr=(stat.S_IFREG|0o666)<<16 if unix else 0x20;info.internal_attr=1
                info.extra=struct.pack('<HH',0xcafe,4)+b'keep';info.comment=('Original '+name).encode()
                info.compress_type=zipfile.ZIP_STORED if index%3==0 else zipfile.ZIP_DEFLATED
                with archive.open(info,'w',force_zip64=zip64 and name=='trips.txt') as stream:stream.write(text if isinstance(text,bytes) else text.encode('utf-8'))
        self.path.write_bytes(buffer.getvalue())

    def workspace(self,source=''):
        editor=EditorWorkspace(self.path,source);self.addCleanup(editor.folder.cleanup);return editor

    def metadata(self,output,changed):
        with zipfile.ZipFile(self.path) as before,zipfile.ZipFile(output) as after:
            self.assertIsNone(after.testzip());self.assertEqual(before.namelist(),after.namelist());self.assertEqual(before.comment,after.comment)
            for name in before.namelist():
                a,b=before.getinfo(name),after.getinfo(name)
                for attr in ('date_time','compress_type','create_system','create_version','extract_version','flag_bits','internal_attr','external_attr','comment','extra'):
                    self.assertEqual(getattr(a,attr),getattr(b,attr),(name,attr))
                if name not in changed:
                    self.assertEqual(before.read(name),after.read(name));self.assertEqual(compressed(self.path,name),compressed(output,name))
                elif not b.extra.startswith(b'\x01\x00'):
                    self.assertEqual(raw_extra(self.path,a),raw_extra(output,b))

    def test_route_removal_preserves_every_remaining_record_and_original_dos_packaging(self):
        trips=FILES['trips.txt']+'keep,WKD,t2,"Barrhaven Centre",0,shape19,1,1\r\n'
        calls=FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,')
        self.write({'routes.txt':FILES['routes.txt']+'keep,OCT,675,"Other route",3,000000,FFFFFF\r\n',
            'trips.txt':trips,'stop_times.txt':calls,'stops.txt':FILES['stops.txt'].replace('ST-LAURENT D','"ST-LAURENT D"')})
        before=self.path.read_bytes();editor=self.workspace();report=editor.preview([{'id':'remove','type':'remove_routes','route_ids':['r19']}]);self.assertTrue(report['ready'],report['errors'])
        output=editor.root/'preview.zip'
        with zipfile.ZipFile(self.path) as source,zipfile.ZipFile(output) as archive:
            expected={name:data for name,data in ((name,source.read(name)) for name in source.namelist())}
            expected['routes.txt']=expected['routes.txt'].replace(FILES['routes.txt'].splitlines(keepends=True)[1].encode(),b'')
            expected['trips.txt']=expected['trips.txt'].replace(FILES['trips.txt'].splitlines(keepends=True)[1].encode(),b'')
            expected['stop_times.txt']=expected['stop_times.txt'].replace(FILES['stop_times.txt'].split('\n',1)[1].encode(),b'')
            for name,data in expected.items():self.assertEqual(data,archive.read(name),name)
            self.assertTrue(all(archive.getinfo(name).create_system==0 and archive.getinfo(name).external_attr==0x20 for name in archive.namelist()))
            self.assertNotIn(b'\x01\x00',raw_extra(output,archive.getinfo('trips.txt')))
        self.metadata(output,{'routes.txt','trips.txt','stop_times.txt'});self.assertEqual(before,self.path.read_bytes())

    def test_consolidation_changes_only_route_id_fields_preserving_quotes_and_mixed_line_endings(self):
        trips='\ufeff'+FILES['trips.txt'].replace('Parliament','"Parliament"').replace('\n','\r\n')+'duplicate,WKD,t2,"Barrhaven ""Centre""\nNorth",0,shape19,1,1\r\n'
        self.write({'routes.txt':FILES['routes.txt']+'duplicate,OCT,19,"Duplicate",3,000000,FFFFFF\n','trips.txt':trips,
                    'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,')})
        editor=self.workspace();report=editor.preview([{'id':'join','type':'consolidate_routes','mapping':{'duplicate':'r19'}}]);self.assertTrue(report['ready'],report['errors'])
        with zipfile.ZipFile(editor.root/'preview.zip') as archive:
            self.assertEqual(trips.replace('duplicate,WKD,','r19,WKD,').encode('utf-8'),archive.read('trips.txt'))
        self.metadata(editor.root/'preview.zip',{'routes.txt','trips.txt'})

    def test_calendar_edits_keep_quoted_fields_descriptor_style_unix_modes_and_existing_zip64(self):
        self.write({'calendar_dates.txt':'service_id,date,exception_type\r\n"WKD","20261012","2"\r\n'},descriptor=True,zip64=True,unix=True)
        editor=self.workspace();report=editor.preview([{'id':'calendar','type':'calendar','action':'add','service_ids':['WKD'],'dates':{'mode':'dates','dates':['2026-10-12']}}]);self.assertTrue(report['ready'],report['errors'])
        output=editor.root/'preview.zip'
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(b'service_id,date,exception_type\r\n"WKD","20261012","1"\r\n',archive.read('calendar_dates.txt'))
            self.assertTrue(all(info.flag_bits&8 for info in archive.infolist()))
            self.assertTrue(all(info.external_attr>>16==(stat.S_IFREG|0o666) for info in archive.infolist()))
        self.metadata(output,{'calendar_dates.txt'})

    def test_updated_values_keep_quote_style_and_unmodified_field_tokens(self):
        stops=FILES['stops.txt'].replace('10017,ST-LAURENT D','10017,"Barrhaven Centre"').replace('\n','\r')
        self.write({'stops.txt':stops});editor=self.workspace()
        report=editor.preview([{'id':'name','type':'resolve_record','file':'stops.txt','row_id':2,'action':'update','fields':{'stop_name':'New name'}}]);self.assertTrue(report['ready'],report['errors'])
        with zipfile.ZipFile(editor.root/'preview.zip') as archive:self.assertEqual(stops.replace('"Barrhaven Centre"','"New name"').encode(),archive.read('stops.txt'))
        self.metadata(editor.root/'preview.zip',{'stops.txt'})

    def test_imported_rows_and_new_optional_file_preserve_destination_records_and_packaging_style(self):
        self.write({'trips.txt':FILES['trips.txt'].replace('Parliament','"Parliament"')});source=self.root/'source.zip'
        write_feed(source,extra={'routes.txt':FILES['routes.txt'].replace('r19,OCT,19,','r20,OCT,20,'),
            'trips.txt':FILES['trips.txt'].replace('r19,','r20,').replace('t1,','t2,'),
            'stop_times.txt':FILES['stop_times.txt'].replace('t1,','t2,'),
            'attributions.txt':'attribution_id,route_id,organization_name\nattr,r20,Source agency\n'})
        hashes=[hashlib.sha256(path.read_bytes()).hexdigest() for path in (self.path,source)];editor=self.workspace(source)
        report=editor.preview([{'id':'import','type':'import','route_ids':['r20'],'service_ids':['WKD'],'dates':{'mode':'all'},'route_choices':{'r20':{'mode':'separate'}}}]);self.assertTrue(report['ready'],report['errors'])
        with zipfile.ZipFile(self.path) as original,zipfile.ZipFile(editor.root/'preview.zip') as output:
            self.assertTrue(output.read('trips.txt').startswith(original.read('trips.txt')))
            self.assertEqual(original.read('stops.txt'),output.read('stops.txt'))
            for info in output.infolist():self.assertEqual(0,info.create_system);self.assertEqual(0x20,info.external_attr)
            self.assertIn('attributions.txt',output.namelist());self.assertIsNone(output.testzip())
        self.assertEqual(hashes,[hashlib.sha256(path.read_bytes()).hexdigest() for path in (self.path,source)])

    def test_existing_zip64_directory_and_preamble_are_preserved(self):
        self.write();data=self.path.read_bytes()
        with zipfile.ZipFile(self.path) as archive:
            directory=archive.start_dir;count=len(archive.infolist());comment=archive.comment
        end=len(data)-22-len(comment);size=end-directory
        extended=struct.pack('<4sQHHLLQQQQ',b'PK\x06\x06',44,45,45,0,0,count,count,size,directory)
        locator=struct.pack('<4sLQL',b'PK\x06\x07',0,end,1)
        footer=bytearray(data[end:]);struct.pack_into('<HHLL',footer,8,65535,65535,0xffffffff,0xffffffff)
        self.path.write_bytes(b'Original preamble'+data[:end]+extended+locator+footer)
        editor=self.workspace();report=editor.preview([{'id':'calendar','type':'calendar','action':'add','service_ids':['WKD'],'dates':{'mode':'dates','dates':['2026-10-12']}}])
        self.assertTrue(report['ready'],report['errors']);self.assertTrue(report['archive_verification']['packaging']['zip64']['end_records'])
        self.assertTrue((editor.root/'preview.zip').read_bytes().startswith(b'Original preamble'))
        self.metadata(editor.root/'preview.zip',{'calendar_dates.txt'})

    def test_geojson_edits_preserve_untouched_feature_literals_and_root_properties(self):
        first='{ "type" : "Feature", "id" : "first", "properties": {"name":"\\u00e9"}, "geometry": null }'
        second='{"type":"Feature","id":"second","properties":{"name":"Old"},"geometry":null}'
        data='{ "type": "FeatureCollection", "custom": "retain this spelling", "features" : [\n  '+first+',\n  '+second+'\n] }'
        self.write({'locations.geojson':data});editor=self.workspace()
        changed=json.loads(second);changed['properties']['name']='New'
        report=editor.preview([{'id':'feature','type':'resolve_record','file':'locations.geojson','row_id':2,'action':'update','fields':{'feature':json.dumps(changed,separators=(',',':'))}}])
        self.assertTrue(report['ready'],report['errors'])
        with zipfile.ZipFile(editor.root/'preview.zip') as output:
            expected=data.replace(second,json.dumps(changed,separators=(',',':')))
            self.assertEqual(expected.encode(),output.read('locations.geojson'))
        self.metadata(editor.root/'preview.zip',{'locations.geojson'})

    def test_appending_after_a_header_without_a_newline_reports_only_the_required_separator(self):
        self.write({'calendar_dates.txt':'service_id,date,exception_type'});editor=self.workspace()
        report=editor.preview([{'id':'calendar','type':'calendar','action':'add','service_ids':['WKD'],'dates':{'mode':'dates','dates':['2026-10-10']}}])
        self.assertTrue(report['ready'],report['errors'])
        evidence=next(item for item in report['archive_verification']['content_comparisons'] if item['file']=='calendar_dates.txt')
        self.assertEqual([1],evidence['record_separators_added_for_appended_rows'])
        with zipfile.ZipFile(editor.root/'preview.zip') as output:self.assertEqual(b'service_id,date,exception_type\nWKD,20261010,1\n',output.read('calendar_dates.txt'))

    def test_permission_metadata_tamper_is_rejected_even_when_content_is_unchanged(self):
        self.write();editor=self.workspace();editor.preview([]);altered=self.root/'altered.zip'
        with zipfile.ZipFile(editor.root/'preview.zip') as archive,zipfile.ZipFile(altered,'w') as output:
            output.comment=archive.comment
            for info in archive.infolist():
                if info.filename=='stops.txt':info.create_system=3;info.external_attr=(stat.S_IFREG|0o644)<<16
                output.writestr(info,archive.read(info))
        from gtfs_validator.editor_packaging import verify_packaging
        with self.assertRaisesRegex(EditConflict,'metadata changed'):verify_packaging(self.path,altered,set())

    def test_formatting_tamper_is_rejected_even_when_parsed_values_match(self):
        self.write({'stops.txt':FILES['stops.txt'].replace('ST-LAURENT D','"ST-LAURENT D"')});editor=self.workspace()
        editor.preview([{'id':'change','type':'resolve_record','file':'stops.txt','row_id':1,'action':'update','fields':{'stop_name':'A new name'}}])
        from gtfs_validator.editor_text import verify_csv
        altered=self.root/'altered.zip'
        with zipfile.ZipFile(editor.root/'preview.zip') as archive,zipfile.ZipFile(altered,'w') as output:
            for info in archive.infolist():output.writestr(info,archive.read(info).replace(b'"ST-LAURENT D"',b'ST-LAURENT D') if info.filename=='stops.txt' else archive.read(info))
        store=editor.open_store()
        try:
            with zipfile.ZipFile(self.path) as source,zipfile.ZipFile(altered) as output,self.assertRaisesRegex(EditConflict,'Untouched CSV record bytes changed'):verify_csv(store,source,output,'stops.txt')
        finally:store.close()


if __name__=='__main__':unittest.main()
