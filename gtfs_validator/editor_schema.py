"""GTFS editing relationships. Unknown extensions are retained and disclosed.

Reference: https://gtfs.org/documentation/schedule/reference/
Only registered reference fields are edited; equal text is never an ID match.
"""
ENTITIES = {
    'agency': [('agency.txt','agency_id')], 'route': [('routes.txt','route_id')],
    'trip': [('trips.txt','trip_id')], 'stop': [('stops.txt','stop_id')],
    'service': [('calendar.txt','service_id'),('calendar_dates.txt','service_id')],
    'shape': [('shapes.txt','shape_id')], 'level': [('levels.txt','level_id')],
    'network': [('networks.txt','network_id')], 'area': [('areas.txt','area_id')],
    'fare': [('fare_attributes.txt','fare_id')], 'fare_product': [('fare_products.txt','fare_product_id')],
    'fare_media': [('fare_media.txt','fare_media_id')], 'rider_category': [('rider_categories.txt','rider_category_id')],
    'timeframe_group': [('timeframes.txt','timeframe_group_id')],
    'leg_group': [('fare_leg_rules.txt','leg_group_id')],
    'location_group': [('location_groups.txt','location_group_id')],
    'location': [('locations.geojson','location_id')], 'booking_rule': [('booking_rules.txt','booking_rule_id')],
    'pathway': [('pathways.txt','pathway_id')], 'attribution': [('attributions.txt','attribution_id')],
    'zone': [('stops.txt','zone_id')], 'block': [('trips.txt','block_id')],
}
# Grouping IDs do not own the rows in which their values are defined.
IMPLICIT = {'zone','block','network','leg_group'}
OWNERS = {name:(ns,col) for ns,definitions in ENTITIES.items() if ns not in IMPLICIT
          for name,col in definitions}
OWNERS.update({'networks.txt':('network','network_id')})
OWNED = {'trip': [('stop_times.txt','trip_id'),('frequencies.txt','trip_id')],
         'location_group':[('location_group_stops.txt','location_group_id')]}
REFS = {
    'routes.txt': {'agency_id':'agency','network_id':'network'},
    'trips.txt': {'route_id':'route','service_id':'service','shape_id':'shape','block_id':'block'},
    'stops.txt': {'parent_station':'stop','level_id':'level','zone_id':'zone'},
    'stop_times.txt': {'trip_id':'trip','stop_id':'stop','location_group_id':'location_group','location_id':'location',
                       'pickup_booking_rule_id':'booking_rule','drop_off_booking_rule_id':'booking_rule'},
    'calendar_dates.txt': {'service_id':'service'},
    'frequencies.txt': {'trip_id':'trip'},
    'transfers.txt': {'from_stop_id':'stop','to_stop_id':'stop','from_route_id':'route','to_route_id':'route',
                      'from_trip_id':'trip','to_trip_id':'trip'},
    'pathways.txt': {'from_stop_id':'stop','to_stop_id':'stop'},
    'fare_attributes.txt': {'agency_id':'agency'},
    'fare_rules.txt': {'fare_id':'fare','route_id':'route','origin_id':'zone','destination_id':'zone','contains_id':'zone'},
    'timeframes.txt': {'service_id':'service'},
    'fare_products.txt': {'fare_media_id':'fare_media','rider_category_id':'rider_category'},
    'fare_leg_rules.txt': {'network_id':'network','from_area_id':'area','to_area_id':'area',
                          'from_timeframe_group_id':'timeframe_group','to_timeframe_group_id':'timeframe_group','fare_product_id':'fare_product'},
    'fare_leg_join_rules.txt': {'from_network_id':'network','to_network_id':'network','from_stop_id':'stop','to_stop_id':'stop'},
    'fare_transfer_rules.txt': {'from_leg_group_id':'leg_group','to_leg_group_id':'leg_group','fare_product_id':'fare_product'},
    'stop_areas.txt': {'stop_id':'stop','area_id':'area'},
    'route_networks.txt': {'route_id':'route','network_id':'network'},
    'location_group_stops.txt': {'location_group_id':'location_group','stop_id':'stop'},
    'booking_rules.txt': {'prior_notice_service_id':'service'},
    'attributions.txt': {'agency_id':'agency','route_id':'route','trip_id':'trip'},
}
KEYS = {
    'routes.txt':('route_id',), 'trips.txt':('trip_id',), 'stops.txt':('stop_id',),
    'agency.txt':('agency_id',), 'calendar.txt':('service_id',),
    'calendar_dates.txt':('service_id','date'), 'stop_times.txt':('trip_id','stop_sequence'),
    'shapes.txt':('shape_id','shape_pt_sequence'), 'frequencies.txt':('trip_id','start_time'),
    'transfers.txt':('from_stop_id','to_stop_id','from_route_id','to_route_id','from_trip_id','to_trip_id'),
    'route_networks.txt':('route_id',), 'stop_areas.txt':('stop_id','area_id'),
    'location_group_stops.txt':('location_group_id','stop_id'),
    'fare_products.txt':('fare_product_id','rider_category_id','fare_media_id'),
    'timeframes.txt':('timeframe_group_id','start_time','end_time','service_id'),
    'fare_leg_rules.txt':('network_id','from_area_id','to_area_id','from_timeframe_group_id','to_timeframe_group_id','fare_product_id'),
    'fare_leg_join_rules.txt':('from_network_id','to_network_id','from_stop_id','to_stop_id'),
    'fare_transfer_rules.txt':('from_leg_group_id','to_leg_group_id','fare_product_id','transfer_count','duration_limit'),
    'translations.txt':('table_name','field_name','language','record_id','record_sub_id','field_value'),
    'licenses.txt':('licensed_table_name',),
    'networks.txt':('network_id',),
}
for namespace,definitions in ENTITIES.items():
    if namespace not in IMPLICIT:
        for name,col in definitions: KEYS.setdefault(name,(col,))
KNOWN = set(KEYS) | set(REFS) | {name for definitions in ENTITIES.values() for name,_ in definitions} | {'feed_info.txt','fare_rules.txt','fare_leg_rules.txt'}
TRANSLATIONS = {name.removesuffix('.txt'):(ns,col) for name,(ns,col) in OWNERS.items()}
TRANSLATIONS.update({'stop_times':('trip','trip_id'),'frequencies':('trip','trip_id'),
                     'transfers':('stop','from_stop_id'),'fare_rules':('fare','fare_id'),
                     'shapes':('shape','shape_id'),'calendar_dates':('service','service_id')})


def references(name, row):
    result = [(field,ns,row[field]) for field,ns in REFS.get(name,{}).items() if row.get(field)]
    if name == 'translations.txt':
        table = row.get('table_name','')
        if row.get('record_id') and table in TRANSLATIONS:
            result.append(('record_id',TRANSLATIONS[table][0],row['record_id']))
        if row.get('record_sub_id') and table in {'transfers','fare_rules'}:
            result.append(('record_sub_id','stop' if table=='transfers' else 'route',row['record_sub_id']))
    return result
