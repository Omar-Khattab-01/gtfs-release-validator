"""Route and calendar operations against a private editing store."""
from collections import Counter,defaultdict
from datetime import date,timedelta
import hashlib

from .editor_schema import ENTITIES,IMPLICIT,OWNERS,REFS,references
from .editor_store import EditConflict,fields,quote

DAYS=('monday','tuesday','wednesday','thursday','friday','saturday','sunday')


def day(value):
    text=str(value)
    try:return date.fromisoformat(text) if '-' in text else date(int(text[:4]),int(text[4:6]),int(text[6:8]))
    except (ValueError,TypeError):raise EditConflict('Invalid service date: '+text)


def date_selection(spec,available=()):
    mode=spec.get('mode','dates')
    if mode=='all':result={day(value) for value in available}
    elif mode=='dates':result={day(value) for value in spec.get('dates',[])}
    elif mode=='range':
        start,end=day(spec.get('start','')),day(spec.get('end',''))
        if start>end or (end-start).days>3660:raise EditConflict('Choose an ordered date range of at most ten years')
        weekdays=set(spec.get('weekdays',range(7)))
        if not weekdays.issubset(set(range(7))):raise EditConflict('Weekdays must be 0 (Monday) through 6 (Sunday)')
        result={start+timedelta(days=offset) for offset in range((end-start).days+1) if (start+timedelta(days=offset)).weekday() in weekdays}
    else:raise EditConflict('Unknown date-selection mode')
    result-={day(value) for value in spec.get('exclude',[])}
    if len(result)>3661:raise EditConflict('The selection exceeds ten years')
    if not result:raise EditConflict('No dates were selected')
    return {value.isoformat() for value in result}


def services(store,strict=False):
    result=defaultdict(set);known=set()
    for row in store.rows('calendar.txt'):
        sid=row['service_id']
        if sid in known and strict:raise EditConflict('Duplicate weekly calendar service records must be resolved',service_id=sid)
        known.add(sid);start,end=day(row['start_date']),day(row['end_date'])
        if start>end or (end-start).days>3660:raise EditConflict('Invalid calendar range',service_id=sid)
        for offset in range((end-start).days+1):
            current=start+timedelta(days=offset)
            if row[DAYS[current.weekday()]]=='1':result[sid].add(current.isoformat())
    seen=set()
    for row in store.rows('calendar_dates.txt'):
        sid=row['service_id'];value=day(row['date']).isoformat();known.add(sid)
        if (sid,value) in seen and strict:raise EditConflict('Duplicate service/date exceptions must be resolved before editing',service_id=sid,date=value)
        seen.add((sid,value))
        if row['exception_type']=='1':result[sid].add(value)
        elif row['exception_type']=='2':result[sid].discard(value)
        else:raise EditConflict('Unknown calendar exception type',record=fields(row))
    return result,known


def unique_id(store,namespace,value,salt):
    ids=store.ids(namespace)
    if namespace in {'stop','location','location_group'}:
        ids=set().union(*(store.ids(ns) for ns in ('stop','location','location_group')))
    stem=value+'__edit_'+hashlib.sha256(salt.encode()).hexdigest()[:8]
    candidate=stem;number=2
    while candidate in ids:candidate=stem+'_'+str(number);number+=1
    return candidate


def catalog(store):
    active,known=services(store);counts=Counter();trip_counts=Counter();pairs=defaultdict(Counter)
    for row in store.rows('trips.txt'):
        counts[row['service_id']]+=1;trip_counts[row['route_id']]+=1;pairs[row['route_id']][row['service_id']]+=1
    route_records={row['route_id']:fields(row) for row in store.rows('routes.txt')}
    return {'routes':[{**record,'trip_count':trip_counts[rid],
                        'services':[{'service_id':sid,'trip_count':count,'date_count':len(active[sid]),
                                     'first_date':min(active[sid]) if active[sid] else None,'last_date':max(active[sid]) if active[sid] else None} for sid,count in sorted(pairs[rid].items())]} for rid,record in route_records.items()],
            'services':[{'service_id':sid,'trip_count':counts[sid],'date_count':len(active[sid]),'defined':sid in known,
                         'first_date':min(active[sid]) if active[sid] else None,'last_date':max(active[sid]) if active[sid] else None,
                         'routes':[{**record,'trip_count':pairs[rid][sid]} for rid,record in route_records.items() if pairs[rid][sid]]} for sid in sorted(known|set(counts))],
            'files':[{'file':name,'rows':store.count(name)} for name in store.meta]}


def effective(store,dates,route_ids=None,service_ids=None,details=False):
    active,_=services(store);route_ids=set(route_ids or []);service_ids=set(service_ids or [])
    routes={row['route_id']:fields(row) for row in store.rows('routes.txt')}
    counts=Counter((row['route_id'],row['service_id']) for row in store.rows('trips.txt') if (not route_ids or row['route_id'] in route_ids) and (not service_ids or row['service_id'] in service_ids))
    exceptions=defaultdict(list)
    if details:
        scoped_services={sid for _,sid in counts} if route_ids else None
        for row in store.rows('calendar_dates.txt'):
            if service_ids and row['service_id'] not in service_ids:continue
            if scoped_services is not None and row['service_id'] not in scoped_services:continue
            exceptions[day(row['date']).isoformat()].append({**fields(row),'row_id':row['_editor_n'],'origin':row['_editor_origin']})
    result=[]
    for value in sorted(dates):
        by_route=defaultdict(Counter)
        for (rid,sid),count in counts.items():
            if value in active[sid]:by_route[rid][sid]=count
        entries=[{'route_id':rid,'route_short_name':routes.get(rid,{}).get('route_short_name',''),
                  'route_long_name':routes.get(rid,{}).get('route_long_name',''),'service_ids':sorted(items),'trip_count':sum(items.values())} for rid,items in sorted(by_route.items())]
        active_ids={sid for items in by_route.values() for sid in items} if route_ids else {sid for sid,days in active.items() if value in days and (not service_ids or sid in service_ids)}
        result.append({'date':value,'routes':entries,'active_service_ids':sorted(active_ids),
                       'trip_count':sum(entry['trip_count'] for entry in entries),
                       'routes_without_service':sorted(route_ids-set(by_route))})
        if details:
            result[-1]['services']=[{'service_id':sid,'trip_count':sum(count for (rid,other),count in counts.items() if other==sid),
                                    'routes':[{**routes.get(rid,{'route_id':rid}),'trip_count':count} for (rid,other),count in counts.items() if other==sid]}
                                   for sid in sorted(active_ids)]
            result[-1]['exceptions']=exceptions[value]
    return result


def clone_service(store,sid,selected_trips):
    target=unique_id(store,'service',sid,store.operation+sid)
    for name,col in ENTITIES['service']:
        for row in list(store.select(name,col,[sid])):store.add(name,{**fields(row),col:target})
    for row in selected_trips:store.update('trips.txt',row,{'service_id':target})
    # Translations and other service-scoped dependent metadata remain available
    # on the isolated service, without changing their original records.
    for row in list(store.rows('translations.txt')):
        if row['table_name'] in {'calendar','calendar_dates'} and row.get('record_id')==sid:
            store.add('translations.txt',{**fields(row),'record_id':target},origin=row['_editor_origin'])
    store.crosswalk('service',sid,target,'isolated',trip_count=len(selected_trips))
    return target


def calendar_edit(store,operation,notices):
    active,known=services(store,strict=True);sids=set(operation.get('service_ids',[]))
    if not sids or not sids<=known:raise EditConflict('Select defined service IDs',unknown=sorted(sids-known))
    route_ids=set(operation.get('route_ids',[]));trip_ids=set(operation.get('trip_ids',[]))
    if route_ids-store.ids('route') or trip_ids-store.ids('trip'):raise EditConflict('Unknown route or trip in calendar scope')
    action=operation.get('action')
    if action not in {'add','remove','delete_exception'}:raise EditConflict('Unknown calendar action')
    selected=date_selection(operation.get('dates',{}),set().union(*(active[sid] for sid in sids)))
    original={day(value).isoformat() for value in operation.get('original_dates',[])}
    for sid in sorted(sids):
        trips=list(store.select('trips.txt','service_id',[sid]))
        chosen=[row for row in trips if (not route_ids or row['route_id'] in route_ids) and (not trip_ids or row['trip_id'] in trip_ids)]
        if (route_ids or trip_ids) and not chosen:raise EditConflict('The selected schedule has no trips in this route/trip scope',service_id=sid)
        no_change=sorted(value for value in selected if (value in active[sid])==(action=='add')) if action!='delete_exception' else []
        if no_change:notices.append({'kind':'already_active' if action=='add' else 'already_inactive','service_id':sid,'dates':no_change})
        if action!='delete_exception' and len(no_change)==len(selected) and not original:continue
        if action=='delete_exception' and not any(day(row['date']).isoformat() in selected|original for row in store.select('calendar_dates.txt','service_id',[sid])):
            notices.append({'kind':'no_exception','service_id':sid,'dates':sorted(selected)});continue
        target=clone_service(store,sid,chosen) if len(chosen)<len(trips) else sid
        store.ensure('calendar_dates.txt',['service_id','date','exception_type'])
        existing={day(row['date']).isoformat():row for row in store.select('calendar_dates.txt','service_id',[target])}
        for value in original-selected:
            if value in existing:store.delete('calendar_dates.txt',existing[value])
        for value in sorted(selected):
            row=existing.get(value)
            if value in no_change and row is None and not original:continue
            if action=='delete_exception':
                if row:store.delete('calendar_dates.txt',row)
                else:notices.append({'kind':'no_exception','service_id':sid,'date':value})
            elif row:store.update('calendar_dates.txt',row,{'exception_type':'1' if action=='add' else '2'})
            else:store.add('calendar_dates.txt',{'service_id':target,'date':value.replace('-',''),'exception_type':'1' if action=='add' else '2'})
        if chosen and not list(store.select('calendar.txt','service_id',[target])) and not list(store.select('calendar_dates.txt','service_id',[target])):
            # A dates-only service can lose its last addition while trips keep
            # their identity. Retain a valid, inactive service definition.
            store.add('calendar.txt',{'service_id':target,**{key:'0' for key in DAYS},
                                      'start_date':min(selected|original).replace('-',''),'end_date':max(selected|original).replace('-','')})
        notices.append({'kind':'calendar_outcome','source_service_id':sid,'service_id':target,'action':action,'dates':sorted(selected),
                        'affected_trip_count':len(chosen),'route_ids':sorted({row['route_id'] for row in chosen})})
    return selected|original


def consolidate(store,operation,notices):
    mapping=operation.get('mapping',{})
    if not mapping:raise EditConflict('Provide redundant route IDs and retained route IDs')
    ids=store.ids('route')
    if (set(mapping)|set(mapping.values()))-ids:raise EditConflict('Unknown route ID in consolidation mapping')
    if any(old==new or new in mapping for old,new in mapping.items()):raise EditConflict('Use direct mappings to retained route IDs; chains and cycles are not allowed')
    for target,choice in operation.get('attributes',{}).items():
        if target not in mapping.values() or choice not in {target,*[old for old,new in mapping.items() if new==target]}:raise EditConflict('Attribute choice must be one of the routes in this consolidation')
        selected=next(store.select('routes.txt','route_id',[choice]));retained=next(store.select('routes.txt','route_id',[target]))
        store.update('routes.txt',retained,{**fields(selected),'route_id':target})
    for name in list(store.meta):
        for row in list(store.rows(name)) if name!='stop_times.txt' and name!='shapes.txt' else ():
            updates={field:mapping[value] for field,ns,value in references(name,fields(row)) if ns=='route' and value in mapping}
            if updates:store.update(name,row,updates)
    for old,target in mapping.items():
        for row in list(store.select('routes.txt','route_id',[old])):store.delete('routes.txt',row)
        store.crosswalk('route',old,target,'consolidated')
    notices.append({'kind':'preserved_trip_schedules','message':'Trip identities, service assignments, stop times, shapes and blocks are preserved.'})


def remove_routes(store,operation,notices):
    ids=set(operation.get('route_ids',[]))
    if not ids or ids-store.ids('route'):raise EditConflict('Select exact existing route IDs')
    _remove_graph(store,ids,set(),notices)


def remove_services(store,operation,notices):
    ids=set(operation.get('service_ids',[]));known=store.ids('service')|store.distinct('trips.txt','service_id')
    if not ids or ids-known:raise EditConflict('Select exact existing service IDs',unknown=sorted(ids-known))
    trips=list(store.select('trips.txt','service_id',ids));affected={row['route_id'] for row in trips}
    remaining=Counter(row['route_id'] for row in store.rows('trips.txt') if row['service_id'] not in ids)
    empty={rid for rid in affected if not remaining[rid]}
    # A booking notice calendar can be shared by trips on unrelated schedules.
    # Deleting their calls would exceed a service removal; require resolution.
    booking={row['booking_rule_id'] for row in store.select('booking_rules.txt','prior_notice_service_id',ids)}
    selected_trips={row['trip_id'] for row in trips}
    if booking:
        conflicts=[{'trip_id':row['trip_id'],'stop_sequence':row.get('stop_sequence','')} for row in store.rows('stop_times.txt')
                   if row['trip_id'] not in selected_trips and (row.get('pickup_booking_rule_id') in booking or row.get('drop_off_booking_rule_id') in booking)]
        if conflicts:raise EditConflict('This service is also a booking-notice calendar for other trips. Resolve those booking references before removing it.',records=conflicts[:100])
    _remove_graph(store,empty,ids,notices)
    notices.append({'kind':'service_removal','service_ids':sorted(ids),'removed_trip_count':len(trips),
                    'removed_route_ids':sorted(empty),'retained_routes':[{'route_id':rid,'remaining_trips':remaining[rid]} for rid in sorted(affected-empty)]})


def _remove_graph(store,route_ids,service_ids,notices):
    removed={('route',value) for value in route_ids}|{('service',value) for value in service_ids}
    candidates=set();removed_counts=Counter();implicit_candidates=set();definition_candidates=set()
    def remove(name,row):
        record=fields(row)
        candidates.update((ns,value) for _,ns,value in references(name,record) if ns not in {'route','trip'})
        store.delete(name,row);removed_counts[name]+=1
        if name in OWNERS:
            ns,col=OWNERS[name]
            if record.get(col):definition_candidates.add((ns,record[col]))
        for ns in IMPLICIT:
            for table,col in ENTITIES[ns]:
                if name==table and record.get(col):implicit_candidates.add((ns,record[col]))
        if name=='routes.txt' and record.get('network_id'):implicit_candidates.add(('network',record['network_id']))
    for row in list(store.select('routes.txt','route_id',route_ids)):remove('routes.txt',row)
    for row in list(store.select('trips.txt','service_id',service_ids)):remove('trips.txt',row)
    for name,col in ENTITIES['service']:
        for row in list(store.select(name,col,service_ids)):remove(name,row)
    def mark_missing():
        for ns in {ns for ns,_ in definition_candidates|implicit_candidates}:
            existing=store.ids(ns)
            removed.update((other,value) for other,value in definition_candidates|implicit_candidates if other==ns and value not in existing)
    mark_missing()
    while True:
        count=sum(removed_counts.values())
        for name in list(store.meta):
            if name not in REFS and name!='translations.txt':continue
            for row in store.rows(name):
                if any((ns,value) in removed for _,ns,value in references(name,fields(row))):remove(name,row)
        mark_missing()
        if sum(removed_counts.values())==count:break
    # Candidate-only reachability: pre-existing unused rows never become cleanup
    # targets. Surviving platform, pathway and optional-file references keep a
    # supporting entity live, including its station parents.
    pending=list(candidates)
    while pending:
        ns,value=pending.pop()
        if ns in IMPLICIT or ns in {'route','trip'}:continue
        for name,row in store.group(ns,value):
            for _,other,target in references(name,fields(row)):
                item=(other,target)
                if item not in candidates and other not in {'route','trip'}:candidates.add(item);pending.append(item)
    live=set();edges=defaultdict(set)
    for name in store.meta:
        for row in store.rows(name) if name in REFS or name=='translations.txt' else ():
            record=fields(row);owner=None
            if name in OWNERS:
                ns,col=OWNERS[name];owner=(ns,record.get(col,''))
            targets={(ns,value) for _,ns,value in references(name,record)} & candidates
            if owner in candidates:edges[owner].update(targets-{owner})
            else:live.update(targets)
    pending=list(live)
    while pending:
        for target in edges[pending.pop()]-live:live.add(target);pending.append(target)
    for ns,value in sorted(candidates-live):
        if ns in IMPLICIT or ns in {'route','trip','agency'}:continue
        for name,row in list(store.group(ns,value)):remove(name,row)
    mark_missing()
    # Remove now-dangling rows after supporting records were pruned.
    for name in store.meta:
        for row in store.rows(name) if name in REFS or name=='translations.txt' else ():
            if any((ns,value) in removed for _,ns,value in references(name,fields(row))):remove(name,row)
    notices.append({'kind':'route_removal' if not service_ids else 'service_dependencies_removed','removed':dict(removed_counts),'shared_records_retained':len(live),
                    'retained_support':[{'namespace':ns,'id':value} for ns,value in sorted(live)],'support_candidates':len(candidates)})


def feed_dates(store,operation):
    start,end=day(operation.get('start','')),day(operation.get('end',''))
    if start>end:raise EditConflict('Feed start must be on or before its end')
    if not store.count('feed_info.txt'):
        publisher=operation.get('publisher',{})
        required=('feed_publisher_name','feed_publisher_url','feed_lang')
        if not all(isinstance(publisher.get(key),str) and publisher[key] for key in required):
            raise EditConflict('Creating feed_info.txt requires an explicit publisher name, URL and feed language')
        store.add('feed_info.txt',{key:publisher[key] for key in required})
    for row in list(store.rows('feed_info.txt')):store.update('feed_info.txt',row,{'feed_start_date':start.strftime('%Y%m%d'),'feed_end_date':end.strftime('%Y%m%d')})
