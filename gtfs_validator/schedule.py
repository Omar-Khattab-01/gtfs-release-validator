"""Scheduled service by date, using the validator's existing read-only index."""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date

from .engine import _time_seconds
from .inspection import RAIL_TYPES
from .rail import _date, _services
from .viewer import _sequence


GROUPS = ('bus', 'line1', 'lines24', 'other')


def service_group(route):
    route_type = route.get('route_type')
    if route_type in {'3', '11'}:
        return 'bus'
    if route_type in RAIL_TYPES:
        number = route.get('route_short_name')
        if number == '1':
            return 'line1'
        if number in {'2', '4'}:
            return 'lines24'
    return 'other'


def service_bounds(index):
    dates = []
    for name, fields in (('calendar.txt', ('start_date', 'end_date')), ('calendar_dates.txt', ('date',))):
        if name in index.columns:
            for row in index.rows(name):
                dates.extend(day for field in fields if (day := _date(row.get(field))))
    if not dates:
        raise ValueError('This export has no readable service dates in calendar.txt or calendar_dates.txt')
    return min(dates), max(dates)


def _route_key(route):
    name = route.get('route_short_name') or route['route_id']
    return _sequence(name), route['route_id']


def _matching_routes(index, search):
    routes = index.small_tables.get('routes.txt', [])
    needle = search.strip().casefold()
    exact = [route for route in routes if needle in (route.get('route_short_name', '').casefold(), route['route_id'].casefold())]
    if needle and (exact or needle.isdecimal()):
        routes = exact
    elif needle:
        routes = [route for route in routes if needle in route.get('route_long_name', '').casefold()
                  or needle in route.get('route_short_name', '').casefold() or needle in route['route_id'].casefold()]
    return {route['route_id']: route for route in sorted(routes, key=_route_key)}


def calendar_catalog(index):
    first, last = service_bounds(index)
    counts = Counter(trip.get('service_id','') for trip in index.small_tables.get('trips.txt', []))
    ids = set(counts)
    for name in ('calendar.txt','calendar_dates.txt'):
        if name in index.columns:
            ids.update(row.get('service_id','') for row in index.rows(name))
    return {'first_date':first.isoformat(),'last_date':last.isoformat(),
            'routes':sorted(index.small_tables.get('routes.txt', []),key=_route_key),
            'services':[{'service_id':sid,'trip_count':counts[sid]} for sid in sorted(ids,key=_sequence) if sid]}


def _filter_dates(index, search, service_id, services):
    ids = set(services)
    if search.strip():
        routes = _matching_routes(index, search)
        ids &= {trip.get('service_id','') for trip in index.small_tables.get('trips.txt', []) if trip.get('route_id') in routes}
    if service_id:
        ids &= {service_id}
    return set().union(*(services[sid] for sid in ids))


def _day_rows(index, start, end, search, service_id='', services=None):
    routes = _matching_routes(index, search)
    if services is None:
        services, _ = _services(index, (start, end))
    days = defaultdict(set)
    for sid, dates in services.items():
        if service_id and sid != service_id:
            continue
        for day in dates:
            if start.isoformat() <= day <= end.isoformat():
                days[day].add(sid)
    changes = defaultdict(dict)
    if 'calendar_dates.txt' in index.columns:
        for row in index.rows('calendar_dates.txt'):
            day = _date(row.get('date'))
            if day and start <= day <= end and (not service_id or row.get('service_id') == service_id):
                changes[day.isoformat()][row['service_id']] = row.get('exception_type')

    by_service = defaultdict(Counter)
    for trip in index.small_tables.get('trips.txt', []):
        if trip.get('route_id') in routes:
            by_service[trip.get('service_id', '')][trip['route_id']] += 1

    result = []
    for ordinal in range(start.toordinal(), end.toordinal() + 1):
        day = date.fromordinal(ordinal).isoformat()
        route_counts = defaultdict(dict)
        groups = {key: {'routes': [], 'service_ids': set(), 'trip_count': 0, 'added': set(), 'removed': set()} for key in GROUPS}
        for service in days[day]:
            for route_id, count in by_service[service].items():
                route_counts[route_id][service] = count
        for route_id, route in routes.items():
            counts = route_counts.get(route_id)
            if not counts:
                continue
            group = groups[service_group(route)]
            added = sum(count for service, count in counts.items() if changes[day].get(service) == '1')
            group['routes'].append({**route, 'trip_count': sum(counts.values()), 'services': counts, 'added_trips': added})
            group['service_ids'].update(counts)
            group['trip_count'] += sum(counts.values())
        for service, exception in changes[day].items():
            if exception in {'1', '2'}:
                for route_id in by_service[service]:
                    groups[service_group(routes[route_id])]['added' if exception == '1' else 'removed'].add(service)
        for group in groups.values():
            group['route_count'] = len(group['routes'])
            for key in ('service_ids', 'added', 'removed'):
                group[key] = sorted(group[key], key=_sequence)
        matches = bool(route_counts) if search.strip() or not service_id else service_id in days[day]
        result.append({'date': day, 'groups': groups, 'active_service_ids':sorted(days[day],key=_sequence),
                       'matches_filter':matches})
    return result


def calendar_month(index, month='', search='', service_id=''):
    first, last = service_bounds(index)
    services, _ = _services(index, None)
    filtered = bool(search.strip() or service_id)
    matching = sorted(_filter_dates(index, search, service_id, services)) if filtered else []
    reference = min(max(date.today(), first), last)
    if not month and matching and not any(day[:7] == reference.isoformat()[:7] for day in matching):
        future = next((day for day in matching if day >= reference.isoformat()), None)
        reference = date.fromisoformat(future or matching[-1])
    selected = date.fromisoformat(month + '-01') if month else reference.replace(day=1)
    end = selected.replace(day=monthrange(selected.year, selected.month)[1])
    days = _day_rows(index, selected, end, search, service_id, services)
    for item in days:
        for group in item['groups'].values():
            del group['routes']
    return {'month':selected.isoformat()[:7], 'first_date':first.isoformat(), 'last_date':last.isoformat(), 'days':days,
            'filtered':filtered,'search':search,'service_id':service_id,
            'matching_dates':[item['date'] for item in days if item['matches_filter']],
            'matching_months':sorted({day[:7] for day in matching}) if filtered else None,
            'first_matching_date':matching[0] if matching else None,'last_matching_date':matching[-1] if matching else None}


def calendar_day(index, day, search='', service_id=''):
    return _day_rows(index, day, day, search, service_id)[0]


def route_schedule(index, day, route_id, service_id=''):
    services, _ = _services(index, (day, day))
    active = {service for service, dates in services.items() if day.isoformat() in dates}
    records = [{str(key).strip(): str(value or '').strip() for key, value in row.items()}
               for row in index.lookup('trips.txt', route_id)]
    trips = [trip for trip in records
             if trip.get('service_id', '').strip() in active and (not service_id or trip['service_id'].strip() == service_id)]
    times = defaultdict(list)
    if 'stop_times.txt' in index.columns:
        for row in index.lookup_many('stop_times.txt', list({trip['trip_id'].strip() for trip in trips})):
            row = {str(key).strip(): str(value or '').strip() for key, value in row.items()}
            times[row['trip_id'].strip()].append(row)
    for calls in times.values():
        calls.sort(key=lambda row: _sequence(row.get('stop_sequence')))
    return trips, times


def calendar_trips(index, day, route_id, service_id):
    trips, times = route_schedule(index, day, route_id, service_id)
    for trip in trips:
        calls = times[trip['trip_id'].strip()]
        for prefix, call in (('first', calls[0] if calls else {}), ('last', calls[-1] if calls else {})):
            stop_id = (call.get('stop_id') or '').strip()
            trip[prefix + '_stop_id'] = stop_id
            trip[prefix + '_stop_name'] = index.stops.get(stop_id, {}).get('stop_name', '')
            preferred, fallback = ('departure_time', 'arrival_time') if prefix == 'first' else ('arrival_time', 'departure_time')
            trip[prefix + '_time'] = (call.get(preferred) or call.get(fallback) or '').strip()

    def departure_key(trip):
        seconds = _time_seconds(trip['first_time'])
        return (seconds is None, seconds or 0, trip['trip_id'])

    return {'trips': sorted(trips, key=departure_key)}
