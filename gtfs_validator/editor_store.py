"""Disk-backed, row-preserving staging store. ZIP inputs are never written."""
from collections import Counter
import csv
import codecs
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import stat
import struct
import zipfile

from .editor_schema import KNOWN, ENTITIES, OWNERS, REFS, KEYS, references


def quote(value): return '"'+value.replace('"','""')+'"'
def encode(value): return json.dumps(value,ensure_ascii=False,separators=(',',':'))
def fields(row): return {key:value for key,value in dict(row).items() if not key.startswith('_editor_')}
class Record(dict):
    def __getitem__(self,key):
        return tuple(self.values())[key] if isinstance(key,int) else super().__getitem__(key)
def sha256(path):
    result=hashlib.sha256()
    with open(path,'rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): result.update(block)
    return result.hexdigest()


class EditConflict(ValueError):
    def __init__(self,message,**details): super().__init__(message); self.details=details


class Store:
    def __init__(self,path):
        self.path=Path(path)
        self.db=sqlite3.connect(self.path)
        self.db.row_factory=lambda cursor,row:Record(zip((item[0] for item in cursor.description),row))
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA cache_size=-32768')
        self.db.execute('CREATE TABLE IF NOT EXISTS _meta (name TEXT PRIMARY KEY, value TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS _changes (seq INTEGER PRIMARY KEY, operation TEXT, file TEXT, row_id INTEGER, before TEXT, after TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS _crosswalk (operation TEXT, namespace TEXT, source_id TEXT, destination_id TEXT, action TEXT, details TEXT)')
        self.meta={row['name']:json.loads(row['value']) for row in self.db.execute('SELECT * FROM _meta')}
        self.operation=''

    def close(self): self.db.commit(); self.db.close()
    def save_meta(self,name,value):
        self.meta[name]=value
        self.db.execute('INSERT OR REPLACE INTO _meta VALUES (?,?)',(name,encode(value)))
    def table(self,name): return quote(self.meta[name]['table'])
    def columns(self,name): return self.meta.get(name,{}).get('columns',[])
    def exists(self,name): return name in self.meta
    def ensure(self,name,columns,template=None):
        columns=list(dict.fromkeys(columns))
        if any(col.startswith('_editor_') or not col for col in columns):
            raise EditConflict('Unsupported or empty CSV header',file=name)
        if not self.exists(name):
            key='data_'+str(len(self.meta))
            self.db.execute(f'CREATE TABLE {quote(key)} (_editor_n INTEGER PRIMARY KEY AUTOINCREMENT, _editor_origin TEXT, _editor_line INTEGER'+''.join(', '+quote(col)+" TEXT NOT NULL DEFAULT ''" for col in columns)+')')
            item={'table':key,'columns':columns,'headers':columns[:],'encoding':'utf-8','eol':'\r\n'}
            if template:
                item.update({k:template[k] for k in ('encoding','eol') if k in template})
                labels=dict(zip(template.get('columns',[]),template.get('headers',[])))
                item['headers']=[labels.get(col,col) for col in columns]
            self.save_meta(name,item)
        missing=[col for col in columns if col not in self.columns(name)]
        if missing:
            item=dict(self.meta[name]);item['columns']=item['columns']+missing;item['headers']=item['headers']+missing
            for col in missing:self.db.execute(f'ALTER TABLE {self.table(name)} ADD COLUMN {quote(col)} TEXT NOT NULL DEFAULT \'\'')
            self.save_meta(name,item)
    def rows(self,name,where='',args=()):
        if not self.exists(name):return iter(())
        return iter(self.db.execute(f'SELECT * FROM {self.table(name)}'+(' WHERE '+where if where else '')+' ORDER BY _editor_n',args))
    def values(self,name):
        """Ordered field tuples for CSV writing and full serialized-field checks."""
        if not self.exists(name):return
        cursor=self.db.cursor();cursor.row_factory=None
        try:
            yield from cursor.execute('SELECT '+','.join(map(quote,self.columns(name)))+f' FROM {self.table(name)} ORDER BY _editor_n')
        finally:cursor.close()
    def select(self,name,col,values):
        if col not in self.columns(name):return iter(())
        values=list(values)
        if not values:return iter(())
        # Avoid SQLite's parameter limit on large route/trip selections.
        if len(values)>500:
            def batches():
                for start in range(0,len(values),500):yield from self.select(name,col,values[start:start+500])
            return batches()
        return self.rows(name,quote(col)+' IN ('+','.join('?' for _ in values)+')',values)
    def distinct(self,name,col):
        if col not in self.columns(name):return set()
        return {row[0] for row in self.db.execute(f'SELECT DISTINCT {quote(col)} FROM {self.table(name)} WHERE {quote(col)}<>\'\'')}
    def count(self,name):return self.db.execute(f'SELECT COUNT(*) FROM {self.table(name)}').fetchone()[0] if self.exists(name) else 0
    def log(self,name,number,before,after):
        if self.operation:self.db.execute('INSERT INTO _changes(operation,file,row_id,before,after) VALUES (?,?,?,?,?)',(self.operation,name,number,encode(before) if before is not None else None,encode(after) if after is not None else None))
    def add(self,name,row,origin=None,line=None):
        row=fields(row);self.ensure(name,list(row))
        cols=self.columns(name)
        values=[row.get(col,'') for col in cols]
        number=self.db.execute(f'INSERT INTO {self.table(name)} (_editor_origin,_editor_line,'+','.join(map(quote,cols))+') VALUES ('+','.join('?' for _ in range(len(cols)+2))+')',[origin or 'edit:'+self.operation,line,*values]).lastrowid
        self.log(name,number,None,dict(zip(cols,values)))
        return number
    def update(self,name,record,updates):
        self.ensure(name,list(updates))
        before=fields(record);after={**before,**updates}
        if all(before.get(key,'')==value for key,value in updates.items()):return
        self.db.execute(f'UPDATE {self.table(name)} SET '+','.join(quote(col)+'=?' for col in updates)+', _editor_origin=? WHERE _editor_n=?',list(updates.values())+['edit:'+self.operation,record['_editor_n']])
        self.log(name,record['_editor_n'],before,after)
    def delete(self,name,record):
        self.log(name,record['_editor_n'],fields(record),None)
        self.db.execute(f'DELETE FROM {self.table(name)} WHERE _editor_n=?',(record['_editor_n'],))
    def group(self,namespace,value):
        return [(name,row) for name,col in ENTITIES[namespace] for row in self.select(name,col,[value])]
    def ids(self,namespace):
        result=set()
        for name,col in ENTITIES[namespace]:result.update(self.distinct(name,col))
        if namespace=='network' and not self.exists('networks.txt') and not self.exists('route_networks.txt'):result.update(self.distinct('routes.txt','network_id'))
        return result
    def crosswalk(self,namespace,source,target,action,**details):
        self.db.execute('INSERT INTO _crosswalk VALUES (?,?,?,?,?,?)',(self.operation,namespace,source,target,action,encode(details)))


def load_archive(path,database,origin='destination',progress=None):
    path=Path(path).expanduser().resolve()
    if progress:progress('Checking the original ZIP fingerprint',None)
    before=sha256(path);store=Store(database)
    metadata=[];limitations=[]
    try:
        with zipfile.ZipFile(path) as archive:
            infos=archive.infolist();names=[info.filename for info in infos]
            if len(names)!=len(set(names)):raise EditConflict('ZIP contains duplicate member names')
            if any('/' in name or '\\' in name or name in {'.','..'} for name in names):raise EditConflict('Editing requires a root-level GTFS ZIP layout')
            if sum(item.file_size for item in infos)>12*1024**3:raise EditConflict('The export exceeds the 12 GiB editing limit')
            for position,info in enumerate(infos):
                if info.flag_bits&1 or stat.S_ISLNK(info.external_attr>>16):raise EditConflict('Encrypted or symbolic-link ZIP members cannot be edited',file=info.filename)
                name=info.filename
                metadata.append({'name':name,'bytes':info.file_size})
                if progress:progress('Reading '+name,0)
                if name not in KNOWN:
                    # Reading to EOF verifies the member CRC, including unknown
                    # files. Known tables get the same CRC check during parsing.
                    with archive.open(info) as raw:
                        while raw.read(1024*1024):
                            if progress:progress('Checking '+name,100*raw.tell()/max(1,info.file_size))
                    limitations.append({'file':name,'message':'Unrecognized member retained byte-for-byte; its relationships cannot be certified or imported automatically.'})
                    continue
                if name=='locations.geojson':
                    data=json.loads(archive.read(name).decode('utf-8-sig'))
                    if data.get('type')!='FeatureCollection':raise EditConflict('locations.geojson is not a FeatureCollection')
                    store.ensure(name,['location_id','feature'])
                    item=dict(store.meta[name]);item['geojson']={key:value for key,value in data.items() if key!='features'};store.save_meta(name,item)
                    for line,feature in enumerate(data.get('features',[]),1):store.add(name,{'location_id':str(feature['id']),'feature':encode(feature)},origin,line)
                    continue
                with archive.open(name) as raw:sample=raw.read(65536)
                encoding='utf-8-sig' if sample.startswith(b'\xef\xbb\xbf') else 'utf-8'
                try:codecs.getincrementaldecoder(encoding)().decode(sample,final=info.file_size<=len(sample))
                except UnicodeDecodeError:encoding='cp1252'
                eol='\r\n' if b'\r\n' in sample else '\n'
                with archive.open(name) as raw:
                    reader=csv.reader(io.TextIOWrapper(raw,encoding=encoding,newline=''))
                    headers=next(reader,[]);columns=[col.strip() for col in headers]
                    if not columns or len(set(columns))!=len(columns):raise EditConflict('Missing or duplicate CSV headers',file=name)
                    store.ensure(name,columns,{'headers':headers,'encoding':encoding,'eol':eol})
                    known_ids=set(REFS.get(name,{}))|set(KEYS.get(name,()))|{'direction_id','record_id','record_sub_id'}
                    known_ids.update(col for definitions in ENTITIES.values() for table,col in definitions if table==name)
                    for column in columns:
                        if column.endswith('_id') and column not in known_ids:
                            limitations.append({'file':name,'field':column,'message':'Unregistered ID-like column retained unchanged; its relationship semantics are not assumed.'})
                    cols=store.columns(name)
                    sql=f'INSERT INTO {store.table(name)} (_editor_origin,_editor_line,'+','.join(map(quote,cols))+') VALUES ('+','.join('?' for _ in range(len(cols)+2))+')'
                    batch=[];inserted=0
                    for line,values in enumerate(reader,2):
                        if not values:continue
                        if len(values)!=len(cols):raise EditConflict('CSV row has a different field count from its header',file=name,row=line)
                        batch.append([origin,line,*values])
                        if len(batch)>=5000:
                            store.db.executemany(sql,batch);inserted+=len(batch);batch=[]
                            if progress:progress(f'Reading {name}: {inserted:,} rows',min(99,100*raw.tell()/max(1,info.file_size)))
                    if batch:store.db.executemany(sql,batch);inserted+=len(batch)
                    if progress:progress(f'Read {name}: {inserted:,} rows',100)
                keys=[col for col in KEYS.get(name,()) if col in columns]
                if len(keys)>1:
                    if progress:progress('Indexing '+name+' for duplicate and record checks',None)
                    store.db.execute(f'CREATE INDEX {quote(store.meta[name]["table"]+"_key")} ON {store.table(name)} ('+','.join(map(quote,keys))+')')
                for col in columns:
                    if col.endswith('_id') or col in {'parent_station','record_id','table_name'}:
                        if len(keys)>1 and col==keys[0]:continue
                        if progress:progress(f'Indexing {name}: {col}',None)
                        store.db.execute(f'CREATE INDEX {quote(store.meta[name]["table"]+"_"+str(columns.index(col)))} ON {store.table(name)} ({quote(col)})')
        store.db.commit()
        if progress:progress('Confirming that the original ZIP is unchanged',None)
        if sha256(path)!=before:raise EditConflict('Input changed while opening the editor')
        return {'path':str(path),'sha256':before,'members':metadata,'limitations':limitations}
    finally:store.close()


def write_archive(store,original,output):
    touched={row[0] for row in store.db.execute('SELECT DISTINCT file FROM _changes')}
    with zipfile.ZipFile(original) as source,zipfile.ZipFile(output,'x',compression=zipfile.ZIP_DEFLATED) as target:
        target.comment=source.comment
        originals={item.filename:item for item in source.infolist()}
        for name in list(originals)+[item for item in store.meta if item not in originals]:
            if store.meta.get(name,{}).get('omit'):continue
            info=zipfile.ZipInfo(name,date_time=originals[name].date_time if name in originals else (2000,1,1,0,0,0))
            info.create_system=3;info.external_attr=(stat.S_IFREG|0o644)<<16;info.compress_type=zipfile.ZIP_DEFLATED
            if name in originals:info.comment=originals[name].comment
            if name in originals:
                info.internal_attr=originals[name].internal_attr
                extra=originals[name].extra;kept=[]
                while len(extra)>=4:
                    kind,length=struct.unpack('<HH',extra[:4]);chunk=extra[:4+length]
                    if len(chunk)!=4+length:break
                    if kind in {0x5455,0x000a}:kept.append(chunk) # timestamps only; no legacy modes
                    extra=extra[4+length:]
                info.extra=b''.join(kept)
            with target.open(info,'w',force_zip64=True) as raw:
                if name in originals and name not in touched:
                    with source.open(name) as incoming:
                        for block in iter(lambda:incoming.read(1024*1024),b''):raw.write(block)
                elif name=='locations.geojson':
                    data={**store.meta[name].get('geojson',{'type':'FeatureCollection'}),'features':[json.loads(row['feature']) for row in store.rows(name)]}
                    raw.write(encode(data).encode('utf-8'))
                else:
                    item=store.meta[name]
                    with io.TextIOWrapper(raw,encoding=item['encoding'],newline='') as text:
                        writer=csv.writer(text,lineterminator=item['eol']);writer.writerow(item['headers'])
                        writer.writerows(store.values(name))
