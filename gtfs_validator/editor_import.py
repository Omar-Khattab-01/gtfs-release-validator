"""Selected-graph import, with explicit route choices and collision crosswalks."""
from collections import defaultdict
import hashlib
import json

from .editor_schema import ENTITIES,IMPLICIT,OWNED,OWNERS,KEYS,TRANSLATIONS,references
from .editor_store import EditConflict,fields,encode
from .editor_ops import services,date_selection,unique_id


class Importer:
    def __init__(self,destination,source,operation,notices):
        self.dest,self.source,self.op,self.notices=destination,source,operation,notices
        self.maps={ns:{} for ns in ENTITIES};self.visiting=set();self.source_dates={};self.selected_trips=set()
        self.owned_written=set();self.source_tag=operation['source_sha256']
        self.origin='imported:'+self.source_tag
        self.actual_services=None
        self.expanded_attributions=defaultdict(list)
        mappings=operation.get('id_mappings',{})
        if not isinstance(mappings,dict) or set(mappings)-set(ENTITIES):raise EditConflict('ID mappings contain an unknown namespace',namespaces=sorted(set(mappings)-set(ENTITIES)) if isinstance(mappings,dict) else [])
        for ns,mapping in mappings.items():
            if not isinstance(mapping,dict):raise EditConflict('Each namespace mapping must be an object',namespace=ns)
            for sid,value in mapping.items():
                if not isinstance(sid,str) or not sid:raise EditConflict('ID mappings must use non-empty source IDs',namespace=ns)
                target=value if isinstance(value,str) else value.get('id') if isinstance(value,dict) else None
                if not isinstance(target,str) or not target:raise EditConflict('ID mapping targets must be non-empty strings',namespace=ns,source_id=sid)
                if isinstance(value,dict) and (set(value)-{'id','reuse_existing'} or ('reuse_existing' in value and not isinstance(value['reuse_existing'],bool))):raise EditConflict('Unknown or invalid ID-mapping options',namespace=ns,source_id=sid)
        exclusions=operation.get('exclude_optional_rows',{})
        allowed={'route_networks.txt','stop_areas.txt','pathways.txt','transfers.txt','fare_rules.txt','fare_leg_rules.txt','fare_leg_join_rules.txt','fare_transfer_rules.txt','attributions.txt','translations.txt','licenses.txt'}
        if not isinstance(exclusions,dict) or set(exclusions)-allowed:raise EditConflict('Optional exclusions must name supported optional files')
        for name,rows in exclusions.items():
            if not isinstance(rows,list) or any(not isinstance(row,int) or row<2 for row in rows):raise EditConflict('Optional exclusions must list source CSV record numbers',file=name)
            actual={row['_editor_line'] for row in source.rows(name)}
            if set(rows)-actual:raise EditConflict('Excluded source records do not exist',file=name,rows=sorted(set(rows)-actual))

    def mapped_row(self,name,row,own=None):
        record=fields(row)
        agency_mapped=False
        if name in {'routes.txt','fare_attributes.txt'} and not record.get('agency_id'):
            agencies=list(self.source.rows('agency.txt'))
            if len(agencies)!=1:raise EditConflict('A source record has no unambiguous agency',file=name,record=record)
            agency=fields(agencies[0]);sid=agency.get('agency_id','')
            if sid:record['agency_id']=self.entity('agency',sid);agency_mapped=True
            else:
                matching=[item for item in self.dest.rows('agency.txt') if {key:value for key,value in fields(item).items() if key!='agency_id' and value}=={key:value for key,value in agency.items() if key!='agency_id' and value}]
                if not matching:
                    if any(not item.get('agency_id') for item in self.dest.rows('agency.txt')):raise EditConflict('The source and destination use different unnamed agencies. Assign explicit destination agency IDs before importing.',source_agency=agency)
                    target=self.maps['agency'].get('')
                    if target is None:
                        target=unique_id(self.dest,'agency','imported-agency',self.source_tag+self.dest.operation)
                        self.append('agency.txt',{**agency,'agency_id':target});self.maps['agency']['']=target
                        self.dest.crosswalk('agency','',target,'imported',implicit=True)
                    record['agency_id']=target;agency_mapped=True
                    matching=[]
                else:record['agency_id']=matching[0].get('agency_id','');agency_mapped=True
                if '' not in self.maps['agency']:
                    self.maps['agency']['']=record['agency_id'];self.dest.crosswalk('agency','',record['agency_id'],'reused',implicit=True)
        for col,ns,value in references(name,record):
            if col=='agency_id' and agency_mapped:continue
            if own==(ns,value):continue
            record[col]=self.entity(ns,value)
        if name=='fare_leg_rules.txt' and record.get('leg_group_id'):
            record['leg_group_id']=self.entity('leg_group',record['leg_group_id'])
        if name=='locations.geojson':
            feature=json.loads(record['feature']);feature['id']=self.maps['location'].get(record['location_id'],record['location_id']);record['feature']=encode(feature)
        return record

    def definitions(self,ns,sid):
        if ns=='service':
            selected=self.source_dates.get(sid)
            if selected is None:
                # Booking lead-day calendars are a dependency, not operating
                # schedules: retain their complete definition for correct notice.
                return [(name,fields(row)) for name,row in self.source.group(ns,sid)]
            actual=self.actual_services if self.actual_services is not None else services(self.source)[0]
            if selected==actual[sid]:return [(name,fields(row)) for name,row in self.source.group(ns,sid)]
            rows=[]
            originals=list(self.source.select('calendar.txt','service_id',[sid]))
            standard={'service_id','monday','tuesday','wednesday','thursday','friday','saturday','sunday','start_date','end_date'}
            extensions=bool(originals) and any(value for key,value in fields(originals[0]).items() if key not in standard)
            if originals and extensions:
                row=fields(originals[0]);row.update({key:'0' for key in ('monday','tuesday','wednesday','thursday','friday','saturday','sunday')})
                row.update(start_date=min(selected).replace('-',''),end_date=max(selected).replace('-',''));rows.append(('calendar.txt',row))
                self.notices.append({'kind':'retained_calendar_extensions','service_id':sid,'message':'A zero-weekday calendar preserves source extension fields; selected operating dates are defined by additions.'})
            extras={row['date']:fields(row) for row in self.source.select('calendar_dates.txt','service_id',[sid])}
            for value in sorted(selected):
                compact=value.replace('-','')
                rows.append(('calendar_dates.txt',{**extras.get(compact,{}),'service_id':sid,'date':compact,'exception_type':'1'}))
            return rows
        return [(name,fields(row)) for name,row in self.source.group(ns,sid)]

    def entity(self,ns,sid):
        if sid in self.maps[ns]:return self.maps[ns][sid]
        key=(ns,sid)
        if key in self.visiting:raise EditConflict('Circular supporting references require correction before importing',namespace=ns,id=sid)
        self.visiting.add(key)
        try:
            definitions=self.definitions(ns,sid)
            if ns=='route':
                choice=self.op.get('route_choices',{}).get(sid)
                if not choice or choice.get('mode') not in {'attach','separate'}:raise EditConflict('Choose attach or separate for each selected source route',route_id=sid)
                if choice['mode']=='attach':
                    target=choice.get('target_id','')
                    explicit=self.op.get('id_mappings',{}).get('route',{}).get(sid)
                    mapped_target=explicit if isinstance(explicit,str) else explicit.get('id') if explicit else target
                    if mapped_target!=target:raise EditConflict('Route attachment and explicit route-ID mapping disagree',route_id=sid)
                    if target not in self.dest.ids('route'):raise EditConflict('The destination route selected for attachment does not exist',route_id=target)
                    self.maps[ns][sid]=target
                    source_record=definitions[0][1] if definitions else {};dest_record=fields(next(self.dest.select('routes.txt','route_id',[target])))
                    self.dest.crosswalk(ns,sid,target,'attached',source_record=source_record,destination_record=dest_record)
                    return target
            if not definitions and sid not in self.source.ids(ns):raise EditConflict('Required source dependency is missing',namespace=ns,id=sid)
            if ns=='trip' and sid not in self.selected_trips:raise EditConflict('An optional record requires an unselected trip; it cannot expand the import',trip_id=sid)
            if ns=='route' and sid not in set(self.op['route_ids']):raise EditConflict('A supporting record requires an unselected route',route_id=sid)
            # Implicit grouping IDs must be isolated unless the complete source
            # group is identical or the operator supplies an explicit mapping.
            if ns in IMPLICIT:
                existing=sid in self.dest.ids(ns)
                same=bool(definitions) and sorted(json.dumps(row,sort_keys=True) for _,row in definitions)==sorted(json.dumps(fields(row),sort_keys=True) for _,row in self.dest.group(ns,sid))
                if same and ns in {'block','zone'}:same=self.identical_graph(ns,sid)
                target=sid if not existing or same else unique_id(self.dest,ns,sid,self.source_tag+ns+sid+self.dest.operation)
                explicit=self.op.get('id_mappings',{}).get(ns,{}).get(sid)
                if explicit:target=explicit if isinstance(explicit,str) else explicit['id']
                self.maps[ns][sid]=target
                # networks.txt owns an explicit record; other implicit IDs live
                # in records imported through their actual owner.
                if ns=='network':
                    for name,row in definitions:
                        if name=='networks.txt':self.append(name,{**row,'network_id':target})
                self.dest.crosswalk(ns,sid,target,'remapped' if target!=sid else 'reused' if existing else 'imported')
                return target
            mapped=[(name,self.mapped_row(name,row,key)) for name,row in definitions]
            owned=[(name,self.mapped_row(name,row,key)) for name,col in OWNED.get(ns,[]) for row in self.source.select(name,col,[sid])]
            explicit=self.op.get('id_mappings',{}).get(ns,{}).get(sid)
            requested=explicit if isinstance(explicit,str) else explicit.get('id') if explicit else sid
            if not isinstance(requested,str) or not requested:raise EditConflict('An ID mapping must specify a non-empty string',namespace=ns,id=sid)
            existing=self.dest.group(ns,requested)
            if ns=='agency':
                stripped=lambda row:{col:value for col,value in fields(row).items() if col!='agency_id' and value}
                if not explicit:
                    same=[row for row in self.dest.rows('agency.txt') if stripped(row)==stripped(mapped[0][1])]
                    if same:
                        target=same[0].get('agency_id','');self.maps[ns][sid]=target
                        self.dest.crosswalk(ns,sid,target,'reused');return target
                if not existing and any(not row.get('agency_id') for row in self.dest.rows('agency.txt')):
                    raise EditConflict('Adding a different agency requires explicit IDs on the existing destination agency and routes.',source_id=sid)
            def normalize(items):
                result=[]
                for name,record in items:
                    item=fields(record)
                    for own_name,col in ENTITIES[ns]+OWNED.get(ns,[]):
                        if name==own_name and col in item:item[col]='@id'
                    result.append((name,json.dumps({key:value for key,value in item.items() if value!=''},sort_keys=True)))
                return sorted(result)
            existing_owned=[(name,row) for name,col in OWNED.get(ns,[]) for row in self.dest.select(name,col,[requested])]
            compatible=bool(existing) and normalize(mapped+owned)==normalize(existing+existing_owned)
            force_separate=ns=='route' and bool(existing)
            if force_separate and explicit:raise EditConflict('A separate route entry cannot use an existing destination route ID. Choose attachment or a new ID.',source_id=sid,destination_id=requested)
            reuse_explicit=isinstance(explicit,dict) and explicit.get('reuse_existing') is True
            if existing and explicit and not compatible and (ns in {'trip','service','shape','location_group'} or not reuse_explicit):
                raise EditConflict('Explicit ID mapping conflicts with destination records',namespace=ns,source_id=sid,destination_id=requested,
                                   source_records=mapped[:10],destination_records=[(name,fields(row)) for name,row in existing[:10]])
            # GTFS shares one ID space between stops, location groups and zones.
            cross_collision=ns in {'stop','location','location_group'} and any(requested in self.dest.ids(other) for other in {'stop','location','location_group'}-{ns})
            if cross_collision and explicit:raise EditConflict('Explicit mapping collides with another location namespace',id=requested)
            reuse=bool(existing) and (compatible or reuse_explicit) and not force_separate
            target=requested if reuse or (not existing and not cross_collision) else unique_id(self.dest,ns,sid,self.source_tag+ns+sid+self.dest.operation)
            self.maps[ns][sid]=target
            if reuse:
                self.dest.crosswalk(ns,sid,target,'reused' if compatible else 'explicit_reuse',compatible=compatible)
                return target
            for name,row in mapped+owned:
                record=dict(row)
                for own_name,col in ENTITIES[ns]+OWNED.get(ns,[]):
                    if name==own_name and col in record:record[col]=target
                if name=='locations.geojson':
                    feature=json.loads(record['feature']);feature['id']=target;record['feature']=encode(feature)
                self.append(name,record)
            self.dest.crosswalk(ns,sid,target,'remapped' if target!=sid else 'imported',collision=bool(existing or cross_collision))
            if existing or cross_collision:self.notices.append({'kind':'resolved_id_collision','namespace':ns,'source_id':sid,'destination_id':target})
            return target
        finally:self.visiting.discard(key)

    def identical_graph(self,namespace,value):
        def collect(store):
            pending=[(namespace,value)];seen=set();records=[]
            while pending:
                ns,sid=pending.pop()
                if (ns,sid) in seen:continue
                seen.add((ns,sid))
                items=store.group(ns,sid)+[(name,row) for name,col in OWNED.get(ns,[]) for row in store.select(name,col,[sid])]
                for name,row in items:
                    record=fields(row);records.append((name,json.dumps({key:value for key,value in record.items() if value!=''},sort_keys=True)))
                    pending.extend((other,target) for _,other,target in references(name,record))
            return sorted(records),seen
        source_records,seen=collect(self.source);destination_records,_=collect(self.dest)
        for ns,sid in seen:
            explicit=self.op.get('id_mappings',{}).get(ns,{}).get(sid)
            requested=explicit if isinstance(explicit,str) else explicit.get('id',sid) if explicit else sid
            if self.maps[ns].get(sid,sid)!=sid or requested!=sid:return False
        return source_records==destination_records

    def append(self,name,record):
        self.dest.ensure(name,list(record),self.source.meta.get(name))
        keys=KEYS.get(name,tuple(record))
        if len(keys)==1 and not record.get(keys[0]):keys=tuple(record)
        keys=[key for key in keys if key in self.dest.columns(name)]
        if keys:
            from .editor_store import quote
            rows=list(self.dest.rows(name,' AND '.join(quote(key)+'=?' for key in keys),[record.get(key,'') for key in keys]))
            for row in rows:
                if all(row.get(key,'')==record.get(key,'') for key in set(fields(row))|set(record)):return
            if rows:raise EditConflict('Imported optional records conflict after ID mapping',file=name,key={key:record.get(key,'') for key in keys},source=record,destination=fields(rows[0]))
        self.dest.add(name,record,origin=self.origin)

    def run(self):
        active,known=services(self.source,strict=True)
        self.actual_services=active
        route_ids=set(self.op.get('route_ids',[]));sids=set(self.op.get('service_ids',[]))
        if not route_ids or route_ids-self.source.ids('route'):raise EditConflict('Select exact source route IDs')
        if sids-known:raise EditConflict('Unknown source service IDs',service_ids=sorted(sids-known))
        trip_ids=set(self.op.get('trip_ids',[]))
        if trip_ids-self.source.ids('trip'):raise EditConflict('Unknown source trip IDs')
        candidates=[row for row in self.source.select('trips.txt','route_id',route_ids) if (not sids or row['service_id'] in sids) and (not trip_ids or row['trip_id'] in trip_ids)]
        if not candidates:raise EditConflict('No source trips match these routes and schedules')
        if trip_ids-{row['trip_id'] for row in candidates}:raise EditConflict('Some selected source trips are outside the selected routes/services',trip_ids=sorted(trip_ids-{row['trip_id'] for row in candidates}))
        for sid in {row['service_id'] for row in candidates}:
            requested=date_selection(self.op.get('dates',{}),active[sid]);selected=requested & active[sid]
            if requested-selected:self.notices.append({'kind':'not_operating_in_source','service_id':sid,'dates':sorted(requested-selected)})
            if selected:self.source_dates[sid]=selected
        candidates=[row for row in candidates if row['service_id'] in self.source_dates]
        if not candidates:raise EditConflict('The selected source schedules do not operate on any selected dates')
        self.selected_trips={row['trip_id'] for row in candidates}
        # A repeated exact source selection is a conflict, not an instruction to
        # append duplicate trip records. Deliberate parallel trips can be retained.
        signature=hashlib.sha256(json.dumps({'sha':self.source_tag,'routes':sorted(route_ids),'services':{sid:sorted(days) for sid,days in self.source_dates.items()},'route_choices':self.op.get('route_choices',{})},sort_keys=True).encode()).hexdigest()
        previous=self.dest.db.execute("SELECT operation FROM _crosswalk WHERE namespace='import_selection' AND source_id=?",(signature,)).fetchone()
        if previous and not self.op.get('allow_duplicates'):raise EditConflict('This source selection is already staged; review the earlier import',operation=previous[0])
        self.dest.crosswalk('import_selection',signature,signature,'selected')
        existing_limit=self.dest.db.execute(f'SELECT COALESCE(MAX(_editor_n),0) FROM {self.dest.table("trips.txt")}').fetchone()[0]
        for row in candidates:self.entity('trip',row['trip_id'])
        self.overlaps(candidates,existing_limit)
        # A fixed seed prevents optional transfers from expanding recursively
        # into an unrelated route network.
        seed={ns:set(mapping) for ns,mapping in self.maps.items()}
        extras=('route_networks.txt','stop_areas.txt','pathways.txt','transfers.txt','fare_rules.txt',
                'fare_leg_rules.txt','fare_leg_join_rules.txt','fare_transfer_rules.txt','attributions.txt','translations.txt')
        excluded=self.op.get('exclude_optional_rows',{})
        for name in extras:
            for row in self.source.rows(name):
                record=fields(row);refs=references(name,record)
                touches=any(value in (seed[ns] if ns in {'trip','route','stop'} else self.maps[ns]) for _,ns,value in refs)
                if name=='pathways.txt' and not touches:
                    # All pathways within a selected station remain connected,
                    # including entrances and boarding-area intermediary nodes.
                    for endpoint in ('from_stop_id','to_stop_id'):
                        cursor=record.get(endpoint);seen=set()
                        while cursor and cursor not in seen:
                            if cursor in seed['stop']:touches=True;break
                            seen.add(cursor);parent=next(self.source.select('stops.txt','stop_id',[cursor]),None)
                            cursor=parent.get('parent_station') if parent else None
                # Global fare rules apply to selected routes too. Scope the
                # legacy format explicitly; ambiguous v2 wildcards need review.
                global_fare=(name=='fare_rules.txt' and not record.get('route_id')) or (name=='fare_leg_rules.txt' and not record.get('network_id'))
                scoped_attribution=name=='attributions.txt' and not record.get('route_id') and not record.get('trip_id')
                if name=='translations.txt' and record.get('table_name')=='attributions' and record.get('record_id') in self.expanded_attributions:
                    for target in self.expanded_attributions[record['record_id']]:self.append(name,{**record,'record_id':target})
                    continue
                if not touches and not global_fare and not scoped_attribution:continue
                if row['_editor_line'] in excluded.get(name,[]):
                    self.notices.append({'kind':'explicit_optional_exclusion','file':name,'row':row['_editor_line']});continue
                outside=[(ns,value) for _,ns,value in refs if ns in {'trip','route'} and value not in seed[ns]]
                if outside:
                    self.notices.append({'kind':'optional_scope_exclusion','file':name,'row':row['_editor_line'],'unselected_references':outside});continue
                if name=='translations.txt' and not record.get('record_id'):
                    continue
                if name in {'fare_leg_rules.txt','fare_leg_join_rules.txt','fare_transfer_rules.txt'}:
                    blank=[col for col in record if ('network_id' in col or 'leg_group_id' in col) and not record[col]]
                    if blank:raise EditConflict('A wildcard fare rule could alter unrelated destination service. Map/scoped source fare rules or explicitly exclude this row.',file=name,row=row['_editor_line'],record=record)
                if scoped_attribution:
                    for rid,target_route in self.maps['route'].items():
                        sid=record.get('attribution_id','')
                        target=unique_id(self.dest,'attribution',sid or 'source-attribution',self.source_tag+rid+self.dest.operation)
                        item={**record,'attribution_id':target,'route_id':target_route,'agency_id':'','trip_id':''}
                        self.append(name,item);self.expanded_attributions[sid].append(target)
                        self.dest.crosswalk('attribution',sid,target,'remapped',scope_route=target_route)
                    self.notices.append({'kind':'scoped_attribution','file':name,'row':row['_editor_line'],'message':'Feed/agency-wide source attribution was scoped to the selected imported routes.'})
                elif global_fare and name=='fare_rules.txt':
                    for rid in sorted(seed['route']):self.append(name,{**self.mapped_row(name,record),'route_id':self.maps['route'][rid]})
                elif name in OWNERS and OWNERS[name][0] in {'pathway','attribution'} and record.get(OWNERS[name][1]):
                    self.entity(OWNERS[name][0],record[OWNERS[name][1]])
                else:self.append(name,self.mapped_row(name,record))
        # Licensing and field-value translations have no entity-ID dependency.
        # Copy only translations for values actually retained in imported rows.
        for row in self.source.rows('translations.txt'):
            if row.get('record_id') or not row.get('field_value'):continue
            table=row['table_name']+'.txt';column=row['field_name']
            if column in self.dest.columns(table) and row['table_name'] in TRANSLATIONS:
                first=TRANSLATIONS[row['table_name']][1]
                for record in self.dest.select(table,column,[row['field_value']]):
                    if record.get('_editor_origin')!=self.origin:continue
                    translated={**fields(row),'field_value':'','record_id':record.get(first,'')}
                    if row['table_name']=='stop_times':translated['record_sub_id']=record['stop_sequence']
                    if row['table_name']=='transfers':translated['record_sub_id']=record['to_stop_id']
                    self.append('translations.txt',translated)
        for row in self.source.rows('licenses.txt'):
            if row['_editor_line'] in excluded.get('licenses.txt',[]):
                self.notices.append({'kind':'explicit_optional_exclusion','file':'licenses.txt','row':row['_editor_line']});continue
            target=row.get('licensed_table_name','')
            if not target or target+'.txt' in self.dest.meta:
                # Different feed-wide licenses need an explicit operator decision.
                self.append('licenses.txt',fields(row))
        self.notices.append({'kind':'import_selection','source_sha256':self.source_tag,'route_ids':sorted(route_ids),
                             'trip_count':len(candidates),'dates':{sid:sorted(days) for sid,days in self.source_dates.items()}})
        return set().union(*self.source_dates.values())

    def overlaps(self,candidates,existing_limit):
        active,_=services(self.dest)
        routes={row['route_id']:row for row in self.dest.rows('routes.txt')}
        numbers={row.get('route_short_name') for rid,row in routes.items() if rid in self.maps['route'].values() and row.get('route_short_name')}
        graph=defaultdict(list)
        def signature(trip):
            calls=[]
            for row in self.dest.select('stop_times.txt','trip_id',[trip['trip_id']]):
                calls.append(tuple(row.get(col,'') for col in ('stop_sequence','stop_id','location_group_id','location_id','arrival_time','departure_time','pickup_type','drop_off_type')))
            return (trip.get('direction_id',''),trip.get('trip_headsign',''),tuple(sorted(calls)))
        for trip in self.dest.rows('trips.txt'):
            if trip['_editor_n']<=existing_limit and (trip['route_id'] in self.maps['route'].values() or routes.get(trip['route_id'],{}).get('route_short_name') in numbers):
                graph[signature(trip)].append(trip)
        total=0
        for source_trip in candidates:
            tid=self.maps['trip'][source_trip['trip_id']];trip=next(self.dest.select('trips.txt','trip_id',[tid]))
            for previous in graph.get(signature(trip),[]):
                if previous['trip_id']==tid:continue
                overlap=active[trip['service_id']]&active[previous['service_id']]
                if overlap:
                    total+=1
                    if total<=100:self.notices.append({'kind':'potential_duplicate_schedule','source_trip_id':source_trip['trip_id'],'imported_trip_id':tid,
                                                      'existing_trip_id':previous['trip_id'],'existing_route_id':previous['route_id'],'overlapping_dates':sorted(overlap)})
            if trip['_editor_n']>existing_limit:graph[signature(trip)].append(trip)
        if total:self.notices.append({'kind':'overlapping_schedule_count','count':total,'message':'Potential duplicates were reported; no parallel trips were removed.'})
