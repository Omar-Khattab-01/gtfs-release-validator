"""Preserve destination CSV record bytes and untouched field spellings."""
import codecs
import csv
import io
import json

from .editor_store import EditConflict,fields


def records(raw,encoding):
    """CSV logical records, including their exact original physical lines."""
    pending=[];first=True;position=raw.tell();bom=raw.read(3)==codecs.BOM_UTF8;raw.seek(position)
    def lines(text):
        for line in text:
            pending.append(line);yield line
    with io.TextIOWrapper(raw,encoding=encoding,newline='') as text:
        for values in csv.reader(lines(text)):
            spelling=''.join(pending);pending.clear()
            data=spelling.encode('utf-8' if encoding=='utf-8-sig' else encoding)
            if first and bom and encoding=='utf-8-sig':data=codecs.BOM_UTF8+data
            first=False
            yield values,data,spelling


def tokens(record):
    ending='\r\n' if record.endswith('\r\n') else record[-1:] if record.endswith(('\r','\n')) else ''
    body=record[:-len(ending)] if ending else record
    result=[];start=0;quoted=False;i=0
    while i<len(body):
        char=body[i]
        if char=='"':
            if quoted:
                if i+1<len(body) and body[i+1]=='"':i+=2;continue
                quoted=False
            elif i==start:quoted=True
        if char==',' and not quoted:result.append(body[start:i]);start=i+1
        i+=1
    result.append(body[start:]);return result,ending


def field(value,quoted=False,single=False):
    if quoted or any(char in value for char in ',"\r\n') or single and not value:
        return '"'+value.replace('"','""')+'"'
    return value


def plan(store,name):
    original=store.meta[name].get('original_rows',0);changes={}
    for row in store.db.execute('SELECT row_id,before FROM _changes AS c WHERE file=? AND row_id<=? AND seq=(SELECT MIN(seq) FROM _changes WHERE file=c.file AND row_id=c.row_id)',(name,original)):
        current=next(store.rows(name,'_editor_n=?',(row['row_id'],)),None)
        after=fields(current) if current is not None else None
        before=json.loads(row['before']) if row['before'] else None
        if after!=before:changes[row['row_id']]=after
    additions=store.db.execute(f'SELECT COUNT(*) FROM {store.table(name)} WHERE _editor_n>?',(original,)).fetchone()[0]
    return original,changes,additions


def csv_bytes(store,archive,name):
    item=store.meta[name];encoding=item['encoding'];codec='utf-8' if encoding=='utf-8-sig' else encoding
    original,changes,additions=plan(store,name);columns=item['columns'];headers=item['headers'];eol=item['eol'];hints=[];last_ended=True
    if name in archive.namelist():
        with archive.open(name) as raw:
            source=records(raw,encoding);old_headers,data,spelling=next(source)
            if headers[:len(old_headers)]!=old_headers:raise EditConflict('Existing CSV columns cannot be reordered or renamed implicitly',file=name)
            if headers==old_headers:yield data
            else:
                parts,ending=tokens(spelling)
                prefix=codecs.BOM_UTF8 if encoding=='utf-8-sig' and data.startswith(codecs.BOM_UTF8) else b''
                yield prefix+(','.join(parts+[field(value) for value in headers[len(parts):]])+ending).encode(codec)
            last_ended=spelling.endswith(('\r','\n'))
            for number,(values,data,spelling) in enumerate(source,1):
                if not hints:hints=[part.startswith('"') for part in tokens(spelling)[0]]
                if number in changes and changes[number] is None:continue
                after=changes.get(number)
                if after is None and headers==old_headers:
                    yield data;last_ended=spelling.endswith(('\r','\n'));continue
                parts,ending=tokens(spelling)
                for index,column in enumerate(columns):
                    value=after.get(column,'') if after is not None else values[index] if index<len(values) else ''
                    if index>=len(parts):parts.append(field(value,hints[index] if index<len(hints) else False,single=len(columns)==1))
                    elif value!=values[index]:parts[index]=field(value,parts[index].startswith('"'),single=len(columns)==1)
                yield (','.join(parts)+ending).encode(codec);last_ended=bool(ending)
    else:
        data=','.join(field(value,single=len(headers)==1) for value in headers)+eol
        yield (codecs.BOM_UTF8 if encoding=='utf-8-sig' else b'')+data.encode(codec)
    if additions and not last_ended:yield eol.encode(codec)
    for row in store.rows(name,'_editor_n>?',(original,)):
        yield (','.join(field(row[column],hints[i] if i<len(hints) else False,single=len(columns)==1) for i,column in enumerate(columns))+eol).encode(codec)


def verify_csv(store,source,output,name):
    item=store.meta[name];encoding=item['encoding'];original,changes,additions=plan(store,name);count=0;preserved=0;fields_preserved=0;codec='utf-8' if encoding=='utf-8-sig' else encoding
    wanted=iter(store.values(name));separators=[]
    with output.open(name) as raw:
        actual=records(raw,encoding);header,header_bytes,header_text=next(actual)
        if header!=item['headers']:raise EditConflict('Output header differs from the staging store',file=name)
        def checked():
            nonlocal count
            result=next(actual,None);row=next(wanted,None)
            if result is None or row is None or tuple(result[0])!=row:raise EditConflict('Serialized row or field differs from staged data',file=name,row=count+2)
            count+=1;return result
        if name in source.namelist():
            with source.open(name) as incoming:
                previous=records(incoming,encoding);old_header,old_header_bytes,old_header_text=next(previous)
                if header==old_header and header_bytes!=old_header_bytes:
                    if original==0 and additions and not old_header_text.endswith(('\r','\n')) and header_bytes==old_header_bytes+item['eol'].encode(codec):separators.append(1)
                    else:raise EditConflict('Original header formatting changed',file=name)
                elif header!=old_header and tokens(header_text)[0][:len(old_header)]!=tokens(old_header_text)[0]:raise EditConflict('Original header field spelling changed',file=name)
                for number,(values,data,spelling) in enumerate(previous,1):
                    if number in changes and changes[number] is None:continue
                    result=checked()
                    separator=bool(number==original and additions and not spelling.endswith(('\r','\n')))
                    if number not in changes and header==old_header:
                        if result[1]==data:preserved+=1
                        elif separator and result[1]==data+item['eol'].encode(codec):separators.append(number+1)
                        else:raise EditConflict('Untouched CSV record bytes changed',file=name,original_record=number+1)
                    else:
                        before_tokens,old_ending=tokens(spelling);after_tokens,new_ending=tokens(result[2])
                        if new_ending!=old_ending:
                            if not separator or new_ending!=item['eol']:raise EditConflict('Original CSV record ending changed',file=name,original_record=number+1)
                            separators.append(number+1)
                        for index,value in enumerate(values):
                            if result[0][index]==value:
                                if before_tokens[index]!=after_tokens[index]:raise EditConflict('Untouched CSV field spelling changed',file=name,original_record=number+1,field=old_header[index])
                                fields_preserved+=1
                            elif before_tokens[index].startswith('"') and not after_tokens[index].startswith('"'):
                                raise EditConflict('Quoted field lost its quotation style',file=name,original_record=number+1,field=old_header[index])
        for _ in range(additions):checked()
        if next(actual,None) is not None or next(wanted,None) is not None:raise EditConflict('Output row count differs from staged data',file=name)
    return {'file':name,'content':'every row and field verified; untouched record bytes preserved','rows':count,'unchanged_records_byte_identical':preserved,'unchanged_fields_lexically_identical':fields_preserved,'record_separators_added_for_appended_rows':separators}


def geojson_bytes(store,archive,name):
    """Preserve untouched feature literals and the surrounding JSON document."""
    original,changes,additions=plan(store,name)
    if name not in archive.namelist():
        data={**store.meta[name].get('geojson',{'type':'FeatureCollection'}),'features':[json.loads(row['feature']) for row in store.rows(name)]}
        yield json.dumps(data,ensure_ascii=False,separators=(',',':')).encode('utf-8');return
    data=archive.read(name);text=data.decode('utf-8');decoder=json.JSONDecoder();position=1 if text.startswith('\ufeff') else 0
    def skip(index):
        while index<len(text) and text[index] in ' \t\r\n':index+=1
        return index
    position=skip(position)
    if text[position]!='{':raise EditConflict('Expected a GeoJSON object')
    position+=1;bounds=None
    while True:
        position=skip(position)
        if text[position]=='}':break
        key,end=decoder.raw_decode(text,position);position=skip(end)
        if text[position]!=':':raise EditConflict('Invalid GeoJSON object')
        start=skip(position+1);value,end=decoder.raw_decode(text,start)
        if key=='features':bounds=(start,end)
        position=skip(end)
        if text[position]==',':position+=1;continue
        break
    if bounds is None:raise EditConflict('GeoJSON has no features array')
    start,end=bounds;position=skip(start+1);spans=[];separators=[];prefix=text[start+1:position]
    while position<end-1 and text[position]!=']':
        left=position;value,right=decoder.raw_decode(text,left);spans.append((left,right))
        next_position=skip(right)
        if text[next_position]==',':
            position=skip(next_position+1);separators.append(text[right:position])
        else:position=next_position;break
    suffix=text[spans[-1][1]:end-1] if spans else ''
    separator=separators[0] if separators else ','
    kept=[]
    for number,(left,right) in enumerate(spans,1):
        if number in changes:
            if changes[number] is not None:kept.append(changes[number]['feature'])
        else:kept.append(text[left:right])
    kept.extend(row['feature'] for row in store.rows(name,'_editor_n>?',(original,)))
    yield (text[:start+1]+prefix+separator.join(kept)+suffix+text[end-1:]).encode('utf-8')


def serialization_plan(store,source):
    touched={row[0] for row in store.db.execute('SELECT DISTINCT file FROM _changes')};modified={}
    for name,item in store.meta.items():
        if item.get('omit') or name not in touched and name in source.namelist():continue
        original,changes,additions=plan(store,name)
        if name in source.namelist() and not changes and not additions and item.get('original_headers',item['headers'])==item['headers']:continue
        modified[name]=geojson_bytes(store,source,name) if name=='locations.geojson' else csv_bytes(store,source,name)
    return modified
