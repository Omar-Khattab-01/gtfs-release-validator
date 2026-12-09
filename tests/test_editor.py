import csv
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

from gtfs_validator.editor import EditorWorkspace,output_directory
from gtfs_validator.editor_store import Store,EditConflict,fields
from gtfs_validator.editor_ops import services
from test_validator import FILES,write_feed


def op(kind,**values):return {'id':kind,'type':kind,**values}
def calendar(action='remove',dates=('2026-10-13',),**values):return op('calendar',action=action,service_ids=['WKD'],dates={'mode':'dates','dates':list(dates)},**values)


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.dest=self.root/'destination.zip';self.source=self.root/'source.zip'
        write_feed(self.dest)
    def workspace(self,source=False):
        editor=EditorWorkspace(self.dest,self.source if source else '')
        self.addCleanup(editor.folder.cleanup)
        return editor
    def rows(self,editor,name):
        store=editor.open_store()
        try:return [fields(row) for row in store.rows(name)]
        finally:store.close()
    def two_routes(self,**extra):
        write_feed(self.dest,extra={'routes.txt':FILES['routes.txt']+'r20,OCT,20,Other route,3,0072CE,FFFFFF\n',
                 'trips.txt':FILES['trips.txt']+'r20,WKD,t2,Other,1,shape19,1,1\n',
                 'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,'),**extra})

    def test_route_scoped_calendar_isolates_shared_service_and_undo_replays_original(self):
        self.two_routes();before=self.dest.read_bytes();editor=self.workspace()
        report=editor.preview([calendar(route_ids=['r19'])])
        self.assertTrue(report['ready'],report['errors'])
        trips={row['trip_id']:row for row in self.rows(editor,'trips.txt')}
        self.assertEqual('WKD',trips['t2']['service_id']);self.assertNotEqual('WKD',trips['t1']['service_id'])
        result=editor.calendar(['2026-10-13'])
        self.assertEqual(2,result['before'][0]['trip_count']);self.assertEqual(1,result['after'][0]['trip_count'])
        self.assertEqual(['r20'],[row['route_id'] for row in result['after'][0]['routes']])
        self.assertEqual(FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,'),zipfile.ZipFile(editor.root/'preview.zip').read('stop_times.txt').decode())
        editor.preview([])
        self.assertEqual('WKD',self.rows(editor,'trips.txt')[0]['service_id']);self.assertEqual(before,self.dest.read_bytes())

    def test_delete_exception_restores_weekly_service_but_remove_service_does_not(self):
        editor=self.workspace()
        report=editor.preview([calendar('delete_exception',['2026-10-12'])]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(1,editor.calendar(['2026-10-12'])['after'][0]['trip_count'])
        editor.preview([calendar('remove',['2026-10-12'])])
        self.assertEqual(0,editor.calendar(['2026-10-12'])['after'][0]['trip_count'])

    def test_route_removal_preserves_shared_and_preexisting_unused_dependencies(self):
        self.two_routes(**{'stops.txt':FILES['stops.txt']+'unused,UNUSED,45.4,-75.6,0,,0\n',
            'shapes.txt':FILES['shapes.txt']+'unused-shape,45.4,-75.6,1\n',
            'frequencies.txt':'trip_id,start_time,end_time,headway_secs\nt1,25:00:00,26:00:00,600\nt2,25:00:00,26:00:00,600\n',
            'transfers.txt':'from_stop_id,to_stop_id,from_route_id,to_route_id,transfer_type\n10017,20000,r19,r20,0\n',
            'custom.txt':'route_id,notes\nr19,Retain this unknown extension\n'})
        editor=self.workspace();report=editor.preview([op('remove_routes',route_ids=['r19'])])
        self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(['t2'],[row['trip_id'] for row in self.rows(editor,'trips.txt')])
        self.assertEqual(['t2'],[row['trip_id'] for row in self.rows(editor,'frequencies.txt')])
        self.assertEqual([],self.rows(editor,'transfers.txt'))
        self.assertIn('unused',{row['stop_id'] for row in self.rows(editor,'stops.txt')})
        self.assertEqual({'shape19','unused-shape'},{row['shape_id'] for row in self.rows(editor,'shapes.txt')})
        retained=next(item['retained_support'] for item in report['notices'] if item['kind']=='route_removal')
        self.assertIn({'namespace':'shape','id':'shape19'},retained)
        self.assertIn('custom.txt',[item['file'] for item in report['limitations']])
        with zipfile.ZipFile(self.dest) as before,zipfile.ZipFile(editor.root/'preview.zip') as after:self.assertEqual(before.read('custom.txt'),after.read('custom.txt'))

    def test_consolidation_preserves_parallel_trips_times_calendars_and_optional_references(self):
        self.two_routes(**{'trips.txt':FILES['trips.txt']+'r20,SPECIAL,t2,Other,1,shape19,1,1\n',
            'calendar_dates.txt':FILES['calendar_dates.txt']+'SPECIAL,20261018,1\n',
            'transfers.txt':'from_stop_id,to_stop_id,from_route_id,to_route_id,transfer_type\n10017,20000,r19,r20,0\n',
            'translations.txt':'table_name,field_name,language,translation,record_id\nroutes,route_long_name,fr,Autre,r19\n'})
        editor=self.workspace();report=editor.preview([op('consolidate_routes',mapping={'r19':'r20'})])
        self.assertTrue(report['ready'],report['errors'])
        trips=self.rows(editor,'trips.txt');self.assertEqual(['t1','t2'],[row['trip_id'] for row in trips]);self.assertEqual(['WKD','SPECIAL'],[row['service_id'] for row in trips]);self.assertTrue(all(row['route_id']=='r20' for row in trips))
        self.assertEqual('r20',self.rows(editor,'transfers.txt')[0]['from_route_id'])
        self.assertEqual('r20',self.rows(editor,'translations.txt')[0]['record_id'])
        with zipfile.ZipFile(self.dest) as before,zipfile.ZipFile(editor.root/'preview.zip') as after:
            for name in ('stop_times.txt','calendar.txt','calendar_dates.txt','shapes.txt'):self.assertEqual(before.read(name),after.read(name))

    def import_op(self,**values):
        return op('import',route_ids=['r99'],service_ids=['WKD'],dates={'mode':'dates','dates':['2026-10-13']},route_choices={'r99':{'mode':'separate'}},**values)
    def source_feed(self,**extra):
        write_feed(self.source,extra={'routes.txt':FILES['routes.txt'].replace('r19,','r99,').replace(',19,',',99,'),
            'trips.txt':FILES['trips.txt'].replace('r19,','r99,'),**extra})

    def test_import_reuses_identical_support_and_scopes_dates_without_other_routes(self):
        self.source_feed(**{'routes.txt':FILES['routes.txt'].replace('r19,','r99,').replace(',19,',',99,')+'unselected,OCT,98,Do not import,3,,\n',
            'trips.txt':FILES['trips.txt'].replace('r19,','r99,')+'unselected,WKD,do-not-import,Other,0,shape19,1,1\n',
            'frequencies.txt':'trip_id,start_time,end_time,headway_secs\nt1,25:00:00,26:00:00,600\n'})
        original_source=self.source.read_bytes();editor=self.workspace(True);report=editor.preview([self.import_op()])
        self.assertTrue(report['ready'],report['errors'])
        self.assertEqual({'r19','r99'},{row['route_id'] for row in self.rows(editor,'routes.txt')})
        self.assertEqual(2,len(self.rows(editor,'trips.txt')));self.assertEqual(3,len(self.rows(editor,'stops.txt')))
        imported=next(row for row in self.rows(editor,'trips.txt') if row['route_id']=='r99')
        self.assertNotEqual('t1',imported['trip_id']);self.assertNotEqual('WKD',imported['service_id'])
        self.assertNotIn(imported['service_id'],{row['service_id'] for row in self.rows(editor,'calendar.txt')})
        store=editor.open_store()
        try:
            active,_=services(store);self.assertEqual({'2026-10-13'},active[imported['service_id']])
            self.assertTrue(any(row['action']=='reused' and row['namespace']=='stop' for row in store.db.execute('SELECT * FROM _crosswalk')))
        finally:store.close()
        times=[row for row in self.rows(editor,'stop_times.txt') if row['trip_id']==imported['trip_id']]
        self.assertEqual(['25:00:00','25:15:00'],[row['departure_time'] for row in times])
        self.assertEqual(imported['trip_id'],self.rows(editor,'frequencies.txt')[0]['trip_id'])
        self.assertEqual(original_source,self.source.read_bytes())

    def test_collision_remaps_changed_stops_shapes_and_references(self):
        self.source_feed(**{'stops.txt':FILES['stops.txt'].replace('ST-LAURENT D','Different stop').replace('45.422','45.500'),
                            'shapes.txt':FILES['shapes.txt'].replace('45.421','45.500')})
        editor=self.workspace(True);report=editor.preview([self.import_op()]);self.assertTrue(report['ready'],report['errors'])
        imported=next(row for row in self.rows(editor,'trips.txt') if row['route_id']=='r99')
        self.assertNotEqual('shape19',imported['shape_id'])
        first=next(row for row in self.rows(editor,'stop_times.txt') if row['trip_id']==imported['trip_id'] and row['stop_sequence']=='1')
        self.assertNotEqual('10017',first['stop_id'])
        old=next(row for row in self.rows(editor,'stops.txt') if row['stop_id']=='10017');self.assertEqual('ST-LAURENT D',old['stop_name'])

    def test_calendar_dates_only_import_and_repeat_conflict_can_be_undone(self):
        self.source_feed(**{'calendar.txt':'service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n',
                            'calendar_dates.txt':'service_id,date,exception_type\nWKD,20261013,1\nWKD,20261014,1\n'})
        editor=self.workspace(True);first=self.import_op();report=editor.preview([first]);self.assertTrue(report['ready'],report['errors'])
        second={**first,'id':'repeat'};report=editor.preview([first,second]);self.assertFalse(report['ready']);self.assertIn('already staged',str(report['errors']))
        self.assertEqual(2,len(self.rows(editor,'trips.txt')))
        self.assertTrue(editor.preview([first])['ready'])

    def test_explicit_route_attachment_retains_destination_attributes(self):
        self.source_feed();editor=self.workspace(True);operation=self.import_op();operation['route_choices']={'r99':{'mode':'attach','target_id':'r19'}}
        report=editor.preview([operation]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(1,len(self.rows(editor,'routes.txt')));self.assertEqual({'r19'},{row['route_id'] for row in self.rows(editor,'trips.txt')})

    def test_outside_feed_dates_require_explicit_adjustment_and_output_revision(self):
        editor=self.workspace();change=calendar('add',['2026-11-02'])
        report=editor.preview([change]);self.assertFalse(report['ready']);self.assertIn('outside feed_info',str(report['errors']))
        report=editor.preview([change,op('feed_dates',start='2026-10-01',end='2026-11-30')]);self.assertTrue(report['ready'],report['errors'])
        with self.assertRaises(EditConflict):editor.generate('stale')
        with self.assertRaises(EditConflict):editor.generate(editor.revision,self.dest.name)
        artifact=editor.generate(editor.revision)
        with zipfile.ZipFile(artifact['path']) as archive:
            self.assertIsNone(archive.testzip());self.assertTrue(all(item.create_system==3 and item.external_attr>>16==(stat.S_IFREG|0o644) for item in archive.infolist()))
        self.assertEqual('passed',report['archive_verification']['extraction']['status'])
        self.assertEqual('unchanged',report['content_verification']['unlogged_rows'])

    def test_complete_change_report_contains_field_evidence_and_crosswalk(self):
        editor=self.workspace();editor.preview([calendar('add',['2026-10-12'])])
        report=json.loads(editor.report_file().read_text());self.assertEqual('2',report['changes'][0]['before']['exception_type']);self.assertEqual('1',report['changes'][0]['after']['exception_type'])
        self.assertTrue(editor.crosswalk_file().is_file())

    def test_station_parents_and_shared_shape_remain_after_removing_one_route(self):
        self.two_routes(**{'stops.txt':FILES['stops.txt'].replace('10017,ST-LAURENT D,45.422,-75.638,0,,0','10017,ST-LAURENT D,45.422,-75.638,0,station,0')+'station,Station,45.422,-75.638,1,,0\n',
            'pathways.txt':'pathway_id,from_stop_id,to_stop_id,pathway_mode,is_bidirectional\npath,station,10017,1,1\n'})
        editor=self.workspace();report=editor.preview([op('remove_routes',route_ids=['r19'])]);self.assertTrue(report['ready'],report['errors'])
        self.assertIn('station',{row['stop_id'] for row in self.rows(editor,'stops.txt')})
        self.assertEqual(1,len(self.rows(editor,'pathways.txt')))

    def test_range_weekdays_and_exclusions_change_only_requested_dates(self):
        editor=self.workspace();operation=calendar('add');operation['dates']={'mode':'range','start':'2026-10-10','end':'2026-10-18','weekdays':[5,6],'exclude':['2026-10-11']}
        report=editor.preview([operation]);self.assertTrue(report['ready'],report['errors'])
        dates=['2026-10-10','2026-10-11','2026-10-17','2026-10-18']
        self.assertEqual([1,0,1,1],[row['trip_count'] for row in editor.calendar(dates)['after']])

    def test_deleting_an_addition_on_a_dates_only_service_removes_operation(self):
        write_feed(self.dest,extra={'trips.txt':FILES['trips.txt'].replace('WKD','SPECIAL'),'calendar_dates.txt':'service_id,date,exception_type\nSPECIAL,20261018,1\nSPECIAL,20261025,1\n'})
        editor=self.workspace();operation=calendar('delete_exception',['2026-10-18']);operation['service_ids']=['SPECIAL']
        report=editor.preview([operation]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual([0,1],[row['trip_count'] for row in editor.calendar(['2026-10-18','2026-10-25'])['after']])

    def test_optional_networks_attributions_and_translations_are_mapped(self):
        self.source_feed(**{'networks.txt':'network_id,network_name\nN,Night network\n',
            'route_networks.txt':'route_id,network_id\nr99,N\n',
            'attributions.txt':'attribution_id,route_id,organization_name,is_producer\nA,r99,Transit source,1\n',
            'translations.txt':'table_name,field_name,language,translation,record_id\nroutes,route_long_name,fr,Parlement,r99\n'})
        editor=self.workspace(True);report=editor.preview([self.import_op()]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual('N',self.rows(editor,'networks.txt')[0]['network_id'])
        self.assertEqual('r99',self.rows(editor,'route_networks.txt')[0]['route_id'])
        self.assertEqual('r99',self.rows(editor,'attributions.txt')[0]['route_id'])
        self.assertEqual('r99',self.rows(editor,'translations.txt')[0]['record_id'])

    def test_potential_schedule_overlap_is_reported_without_removing_parallel_trips(self):
        self.source_feed();editor=self.workspace(True);operation=self.import_op();operation['route_choices']={'r99':{'mode':'attach','target_id':'r19'}}
        report=editor.preview([operation]);self.assertTrue(report['ready'],report['errors'])
        self.assertTrue(any(item['kind']=='potential_duplicate_schedule' for item in report['notices']))
        self.assertEqual(2,len(self.rows(editor,'trips.txt')))

    def test_incompatible_explicit_mapping_is_a_resolvable_staged_conflict(self):
        self.source_feed(**{'stops.txt':FILES['stops.txt'].replace('ST-LAURENT D','Another stop')})
        editor=self.workspace(True);operation=self.import_op(id_mappings={'stop':{'10017':'10017'}})
        report=editor.preview([operation]);self.assertFalse(report['ready']);self.assertIn('mapping conflicts',str(report['errors']))
        operation['id_mappings']={};self.assertTrue(editor.preview([operation])['ready'])

    def test_introduced_optional_duplicate_can_be_resolved_without_losing_consolidation(self):
        self.two_routes(**{'transfers.txt':'from_stop_id,to_stop_id,from_route_id,to_route_id,transfer_type\n10017,20000,r19,r20,0\n10017,20000,r20,r20,0\n'})
        editor=self.workspace();change=op('consolidate_routes',mapping={'r19':'r20'});report=editor.preview([change])
        self.assertFalse(report['ready']);self.assertIn('duplicate',str(report['errors']))
        fix=op('resolve_record',file='transfers.txt',row_id=2,action='delete')
        report=editor.preview([change,fix]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(2,len(self.rows(editor,'trips.txt')))

    def test_existing_duplicate_exceptions_can_be_resolved_by_exact_record(self):
        write_feed(self.dest,extra={'calendar_dates.txt':FILES['calendar_dates.txt']+'WKD,20261012,1\n'})
        editor=self.workspace();self.assertFalse(editor.preview([])['ready'])
        report=editor.preview([op('resolve_record',file='calendar_dates.txt',row_id=2,action='delete')]);self.assertTrue(report['ready'],report['errors'])

    def test_unrelated_unknown_columns_encoding_and_line_endings_are_preserved(self):
        header=FILES['routes.txt'].splitlines()[0]+',custom_note\r\n';row=FILES['routes.txt'].splitlines()[1]+',Keep r19 literally in this note\r\n'
        self.two_routes(**{'routes.txt':header+row+'r20,OCT,20,Other,3,0072CE,FFFFFF,Another note\r\n'})
        editor=self.workspace();report=editor.preview([op('consolidate_routes',mapping={'r19':'r20'})]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual('Another note',self.rows(editor,'routes.txt')[0]['custom_note'])
        with zipfile.ZipFile(editor.root/'preview.zip') as archive:self.assertIn(b'\r\n',archive.read('routes.txt'))

    def test_output_cannot_use_a_path_or_header_control_characters(self):
        editor=self.workspace();editor.preview([])
        for name in ('../overwrite.zip','C:\\bad.zip','bad\r\nInjected.zip','bad".zip'):
            with self.subTest(name=name),self.assertRaises(EditConflict):editor.generate(editor.revision,name)

    def test_all_dates_can_reuse_an_identical_service_and_trip_graph_after_explicit_attachment(self):
        self.source_feed();editor=self.workspace(True);operation=self.import_op();operation['dates']={'mode':'all'};operation['route_choices']={'r99':{'mode':'attach','target_id':'r19'}}
        report=editor.preview([operation]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(1,len(self.rows(editor,'trips.txt')))
        self.assertGreater(report['record_actions'].get('reused',0),0)

    def test_route_removal_prunes_only_exclusive_support_and_keeps_shared_station_parent(self):
        self.two_routes(**{'trips.txt':FILES['trips.txt']+'r20,WKD,t2,Other,1,other-shape,1,1\n',
            'stop_times.txt':FILES['stop_times.txt']+'t2,10:00:00,10:00:00,10014,1,0,0,1\nt2,10:15:00,10:15:00,20000,2,0,0,1\n',
            'stops.txt':FILES['stops.txt'].replace('0,,0','0,station,0')+'station,Station,45.422,-75.638,1,,0\n',
            'shapes.txt':FILES['shapes.txt']+FILES['shapes.txt'].split('\n',1)[1].replace('shape19','other-shape')})
        editor=self.workspace();report=editor.preview([op('remove_routes',route_ids=['r19'])]);self.assertTrue(report['ready'],report['errors'])
        stops={row['stop_id'] for row in self.rows(editor,'stops.txt')};self.assertNotIn('10017',stops);self.assertIn('station',stops)
        self.assertEqual({'other-shape'},{row['shape_id'] for row in self.rows(editor,'shapes.txt')})

    def test_two_conflicting_staged_calendar_actions_resolve_in_explicit_order_without_duplicate_exceptions(self):
        editor=self.workspace();add=calendar('add',['2026-10-12']);remove={**calendar('remove',['2026-10-12']),'id':'remove-after-add'}
        report=editor.preview([add,remove]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(0,editor.calendar(['2026-10-12'])['after'][0]['trip_count']);self.assertEqual(1,len(self.rows(editor,'calendar_dates.txt')))
        self.assertEqual(2,len(editor.changes()['rows']))
        self.assertTrue(any(item['kind']=='overlapping_calendar_edits' for item in report['notices']))

    def test_unknown_reference_columns_are_preserved_and_disclosed(self):
        write_feed(self.dest,extra={'trips.txt':FILES['trips.txt'].splitlines()[0]+',custom_route_id\n'+FILES['trips.txt'].splitlines()[1]+',r19\n'})
        editor=self.workspace();report=editor.preview([]);self.assertTrue(report['ready'],report['errors'])
        self.assertTrue(any(item.get('field')=='custom_route_id' for item in report['limitations']))

    def test_overlapping_selected_source_schedules_are_reported(self):
        self.source_feed(**{'trips.txt':FILES['trips.txt'].replace('r19,','r99,')+FILES['trips.txt'].split('\n',1)[1].replace('r19,','r99,').replace('t1,','t2,'),
            'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,')})
        editor=self.workspace(True);report=editor.preview([self.import_op()]);self.assertTrue(report['ready'],report['errors'])
        self.assertTrue(any(item['kind']=='overlapping_schedule_count' for item in report['notices']))

    def test_published_output_survives_closing_the_edit_workspace(self):
        editor=self.workspace();editor.preview([]);artifact=editor.generate(editor.revision)
        editor.folder.cleanup();self.assertTrue(Path(artifact['path']).is_file())

    def omit_fixture_member(self,path,name):
        with zipfile.ZipFile(path) as archive:items=[(info,archive.read(info)) for info in archive.infolist() if info.filename!=name]
        with zipfile.ZipFile(path,'w') as archive:
            for info,content in items:archive.writestr(info,content)

    def test_dates_only_source_without_a_calendar_member_is_imported(self):
        self.source_feed(**{'calendar_dates.txt':'service_id,date,exception_type\nWKD,20261013,1\nWKD,20261014,1\n'})
        self.omit_fixture_member(self.source,'calendar.txt')
        editor=self.workspace(True);report=editor.preview([self.import_op()]);self.assertTrue(report['ready'],report['errors'])
        imported=next(row for row in self.rows(editor,'trips.txt') if row['route_id']=='r99')
        store=editor.open_store()
        try:self.assertEqual({'2026-10-13'},services(store)[0][imported['service_id']])
        finally:store.close()

    def test_deleting_last_dates_only_addition_keeps_a_valid_inactive_service_definition(self):
        write_feed(self.dest,extra={'calendar_dates.txt':'service_id,date,exception_type\nWKD,20261013,1\n'})
        self.omit_fixture_member(self.dest,'calendar.txt');editor=self.workspace()
        report=editor.preview([calendar('delete_exception',['2026-10-13'])]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(0,editor.calendar(['2026-10-13'])['after'][0]['trip_count'])
        self.assertEqual('WKD',self.rows(editor,'trips.txt')[0]['service_id']);self.assertEqual('0',self.rows(editor,'calendar.txt')[0]['monday'])

    def test_block_id_collision_does_not_join_different_operating_graphs(self):
        trips=FILES['trips.txt'].replace('bikes_allowed','bikes_allowed,block_id').replace('shape19,1,1','shape19,1,1,BLOCK')
        write_feed(self.dest,extra={'trips.txt':trips})
        self.source_feed(**{'trips.txt':trips.replace('r19,','r99,')})
        editor=self.workspace(True);report=editor.preview([self.import_op()]);self.assertTrue(report['ready'],report['errors'])
        imported=next(row for row in self.rows(editor,'trips.txt') if row['route_id']=='r99')
        self.assertNotEqual('BLOCK',imported['block_id']);self.assertEqual('BLOCK',self.rows(editor,'trips.txt')[0]['block_id'])

    def test_global_source_attribution_is_scoped_to_imported_routes(self):
        self.source_feed(**{'attributions.txt':'attribution_id,organization_name,is_producer\nsource-credit,Source organization,1\n'})
        editor=self.workspace(True);report=editor.preview([self.import_op()]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual('r99',self.rows(editor,'attributions.txt')[0]['route_id'])

    def test_explicit_optional_exclusion_resolves_a_wildcard_fare_conflict(self):
        self.source_feed(**{'fare_leg_rules.txt':'leg_group_id,network_id,fare_product_id\n,,fare-product\n'})
        editor=self.workspace(True);operation=self.import_op();report=editor.preview([operation]);self.assertFalse(report['ready']);self.assertIn('wildcard',str(report['errors']).lower())
        operation['exclude_optional_rows']={'fare_leg_rules.txt':[2]}
        report=editor.preview([operation]);self.assertTrue(report['ready'],report['errors'])
        self.assertTrue(any(item['kind']=='explicit_optional_exclusion' for item in report['notices']))

    def test_import_controls_reject_conflicting_route_choices_and_invalid_optional_exclusions(self):
        self.source_feed();editor=self.workspace(True)
        cases=[
            {'route_choices':{'r99':{'mode':'attach','target_id':'r19'}},'id_mappings':{'route':{'r99':'different'}}},
            {'id_mappings':{'route':{'r99':'r19'}}},
            {'id_mappings':{'unknown':{}}},
            {'id_mappings':{'stop':{'10017':{'id':'10017','reuse_existing':'yes'}}}},
            {'exclude_optional_rows':{'trips.txt':[2]}},
            {'exclude_optional_rows':{'transfers.txt':[999]}},
        ]
        for controls in cases:
            with self.subTest(controls=controls):
                operation={**self.import_op(),**controls};report=editor.preview([operation])
                self.assertFalse(report['ready']);self.assertEqual(1,len(self.rows(editor,'trips.txt')))
        self.assertTrue(editor.preview([self.import_op()])['ready'])

    def test_new_unnamed_source_agency_gets_an_explicit_id_without_changing_destination(self):
        self.source_feed(**{'agency.txt':'agency_name,agency_url,agency_timezone\nSecond agency,https://example.org,America/Toronto\n',
            'routes.txt':FILES['routes.txt'].replace('r19,','r99,').replace(',19,',',99,').replace(',OCT,',',,')})
        editor=self.workspace(True);report=editor.preview([self.import_op()]);self.assertTrue(report['ready'],report['errors'])
        agencies=self.rows(editor,'agency.txt');self.assertEqual(2,len(agencies))
        new_agency=next(row for row in agencies if row['agency_name']=='Second agency')
        self.assertTrue(new_agency['agency_id']);self.assertNotEqual('OCT',new_agency['agency_id'])
        routes={row['route_id']:row for row in self.rows(editor,'routes.txt')}
        self.assertEqual('OCT',routes['r19']['agency_id']);self.assertEqual(new_agency['agency_id'],routes['r99']['agency_id'])

    def mixed_services(self,**extra):
        self.two_routes(**{'trips.txt':FILES['trips.txt']+'r19,SPECIAL,t3,Extra,0,shape19,1,1\nr20,SPECIAL,t2,Other,1,shape19,1,1\n',
            'stop_times.txt':FILES['stop_times.txt']+''.join(FILES['stop_times.txt'].split('\n',1)[1].replace('t1,',tid+',') for tid in ('t2','t3')),
            'calendar_dates.txt':FILES['calendar_dates.txt']+'SPECIAL,20261018,1\nSPECIAL,20261025,1\n',**extra})

    def test_remove_service_deletes_its_trips_and_empty_routes_but_keeps_shared_routes_and_support(self):
        self.mixed_services(**{'frequencies.txt':'trip_id,start_time,end_time,headway_secs\nt2,25:00:00,26:00:00,600\n',
            'transfers.txt':'from_stop_id,to_stop_id,from_trip_id,to_trip_id,transfer_type\n10017,20000,t2,t1,0\n',
            'custom.txt':'service_id,note\nSPECIAL,Keep unknown file intact\n'})
        original=self.dest.read_bytes();editor=self.workspace()
        report=editor.preview([op('remove_services',service_ids=['SPECIAL'])]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(['t1'],[row['trip_id'] for row in self.rows(editor,'trips.txt')])
        self.assertEqual(['r19'],[row['route_id'] for row in self.rows(editor,'routes.txt')])
        self.assertEqual({'WKD'},{row['service_id'] for row in self.rows(editor,'calendar_dates.txt')})
        self.assertEqual([],self.rows(editor,'frequencies.txt'));self.assertEqual([],self.rows(editor,'transfers.txt'))
        self.assertEqual(3,len(self.rows(editor,'stops.txt')));self.assertEqual(2,len(self.rows(editor,'shapes.txt')))
        notice=next(item for item in report['notices'] if item['kind']=='service_removal')
        self.assertEqual(2,notice['removed_trip_count']);self.assertEqual(['r20'],notice['removed_route_ids'])
        self.assertEqual([{'route_id':'r19','remaining_trips':1}],notice['retained_routes'])
        with zipfile.ZipFile(editor.root/'preview.zip') as archive:self.assertEqual(b'service_id,note\nSPECIAL,Keep unknown file intact\n',archive.read('custom.txt'))
        self.assertEqual(original,self.dest.read_bytes());self.assertTrue(editor.preview([])['ready'])
        self.assertEqual(3,len(self.rows(editor,'trips.txt')))

    def test_service_deletion_keeps_a_fare_timeframe_group_with_surviving_definitions(self):
        self.mixed_services(**{'timeframes.txt':'timeframe_group_id,start_time,end_time,service_id\nG,00:00:00,12:00:00,WKD\nG,12:00:00,24:00:00,SPECIAL\n',
            'fare_products.txt':'fare_product_id,fare_product_name,amount,currency\nF,Fare,3.00,CAD\n',
            'fare_leg_rules.txt':'from_timeframe_group_id,fare_product_id\nG,F\n'})
        editor=self.workspace();report=editor.preview([op('remove_services',service_ids=['WKD'])]);self.assertTrue(report['ready'],report['errors'])
        self.assertEqual(['SPECIAL'],[row['service_id'] for row in self.rows(editor,'timeframes.txt')])
        self.assertEqual('G',self.rows(editor,'fare_leg_rules.txt')[0]['from_timeframe_group_id'])

    def test_calendar_exposes_daily_service_routes_counts_and_exceptions_and_all_available_schedules(self):
        self.mixed_services();editor=self.workspace();editor.preview([])
        result=editor.calendar(['2026-10-12','2026-10-13','2026-10-18'])
        self.assertEqual([],result['after'][0]['services']);self.assertEqual('2',result['after'][0]['exceptions'][0]['exception_type'])
        self.assertEqual('WKD',result['after'][1]['services'][0]['service_id']);self.assertEqual(1,result['after'][1]['services'][0]['trip_count'])
        self.assertEqual('DA291C',result['after'][1]['services'][0]['routes'][0]['route_color'])
        special=result['after'][2]['services'][0];self.assertEqual('SPECIAL',special['service_id']);self.assertEqual(2,special['trip_count']);self.assertEqual(2,len(special['routes']))
        store=editor.open_store()
        try:
            from gtfs_validator.editor_ops import catalog
            available=catalog(store)['services'];self.assertEqual({'WKD','SPECIAL'},{service['service_id'] for service in available})
            self.assertTrue(all(service['defined'] for service in available))
        finally:store.close()

    def test_whole_service_day_replacement_preserves_other_dates_and_trip_records(self):
        self.mixed_services();editor=self.workspace();original_trips=self.rows(editor,'trips.txt')
        change=op('calendar',service_ids=['SPECIAL'],action='add',dates={'mode':'dates','dates':['2026-10-13']});change['id']='add-special'
        report=editor.preview([calendar('remove',['2026-10-13']),change]);self.assertTrue(report['ready'],report['errors'])
        days=editor.calendar(['2026-10-13','2026-10-14','2026-10-18'])['after']
        self.assertEqual([['SPECIAL'],['WKD'],['SPECIAL']],[row['active_service_ids'] for row in days])
        self.assertEqual([2,1,2],[row['trip_count'] for row in days]);self.assertEqual(original_trips,self.rows(editor,'trips.txt'))

    def test_generation_reports_real_hash_and_copy_bytes_and_preserves_archive_checks(self):
        import base64,random
        payload=base64.b64encode(random.Random(42).randbytes(3*1024*1024)).decode('ascii')
        write_feed(self.dest,extra={'custom.txt':'unrelated content\n'+payload})
        original=self.dest.read_bytes();editor=self.workspace();report=editor.preview([calendar()]);events=[]
        artifact=editor.generate(editor.revision,progress=lambda *values:events.append(values))
        stages=[stage for stage,_,_ in events]
        for stage in ('Checking that original exports are unchanged','Checking the verified preview','Copying the verified ZIP','Verifying the completed ZIP','Verified ZIP ready'):self.assertIn(stage,stages)
        for stage in ('Copying the verified ZIP','Verifying the completed ZIP'):
            measured=[(done,total) for phase,done,total in events if phase==stage]
            self.assertGreater(len(measured),2);self.assertEqual(0,measured[0][0])
            self.assertEqual(Path(artifact['path']).stat().st_size,measured[-1][0]);self.assertEqual(measured[-1][1],measured[-1][0])
            self.assertEqual(sorted(done for done,_ in measured),[done for done,_ in measured])
        self.assertEqual(original,self.dest.read_bytes());self.assertEqual('passed',report['archive_verification']['integrity'])
        with zipfile.ZipFile(artifact['path']) as archive:
            self.assertIsNone(archive.testzip());self.assertTrue(all(info.create_system==3 and info.external_attr>>16==(stat.S_IFREG|0o644) for info in archive.infolist()))

    def test_default_and_custom_filenames_with_optional_extensions_can_be_reused(self):
        editor=self.workspace();editor.preview([calendar()]);first=editor.generate(editor.revision)
        for value,expected in [('Corrected export','Corrected export.zip'),('with_under_scores.zip','with_under_scores.zip'),(' Schedule (Dec 09) 2.ZIP ','Schedule (Dec 09) 2.ZIP'),('long_'+'a'*155,'long_'+'a'*155+'.zip')]:
            with self.subTest(value=value):
                artifact=editor.generate(editor.revision,value);self.assertEqual(expected,artifact['filename']);self.assertTrue(Path(artifact['path']).is_file())
                self.assertEqual(first['sha256'],artifact['sha256'])
        again=editor.generate(editor.revision);self.assertEqual(first,again)
        again=editor.generate(editor.revision,'Corrected export.zip');self.assertEqual('Corrected export.zip',again['filename'])
        self.assertTrue(editor.report['ready']);self.assertEqual([calendar()],editor.operations)

    def test_invalid_or_conflicting_output_names_keep_the_last_verified_result(self):
        editor=self.workspace();editor.preview([calendar()]);previous=editor.generate(editor.revision,'good.zip')
        for name in ('../bad.zip','bad/name','bad\\name','CON','NUL.zip','destination','x'*190,'bad\r\nInjected.zip'):
            with self.subTest(name=name),self.assertRaises(EditConflict):editor.generate(editor.revision,name)
            self.assertEqual(previous,editor.artifact);self.assertTrue(editor.report['ready'])
        conflict=output_directory(editor.id)/'taken.zip';conflict.write_bytes(b'Keep this different file')
        with self.assertRaisesRegex(EditConflict,'already uses'):editor.generate(editor.revision,'taken.zip')
        self.assertEqual(b'Keep this different file',conflict.read_bytes());self.assertEqual(previous,editor.artifact)
        self.assertEqual('recovered.zip',editor.generate(editor.revision,'recovered')['filename'])

    def test_copy_failure_removes_only_the_partial_output_and_allows_retry(self):
        from unittest.mock import patch
        editor=self.workspace();editor.preview([calendar()]);previous=editor.generate(editor.revision,'good.zip');original_open=Path.open
        class FullDisk:
            def __init__(self,stream):self.stream=stream
            def __enter__(self):return self
            def __exit__(self,*args):self.stream.close()
            def write(self,data):self.stream.write(data[:20]);raise OSError('Disk is full')
        def open_file(path,*args,**kwargs):
            stream=original_open(path,*args,**kwargs)
            return FullDisk(stream) if path.name=='disk-full.zip' and args and args[0]=='xb' else stream
        with patch.object(Path,'open',open_file),self.assertRaisesRegex(OSError,'Disk is full'):editor.generate(editor.revision,'disk-full.zip')
        self.assertFalse((output_directory(editor.id)/'disk-full.zip').exists());self.assertEqual(previous,editor.artifact)
        self.assertEqual('disk-full.zip',editor.generate(editor.revision,'disk-full.zip')['filename'])


if __name__=='__main__':unittest.main()
