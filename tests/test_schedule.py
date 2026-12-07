from datetime import date
from pathlib import Path
import tempfile
import unittest

from gtfs_validator.feed_index import FeedIndex
from gtfs_validator.schedule import calendar_catalog, calendar_day, calendar_month, calendar_trips
from test_validator import FILES, write_feed


class ScheduleTests(unittest.TestCase):
    def test_route_and_service_filters_apply_calendar_exceptions_and_keep_duplicate_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'feed.zip'
            write_feed(path, extra={
                'routes.txt': FILES['routes.txt'] + 'r19b,OCT,19,Second route ID,3,,\nr190,OCT,190,Another route,3,,\n',
                'trips.txt': FILES['trips.txt'] + 'r19b,SPECIAL,special,Parliament,0,shape19,1,1\nr190,SPECIAL,other,Parliament,0,shape19,1,1\n',
                'calendar_dates.txt': FILES['calendar_dates.txt'] + 'SPECIAL,20261012,1\nSPECIAL,20261101,1\n',
            })
            index = FeedIndex(str(path))
            result = calendar_month(index, '2026-10', '19', 'SPECIAL')
            self.assertTrue(result['filtered'])
            self.assertEqual(['2026-10-12'], result['matching_dates'])
            self.assertEqual(['2026-10', '2026-11'], result['matching_months'])
            self.assertEqual('2026-11-01', result['last_matching_date'])
            day = calendar_day(index, date(2026, 10, 12), '19', 'SPECIAL')
            self.assertEqual(['r19b'], [route['route_id'] for route in day['groups']['bus']['routes']])
            self.assertEqual(['SPECIAL'], day['active_service_ids'])
            self.assertFalse(calendar_day(index, date(2026, 10, 12), '19', 'WKD')['matches_filter'])
            # The shared number includes both route IDs when both services run.
            write_feed(path, extra={
                'routes.txt': FILES['routes.txt'] + 'r19b,OCT,19,Second route ID,3,,\n',
                'trips.txt': FILES['trips.txt'] + 'r19b,WKD,second,Parliament,0,shape19,1,1\n',
            })
            day = calendar_day(FeedIndex(str(path)), date(2026, 10, 13), '19')
            self.assertEqual(2, day['groups']['bus']['route_count'])

    def test_service_dropdown_includes_unused_and_exception_only_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'feed.zip'
            write_feed(path, extra={'calendar_dates.txt': FILES['calendar_dates.txt'] + 'UNUSED,20261101,1\n'})
            index = FeedIndex(str(path))
            catalog = calendar_catalog(index)
            self.assertEqual({'UNUSED':0, 'WKD':1}, {item['service_id']:item['trip_count'] for item in catalog['services']})
            # A defined service with no linked trips is inspectable, not hidden.
            result = calendar_month(index, '', '', 'UNUSED')
            self.assertEqual('2026-11', result['month'])
            self.assertEqual(['2026-11-01'], result['matching_dates'])
            self.assertEqual(0, result['days'][0]['groups']['bus']['trip_count'])
            # Requiring a route as well correctly yields no matches.
            self.assertEqual([], calendar_month(index, '2026-11', '19', 'UNUSED')['matching_dates'])
            self.assertEqual([], calendar_month(index, '', '', 'unknown')['matching_months'])

    def test_route_filter_jumps_to_a_matching_month_and_removed_date_is_inactive(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'feed.zip'
            write_feed(path, extra={
                'calendar.txt': FILES['calendar.txt'].replace('20261031', '20261231'),
                'calendar_dates.txt': 'service_id,date,exception_type\nSPECIAL,20260901,1\nSPECIAL,20260902,1\nSPECIAL,20260902,2\n',
                'routes.txt': FILES['routes.txt'] + 'r99,OCT,99,Night route,3,,\n',
                'trips.txt': FILES['trips.txt'] + 'r99,SPECIAL,special,Parliament,0,shape19,1,1\n',
            })
            result = calendar_month(FeedIndex(str(path)), '', '99')
            self.assertEqual('2026-09', result['month'])
            self.assertEqual(['2026-09-01'], result['matching_dates'])
            self.assertFalse(result['days'][1]['matches_filter'])

    def test_exception_only_route_and_rail_groups(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'feed.zip'
            write_feed(path, extra={
                'routes.txt': FILES['routes.txt'] + 'bus1,OCT,1,Replacement bus,3,,\n'
                'rail1,OCT,1,Line 1,0,,\nrail2,OCT,2,Line 2,0,,\nrail4,OCT,4,Line 4,0,,\n',
                'trips.txt': FILES['trips.txt'] + 'bus1,SPECIAL,b1,Blair,0,,1,1\n'
                'rail1,WKD,l1,Blair,0,,1,1\nrail2,SPECIAL,l2,Limebank,0,,1,1\nrail4,SPECIAL,l4,Airport,0,,1,1\n',
                'calendar_dates.txt': FILES['calendar_dates.txt'] + 'SPECIAL,20261012,1\n',
            })
            index = FeedIndex(str(path))
            day = calendar_day(index, date(2026, 10, 12), '')['groups']
            self.assertEqual(['bus1'], [route['route_id'] for route in day['bus']['routes']])
            self.assertEqual(['WKD'], day['bus']['removed'])
            self.assertEqual(['SPECIAL'], day['bus']['added'])
            self.assertEqual(0, day['line1']['trip_count'])
            self.assertEqual(2, day['lines24']['route_count'])
            month = calendar_month(index, '2026-10', '1')['days']
            self.assertEqual(1, month[11]['groups']['bus']['route_count'])
            self.assertEqual(0, month[11]['groups']['lines24']['route_count'])
            self.assertEqual(1, month[12]['groups']['line1']['route_count'])
            self.assertEqual(0, month[12]['groups']['bus']['route_count'])

    def test_trip_details_follow_service_date_and_stop_sequence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'feed.zip'
            header, first, last = FILES['stop_times.txt'].splitlines()
            write_feed(path, extra={'stop_times.txt': '\n'.join([header, last, first]) + '\n'})
            index = FeedIndex(str(path))
            self.assertEqual([], calendar_trips(index, date(2026, 10, 12), 'r19', '')['trips'])
            trip, = calendar_trips(index, date(2026, 10, 13), 'r19', 'WKD')['trips']
            self.assertEqual(('25:00:00', '25:15:00'), (trip['first_time'], trip['last_time']))
            self.assertEqual(('ST-LAURENT D', 'PARLIAMENT A'), (trip['first_stop_name'], trip['last_stop_name']))
