import gc
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from gtfs_validator import audit_cache, feed_index
from gtfs_validator.engine import validate_feed
from gtfs_validator.inspection import inspect_feed
from gtfs_validator.web import JOBS, Job, ValidatorHandler, _run_job
from test_validator import FILES, write_feed


def canonical_result(path, *_):
    name = Path(path).stem
    return ({'status':'complete', 'counts':{'ERROR':0, 'WARNING':2, 'INFO':0},
             'notices':[{'code':name, 'severity':'WARNING', 'totalNotices':2,
                         'sampleNotices':[{'filename':'routes.txt', 'csvRowNumber1':2, 'csvRowNumber2':3}]}]}, None)


class SourceValidationTests(unittest.TestCase):
    def tearDown(self):
        feed_index.clear_indexes()
        gc.collect()

    def test_canonical_runs_on_every_supplied_export_and_keeps_results_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = [str(Path(folder)/f'{source}.zip') for source in ('cad','hastus','final','rail')]
            for path in paths:
                write_feed(Path(path))
            original = [Path(path).read_bytes() for path in paths]
            job = Job('sources', *paths, run_mobility=True)
            with patch('gtfs_validator.web.mobility_checks', side_effect=canonical_result) as check:
                _run_job(job)
            self.assertEqual('complete', job.status, job.error)
            self.assertCountEqual(paths, [call.args[0] for call in check.call_args_list])
            self.assertEqual(4, check.call_count)
            for source in ('cad','hastus','rail','final'):
                result = job.validations[source]['mobility']
                self.assertEqual(source, result['source'])
                self.assertEqual(source, result['notices'][0]['code'])
                self.assertEqual(3, result['notices'][0]['sampleNotices'][0]['csvRowNumber2'])
            self.assertEqual(job.validations['final'], job.final_validation)
            self.assertIsNone(job.public(include_report=False)['validations'])
            summaries = [item['context']['validation_source'] for item in job.report['findings'] if item['rule_id'] in {'MOB001','FINAL001'}]
            self.assertCountEqual(['cad','hastus','rail','final'], summaries)
            self.assertEqual(original, [Path(path).read_bytes() for path in paths])

    def test_source_only_canonical_results_restore_and_jar_changes_invalidate(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'GTFS_VALIDATOR_CACHE_DIR':folder}), patch('gtfs_validator.audit_cache.find_java', return_value=None):
            path, jar = Path(folder)/'hastus.zip', Path(folder)/'validator.jar'
            write_feed(path)
            jar.write_bytes(b'engine v1')
            def job():
                return Job('saved','',str(path),run_mobility=True,save_indexes=True,mobility_jar=str(jar))
            first = job()
            with patch('gtfs_validator.web.mobility_checks', side_effect=canonical_result):
                _run_job(first)
            self.assertIn('Saved audit', first.audit_cache_status)
            second = job()
            feed_index.clear_indexes()
            with patch('gtfs_validator.web.mobility_checks', side_effect=AssertionError('Must use saved canonical results')):
                _run_job(second)
            self.assertEqual('complete', second.status, second.error)
            self.assertIn('Reused saved audit', second.audit_cache_status)
            self.assertEqual(first.validations, second.validations)
            self.assertIsNone(second.final_validation)
            before = audit_cache.identity(second)
            jar.write_bytes(b'engine v2')
            self.assertNotEqual(before, audit_cache.identity(second))
            third = job()
            with patch('gtfs_validator.web.mobility_checks', return_value=({'status':'unavailable','message':'No Java'},None)):
                _run_job(third)
            self.assertEqual('unavailable', third.validations['hastus']['mobility']['status'])
            self.assertIn('Not saved', third.audit_cache_status)

    def test_duplicate_route_number_evidence_links_every_route_but_ignores_other_modes_and_agencies(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'feed.zip'
            write_feed(path, extra={
                'agency.txt': FILES['agency.txt'] + 'OTHER,Other agency,https://example.org,America/Toronto\n',
                'routes.txt': FILES['routes.txt'] + 'r19b,OCT,19,Different destination,3,FFFFFF,000000\n'
                              'rail19,OCT,19,Rail,0,,\nother19,OTHER,19,Other agency,3,,\n',
                'trips.txt': FILES['trips.txt'] + 'r19b,WKD,t2,Another destination,1,shape19,1,1\n',
            })
            findings = [item for item in validate_feed(path).findings if item.rule_id == 'RTE001']
            self.assertEqual(1, len(findings))
            finding, = findings
            self.assertEqual('warning', finding.severity)
            self.assertEqual(['r19','r19b'], finding.context['route_ids'])
            evidence = finding.context['duplicate_routes']
            self.assertEqual([2,3], [item['row'] for item in evidence])
            self.assertEqual([1,1], [item['trip_count'] for item in evidence])
            self.assertEqual('FFFFFF', evidence[1]['record']['route_color'])
            inspection = inspect_feed(str(path), 'hastus')
            for route in inspection['routes'][:2]:
                self.assertTrue(any(inspection['validation']['findings'][i]['rule_id']=='RTE001' for i in route['finding_indices']))

    def test_exports_and_calendar_api_use_selected_source_and_service(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'hastus.zip'
            write_feed(path)
            job = Job('source-api','',str(path),run_mobility=True)
            with patch('gtfs_validator.web.mobility_checks',side_effect=canonical_result):
                _run_job(job)
            self.assertEqual('complete', job.status, job.error)
            JOBS[job.id] = job
            with ThreadingHTTPServer(('127.0.0.1',0),ValidatorHandler) as server:
                thread = threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                base = f'http://127.0.0.1:{server.server_port}/api/runs/{job.id}/'
                try:
                    with urllib.request.urlopen(base+'validation.json?source=hastus') as response:
                        self.assertIn('hastus-validation.json', response.headers['Content-Disposition'])
                        self.assertEqual('hastus',json.load(response)['mobility']['notices'][0]['code'])
                    with urllib.request.urlopen(base+'mobility-report.html?source=hastus') as response:
                        document = response.read().decode()
                        self.assertIn('HASTUS bus',document)
                        self.assertIn('hastus.zip',document)
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        urllib.request.urlopen(base+'validation.json?source=final')
                    self.assertEqual(404,error.exception.code)
                    with urllib.request.urlopen(base+'calendar?source=hastus&catalog=1') as response:
                        self.assertEqual('WKD',json.load(response)['services'][0]['service_id'])
                    with urllib.request.urlopen(base+'calendar?source=hastus&month=2026-10&search=19&service_id=WKD') as response:
                        data = json.load(response)
                        self.assertNotIn('2026-10-12',data['matching_dates'])
                        self.assertIn('2026-10-13',data['matching_dates'])
                finally:
                    server.shutdown()
                    thread.join()
                    JOBS.pop(job.id,None)


if __name__ == '__main__':
    unittest.main()
