"""Removal cost must follow affected records, while keeping shared support."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gtfs_validator.editor import dependency_findings
from gtfs_validator.editor_ops import consolidate,remove_routes,remove_services
from gtfs_validator.editor_store import Store,fields,load_archive
from test_validator import FILES,write_feed


class RouteRemovalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def store(self,extra):
        source=self.root/'original.zip';write_feed(source,extra=extra)
        database=self.root/'stage.sqlite';load_archive(source,database);store=Store(database)
        self.addCleanup(store.close);store.operation='remove'
        return store

    def rows(self,store,name):return [fields(row) for row in store.rows(name)]

    def test_four_trips_at_shared_hubs_do_not_read_all_other_calls_or_shape_points(self):
        trips=FILES['trips.txt']+''.join(f'small,WKD,target{i},Terminus,0,shape19,1,1\n' for i in range(4))
        calls=FILES['stop_times.txt'].splitlines()[0]+'\n'
        calls+=''.join(f't1,25:00:00,25:00:00,10017,{i+1},0,0,1\n' for i in range(20000))
        calls+=''.join(f'target{i},25:00:00,25:00:00,10017,{j+1},0,0,1\n' for i in range(4) for j in range(2))
        store=self.store({'routes.txt':FILES['routes.txt']+'small,OCT,777,Small route,3,DA291C,FFFFFF\n',
                          'trips.txt':trips,'stop_times.txt':calls})
        before={name:self.rows(store,name) for name in ('stops.txt','shapes.txt','calendar.txt','calendar_dates.txt')}
        original_rows=store.rows;events=[];notices=[]
        def bounded(name,where='',args=()):
            if name=='stop_times.txt':self.assertTrue(where,'Removal scanned all stop times')
            if name=='shapes.txt':self.fail('Shared geometry must be checked by existence, not loaded')
            return original_rows(name,where,args)
        with patch.object(store,'rows',side_effect=bounded):
            remove_routes(store,{'route_ids':['small']},notices,progress=events.append)
        self.assertEqual({'routes.txt':1,'trips.txt':4,'stop_times.txt':8},notices[0]['removed'])
        self.assertEqual(20000,store.count('stop_times.txt'))
        self.assertEqual({'t1'},store.distinct('trips.txt','trip_id'))
        for name,rows in before.items():self.assertEqual(rows,self.rows(store,name),name)
        ledger=list(store.db.execute('SELECT file,before,after FROM _changes'))
        self.assertEqual(13,len(ledger));self.assertTrue(all(row['after'] is None for row in ledger))
        self.assertTrue(any('4 trips and 8 stop-time rows' in event for event in events))
        self.assertTrue(events[-1].startswith('Checking the remaining references'))
        self.assertFalse(dependency_findings(store))

    def test_exclusive_support_is_pruned_but_shared_parent_and_unrelated_unused_rows_remain(self):
        store=self.store({'routes.txt':FILES['routes.txt']+'keep,OCT,888,Keep,3,DA291C,FFFFFF\n',
            'trips.txt':FILES['trips.txt']+'keep,SAT,t2,Other,0,other,1,1\n',
            'calendar_dates.txt':FILES['calendar_dates.txt']+'SAT,20261010,1\nUNUSED,20261011,1\n',
            'stop_times.txt':FILES['stop_times.txt']+'t2,10:00:00,10:00:00,10014,1,0,0,1\nt2,10:15:00,10:15:00,20000,2,0,0,1\n',
            'stops.txt':FILES['stops.txt'].replace('0,,0','0,parent,0')+'parent,Station,45.4,-75.6,1,,0\nunused,Unused,45.4,-75.6,0,,0\n',
            'shapes.txt':FILES['shapes.txt']+FILES['shapes.txt'].split('\n',1)[1].replace('shape19','other')+
                         'unused,45.4,-75.6,1\n'})
        notices=[];remove_routes(store,{'route_ids':['r19']},notices)
        self.assertEqual({'10014','20000','parent','unused'},store.distinct('stops.txt','stop_id'))
        self.assertEqual({'other','unused'},store.distinct('shapes.txt','shape_id'))
        self.assertEqual({'SAT','UNUSED'},store.ids('service'))
        self.assertFalse(dependency_findings(store))

    def test_multiple_reference_matches_delete_and_log_a_row_only_once(self):
        store=self.store({'routes.txt':FILES['routes.txt']+'keep,OCT,888,Keep,3,DA291C,FFFFFF\n',
            'trips.txt':FILES['trips.txt']+'keep,WKD,t2,Other,0,shape19,1,1\n',
            'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,'),
            'transfers.txt':'from_stop_id,to_stop_id,from_route_id,to_route_id,from_trip_id,to_trip_id,transfer_type\n'
                            '10017,20000,r19,r19,t1,t1,0\n10017,20000,keep,keep,t2,t2,0\n'})
        notices=[];remove_routes(store,{'route_ids':['r19']},notices)
        self.assertEqual(1,notices[0]['removed']['transfers.txt'])
        ledger=list(store.db.execute("SELECT before FROM _changes WHERE file='transfers.txt'"))
        self.assertEqual(1,len(ledger));self.assertEqual('t1',json.loads(ledger[0]['before'])['from_trip_id'])
        self.assertEqual('keep',self.rows(store,'transfers.txt')[0]['from_route_id'])
        self.assertFalse(dependency_findings(store))

    def test_translation_ids_use_their_table_namespace_including_secondary_ids(self):
        store=self.store({'routes.txt':FILES['routes.txt']+'keep,OCT,888,Keep,3,DA291C,FFFFFF\n',
            'trips.txt':FILES['trips.txt']+'keep,WKD,t2,Other,0,shape19,1,1\n',
            'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,'),
            'stops.txt':FILES['stops.txt']+'r19,Same text different namespace,45.4,-75.6,0,,0\n',
            'translations.txt':'table_name,field_name,language,translation,record_id,record_sub_id,field_value\n'
                'routes,route_long_name,fr,Removed route,r19,,\n'
                'stops,stop_name,fr,Keep stop,r19,,\n'
                'stop_times,stop_headsign,fr,Removed trip,t1,1,\n'
                'stop_times,stop_headsign,fr,Keep trip,t2,1,\n'
                'fare_rules,contains_id,fr,Removed route secondary,F,r19,\n'
                'transfers,transfer_type,fr,Keep stop secondary,10017,r19,\n',
            'fare_attributes.txt':'fare_id,price,currency_type,payment_method,transfers\nF,1,CAD,0,0\n'})
        remove_routes(store,{'route_ids':['r19']},[])
        self.assertEqual({'Keep stop','Keep trip','Keep stop secondary'},
                         {row['translation'] for row in self.rows(store,'translations.txt')})
        self.assertIn('r19',store.ids('stop'))
        self.assertFalse(dependency_findings(store))

    def test_removing_a_service_keeps_other_schedules_on_the_same_route(self):
        store=self.store({'trips.txt':FILES['trips.txt']+FILES['trips.txt'].split('\n',1)[1].replace('WKD,t1,','SAT,t2,'),
            'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,'),
            'calendar_dates.txt':FILES['calendar_dates.txt']+'SAT,20261010,1\n'})
        notices=[];events=[];remove_services(store,{'service_ids':['WKD']},notices,progress=events.append)
        self.assertEqual({'r19'},store.ids('route'));self.assertEqual({'t2'},store.ids('trip'))
        self.assertEqual({'SAT'},store.ids('service'));self.assertEqual(2,store.count('stop_times.txt'))
        self.assertEqual([{'route_id':'r19','remaining_trips':1}],notices[-1]['retained_routes'])
        self.assertTrue(events);self.assertFalse(dependency_findings(store))

    def test_field_tuple_stream_preserves_values_order_and_other_cursor_records(self):
        store=self.store({})
        row=next(store.rows('routes.txt'));store.update('routes.txt',row,{'route_long_name':'Métro, "Test"\nsecond line','extension':'001'})
        expected=[tuple(row[col] for col in store.columns('routes.txt')) for row in store.rows('routes.txt')]
        tuples=store.values('routes.txt');self.assertEqual(expected[0],next(tuples))
        self.assertEqual('r19',next(store.rows('routes.txt'))['route_id'])
        tuples.close();self.assertEqual(expected,list(store.values('routes.txt')))
        self.assertEqual([],list(store.values('absent.txt')))

    def test_consolidation_looks_up_only_matching_route_references(self):
        store=self.store({'routes.txt':FILES['routes.txt']+'duplicate,OCT,19,Duplicate route,3,000000,FFFFFF\n',
            'trips.txt':FILES['trips.txt']+FILES['trips.txt'].split('\n',1)[1].replace('r19,','duplicate,').replace('t1,','t2,'),
            'stop_times.txt':FILES['stop_times.txt']+FILES['stop_times.txt'].split('\n',1)[1].replace('t1,','t2,')})
        before=self.rows(store,'stop_times.txt');original=store.rows
        def bounded(name,where='',args=()):
            self.assertTrue(where,'Consolidation loaded an entire table')
            return original(name,where,args)
        with patch.object(store,'rows',side_effect=bounded):consolidate(store,{'mapping':{'duplicate':'r19'}},[])
        self.assertEqual({'r19'},store.ids('route'));self.assertEqual({'t1','t2'},store.ids('trip'))
        self.assertEqual({'r19'},store.distinct('trips.txt','route_id'))
        self.assertEqual(before,self.rows(store,'stop_times.txt'))
        self.assertFalse(dependency_findings(store))


if __name__=='__main__':unittest.main()
