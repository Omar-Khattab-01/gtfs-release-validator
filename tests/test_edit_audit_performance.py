from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gtfs_validator.engine import validate_feed
from gtfs_validator.inspection import inspect_feed
from gtfs_validator.web import Job,_run_job
from test_validator import FILES,write_feed


def without_timestamps(value):
    if isinstance(value,dict):return {key:without_timestamps(item) for key,item in value.items() if key not in {'started_at','completed_at'}}
    if isinstance(value,list):return [without_timestamps(item) for item in value]
    return value


class EditAuditPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'source.zip'

    def test_streaming_inventory_matches_full_browse_inspection_and_log_attribution(self):
        write_feed(self.path,extra={'custom.txt':'id,value\n\n001,One\n002,Deux\n',
            'stops.txt':FILES['stops.txt'].replace('10017,ST-LAURENT D,45.422,-75.638,0,,0','10017,ST-LAURENT D,45.422,-75.638,0,parent,0')+'parent,Station,45.422,-75.638,1,,0\n',
            'error_warning.txt':'Warning: Station 3034 (10017) is marked with usage station but is missing an english station description.\nError: Route 19 is missing its main and secondary colour values.\n'})
        context={'original_routes':[],'original_stops':['10017']}
        for source in ('cad','hastus','rail','final'):
            with self.subTest(source=source):
                expected=inspect_feed(str(self.path),source,full_validation=True,edited_context=context)
                events=[]
                with patch('gtfs_validator.inspection.get_index',side_effect=AssertionError('Unnecessary browse index')):
                    actual=inspect_feed(str(self.path),source,full_validation=True,edited_context=context,streaming=True,progress=events.append)
                self.assertEqual(without_timestamps(expected),without_timestamps(actual))
                self.assertTrue(any('stop_times.txt' in event for event in events))
                self.assertEqual(2,next(file for file in actual['files'] if file['name']=='custom.txt')['rows'])

    def test_single_edited_bus_and_final_audits_finish_without_building_browse_databases(self):
        write_feed(self.path)
        for source in ('cad','hastus','final'):
            with self.subTest(source=source):
                job=Job('edited-'+source,'','',full_validation=True,edited_context={})
                setattr(job,{'cad':'clevercad_path','hastus':'hastus_path','final':'final_path'}[source],str(self.path))
                with patch('gtfs_validator.web.get_index',side_effect=AssertionError('Unnecessary browse index')),patch('gtfs_validator.inspection.get_index',side_effect=AssertionError('Unnecessary browse index')):
                    _run_job(job)
                self.assertEqual('complete',job.status,job.error)
                self.assertEqual('complete',job.validations[source]['technical']['status'])
                self.assertEqual(1,job.report['stats']['individual_feeds'][source]['inventory']['trips'])
                self.assertIn('when opened',job.index_status[0]['status'])

    def test_streaming_failure_is_not_reported_as_clean_validation(self):
        write_feed(self.path);job=Job('broken-inventory',str(self.path),'',full_validation=True,edited_context={})
        with patch('gtfs_validator.inspection_index.InspectionIndex',side_effect=ValueError('Inventory failed')):_run_job(job)
        self.assertNotEqual('complete',job.validations['cad']['technical']['status'])
        self.assertNotEqual('ELIGIBLE FOR APPROVAL',job.report['decision'])

    def test_duplicate_sequences_within_and_across_batches_keep_first_times_and_all_findings(self):
        header=FILES['stop_times.txt'].splitlines()[0]+'\n'
        rows=[f't1,25:00:00,25:00:00,10017,{i},0,0,1\n' for i in range(1,6001)]
        duplicate='t1,01:00:00,01:00:00,10017,1,0,0,1\n'
        rows.insert(1,duplicate);rows.append(duplicate)
        rows.extend(['t1,invalid,invalid,10017,6001,9,0,1\n']*2)
        write_feed(self.path,extra={'stop_times.txt':header+''.join(rows)})
        report=validate_feed(self.path,profile='source-inspection',max_findings=None).to_dict()
        duplicates=[row for row in report['findings'] if row['rule_id']=='TIME004']
        self.assertEqual([3,6003,6005],[row['row'] for row in duplicates])
        self.assertFalse(any(row['rule_id']=='TIME005' for row in report['findings']))
        self.assertEqual(4,sum(row['rule_id']=='TIME002' for row in report['findings']))
        self.assertEqual(2,sum(row['rule_id']=='VAL001' for row in report['findings']))
        self.assertEqual(6004,report['files']['stop_times.txt']['rows'])

    def test_full_validator_progress_reports_actual_processed_rows(self):
        header=FILES['stop_times.txt'].splitlines()[0]+'\n';count=250001
        write_feed(self.path,extra={'stop_times.txt':header+''.join(f't1,25:00:00,25:00:00,10017,{i+1},0,0,1\n' for i in range(count))})
        events=[];report=validate_feed(self.path,profile='source-inspection',max_findings=None,progress=lambda message,percent:events.append((message,percent)))
        self.assertEqual(count,report.files['stop_times.txt']['rows'])
        self.assertIn(('Checking stop_times.txt: 250,000 rows',None),events)
        self.assertIn(('Checking times in trip and stop order',None),events)
        self.assertFalse(any(finding.severity in {'blocker','error'} for finding in report.findings))


if __name__=='__main__':unittest.main()
