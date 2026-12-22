"""Streaming inventory for a single edited-export audit, without a browse DB.

The complete validators still read the final ZIP. Browsing can build its richer
index on demand; an audit needs counts and dimension records, not millions of
JSON copies of stop times and shape points.
"""
from collections import Counter,defaultdict
import csv
import io
import zipfile

from .archive import MAX_MEMBER_BYTES,MAX_TOTAL_BYTES,is_unsafe_name
from .hastus_diagnostics import LOG_NAME,LOG_LIMIT,decode_log


class InspectionIndex:
    def __init__(self,path,progress=None):
        self.path=str(path);self.columns={};self.files=[];self.small_tables={}
        self.counts={};self.parents={};self.stop_trips=defaultdict(set)
        with zipfile.ZipFile(path) as archive:
            members=[info for info in archive.infolist() if not info.is_dir()]
            if sum(info.file_size for info in members)>MAX_TOTAL_BYTES:raise ValueError('Feed exceeds the browsing size limit')
            # Decode the log before scanning calls so only referenced stop IDs
            # need trip attribution. Keep the original log line numbers/text.
            from .hastus_diagnostics import parse_message
            if LOG_NAME in archive.namelist():
                if archive.getinfo(LOG_NAME).file_size>LOG_LIMIT:raise ValueError('HASTUS export log exceeds the 8 MB browsing limit')
                text,encoding,warning=decode_log(archive.read(LOG_NAME))
                log=[{'line_number':i+1,'message':line} for i,line in enumerate(text.splitlines())]
                self.small_tables[LOG_NAME]=log
                wanted_stops={entry['stop_id'] for entry in (parse_message(row['message'],row['line_number']) for row in log) if entry.get('stop_id')}
                log_meta={'encoding':encoding,'warning':warning}
            else:wanted_stops=set();log_meta={}
            for info in members:
                name=info.filename;member={'name':name,'bytes':info.file_size};self.files.append(member)
                if not name.endswith('.txt') or is_unsafe_name(name):continue
                if info.file_size>MAX_MEMBER_BYTES:raise ValueError('GTFS table exceeds the browsing size limit')
                if name==LOG_NAME:
                    member['text_log']=log_meta;self.columns[name]=['line_number','message'];self.counts[name]=len(self.small_tables[name]);continue
                if progress:progress('Reading validation inventory: '+name)
                with archive.open(info) as raw:
                    reader=csv.reader(io.TextIOWrapper(raw,encoding='utf-8-sig',newline=''))
                    headers=next(reader,[]);self.columns[name]=headers
                    if name not in {'stop_times.txt','shapes.txt'}:
                        continue
                    positions={key.strip():i for i,key in enumerate(headers)}
                    parent=positions.get('trip_id' if name=='stop_times.txt' else 'shape_id');stop=positions.get('stop_id')
                    counts=Counter();total=0
                    for values in reader:
                        if not values:continue
                        total+=1
                        key=values[parent].strip() if parent is not None and parent<len(values) else ''
                        if key:counts[key]+=1
                        # FeedIndex stores raw JSON values for stop attribution.
                        # Match those semantics, while parent keys are stripped.
                        if name=='stop_times.txt' and stop is not None and stop<len(values) and values[stop] in wanted_stops:self.stop_trips[values[stop]].add(key)
                        if progress and total%250000==0:progress(f'Reading validation inventory: {name}: {total:,} rows')
                    self.counts[name]=total;self.parents[name]=dict(counts)
            for name in self.columns:
                if name in self.counts:continue
                if name in {'routes.txt','trips.txt','stops.txt'}:
                    rows=self.rows(name);self.counts[name]=len(rows)
                    self.small_tables[name]=[{str(key).strip():str(value or '').strip() for key,value in row.items()} for row in rows]
                else:
                    with archive.open(name) as raw:
                        self.counts[name]=sum(1 for _ in csv.DictReader(io.TextIOWrapper(raw,encoding='utf-8-sig',newline='')))
        self.stops={row.get('stop_id',''):row for row in self.small_tables.get('stops.txt',[])}

    def rows(self,name):
        if name not in self.columns:raise KeyError(name)
        if name in self.small_tables:return self.small_tables[name]
        with zipfile.ZipFile(self.path) as archive,archive.open(name) as raw:
            return list(csv.DictReader(io.TextIOWrapper(raw,encoding='utf-8-sig',newline='')))
