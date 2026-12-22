"""Copy ZIP members as stored, patching only payloads and required offsets.

No existing platform/permission metadata is normalized. Standard archives stay
standard; existing ZIP64 layouts and descriptor styles are retained.
"""
import struct
import zipfile
import zlib

from .editor_store import EditConflict

LIMIT=0xffffffff


def chunks(stream,length,size=1024*1024):
    if length<0:raise EditConflict('Overlapping or truncated ZIP entry')
    while length:
        data=stream.read(min(length,size))
        if not data:raise EditConflict('Truncated ZIP member or directory')
        length-=len(data);yield data


def extra64(extra,values):
    result=bytearray(extra);position=0
    while position+4<=len(result):
        kind,size=struct.unpack_from('<HH',result,position);start=position+4;end=start+size
        if end>len(result):raise EditConflict('Malformed ZIP extra field')
        if kind==1:
            if len(values)*8>size:raise EditConflict('ZIP64 extra field is too short')
            for i,value in enumerate(values):struct.pack_into('<Q',result,start+8*i,value)
            return bytes(result)
        position=end
    if values:raise EditConflict('Missing required ZIP64 extra field')
    return bytes(result)


def central(raw,crc,compressed,size,offset):
    result=bytearray(raw);old_c,old_u=struct.unpack_from('<LL',raw,20);old_o=struct.unpack_from('<L',raw,42)[0]
    for before,after in ((old_c,compressed),(old_u,size),(old_o,offset)):
        if before!=LIMIT and after>=LIMIT:raise EditConflict('This edit would require adding ZIP64 to the original packaging')
    struct.pack_into('<LLL',result,16,crc,LIMIT if old_c==LIMIT else compressed,LIMIT if old_u==LIMIT else size)
    struct.pack_into('<L',result,42,LIMIT if old_o==LIMIT else offset)
    n,e=struct.unpack_from('<HH',raw,28);values=[]
    if old_u==LIMIT:values.append(size)
    if old_c==LIMIT:values.append(compressed)
    if old_o==LIMIT:values.append(offset)
    if values:result[46+n:46+n+e]=extra64(result[46+n:46+n+e],values)
    return bytes(result)


def local(raw,crc,compressed,size):
    result=bytearray(raw);flags=struct.unpack_from('<H',raw,6)[0];old_crc,old_c,old_u=struct.unpack_from('<LLL',raw,14)
    for before,after in ((old_c,compressed),(old_u,size)):
        if before!=LIMIT and after>=LIMIT:raise EditConflict('This edit would require adding ZIP64 to the original entry')
    struct.pack_into('<L',result,14,0 if flags&8 and old_crc==0 else crc)
    struct.pack_into('<L',result,18,LIMIT if old_c==LIMIT else 0 if flags&8 and old_c==0 else compressed)
    struct.pack_into('<L',result,22,LIMIT if old_u==LIMIT else 0 if flags&8 and old_u==0 else size)
    if old_c==LIMIT or old_u==LIMIT:
        n,e=struct.unpack_from('<HH',raw,26);values=[]
        if old_u==LIMIT:values.append(size)
        if old_c==LIMIT:values.append(compressed)
        result[30+n:30+n+e]=extra64(result[30+n:30+n+e],values)
    return bytes(result)


class Layout:
    def __init__(self,path):
        self.path=path
        with zipfile.ZipFile(path) as archive,open(path,'rb') as raw:
            self.infos=archive.infolist();self.by_name={info.filename:info for info in self.infos};self.directory=archive.start_dir;self.central={};self.local={};self.ends={};self.descriptors={}
            raw.seek(self.directory)
            for info in self.infos:
                header=raw.read(46)
                if len(header)!=46 or header[:4]!=b'PK\x01\x02':raise EditConflict('Unsupported ZIP central directory')
                n,e,c=struct.unpack_from('<HHH',header,28);self.central[info.filename]=header+raw.read(n+e+c)
            self.central_end=raw.tell();self.trailer=raw.read()
            self.eocd=None
            for position in range(max(0,len(self.trailer)-65557),len(self.trailer)-21):
                if self.trailer[position:position+4]!=b'PK\x05\x06':continue
                if position+22+struct.unpack_from('<H',self.trailer,position+20)[0]==len(self.trailer):self.eocd=position;break
            if self.eocd is None:raise EditConflict('Cannot preserve this ZIP end-of-directory layout')
            disk,cd_disk,on_disk,total,cd_size,cd_offset=struct.unpack_from('<4H2L',self.trailer,self.eocd+4)
            if disk or cd_disk or on_disk!=total:raise EditConflict('Multi-volume ZIP editing is unsupported')
            self.zip64=self.eocd>=20 and self.trailer[self.eocd-20:self.eocd-16]==b'PK\x06\x07'
            if self.zip64:
                if self.trailer[:4]!=b'PK\x06\x06':raise EditConflict('Unsupported ZIP64 trailer layout')
                cd_offset=struct.unpack_from('<Q',self.trailer,48)[0]
            elif self.eocd:
                raise EditConflict('ZIP directory extensions cannot be preserved safely during editing')
            self.bias=self.directory-cd_offset
            physical=sorted(self.infos,key=lambda info:info.header_offset)
            self.physical=physical;self.prefix=physical[0].header_offset if physical else self.directory
            for number,info in enumerate(physical):
                end=physical[number+1].header_offset if number+1<len(physical) else self.directory;self.ends[info.filename]=end
                raw.seek(info.header_offset);header=raw.read(30)
                if header[:4]!=b'PK\x03\x04':raise EditConflict('Invalid original local ZIP header',file=info.filename)
                n,e=struct.unpack_from('<HH',header,26);header+=raw.read(n+e);self.local[info.filename]=header
                start=info.header_offset+len(header)+info.compress_size;raw.seek(start);tail=raw.read(min(24,end-start));descriptor=b''
                if info.flag_bits&8:
                    matched=[]
                    for signature in (b'PK\x07\x08',b''):
                        for fmt in ('<LLL','<LQQ'):
                            if fmt=='<LLL' and (info.compress_size>=LIMIT or info.file_size>=LIMIT):continue
                            value=signature+struct.pack(fmt,info.CRC,info.compress_size,info.file_size)
                            if tail.startswith(value):matched.append(value)
                    if not matched:raise EditConflict('Cannot preserve this ZIP data descriptor',file=info.filename)
                    descriptor=max(matched,key=len)
                self.descriptors[info.filename]=descriptor

    def trailer_bytes(self,directory,size,count):
        result=bytearray(self.trailer);position=self.eocd
        if self.zip64:
            struct.pack_into('<QQQQ',result,24,count,count,size,directory-self.bias)
            struct.pack_into('<Q',result,position-12,directory+size-self.bias)
        old_disk,old_total=struct.unpack_from('<HH',result,position+8);old_size,old_offset=struct.unpack_from('<LL',result,position+12)
        if not self.zip64 and (count>65535 or size>=LIMIT or directory-self.bias>=LIMIT):raise EditConflict('This edit would require adding ZIP64 to the original archive')
        struct.pack_into('<HHLL',result,position+8,65535 if self.zip64 and old_disk==65535 else count,65535 if self.zip64 and old_total==65535 else count,LIMIT if old_size==LIMIT else size,LIMIT if old_offset==LIMIT else directory-self.bias)
        return bytes(result)


def renamed(header,name,central_header=False):
    flags=struct.unpack_from('<H',header,8 if central_header else 6)[0]
    try:encoded=name.encode('utf-8' if flags&0x800 else 'cp437')
    except UnicodeEncodeError:flags|=0x800;encoded=name.encode('utf-8')
    base=46 if central_header else 30;at=28 if central_header else 26;n=struct.unpack_from('<H',header,at)[0]
    result=bytearray(header[:base]+encoded+header[base+n:]);struct.pack_into('<H',result,at,len(encoded));struct.pack_into('<H',result,8 if central_header else 6,flags)
    return bytes(result)


def write_preserved(original,output,modified,omitted=()):
    """modified maps member names to iterators yielding uncompressed bytes."""
    layout=Layout(original);offsets={};payloads={};omitted=set(omitted);new=[name for name in modified if name not in layout.by_name]
    with open(original,'rb') as incoming,open(output,'xb+') as outgoing:
        for data in chunks(incoming,layout.prefix):outgoing.write(data)
        template=layout.infos[0] if layout.infos else None
        if new and template is None:raise EditConflict('A destination entry is required as the packaging template')
        names=[info.filename for info in layout.physical]+new
        for name in names:
            if name in omitted:continue
            existing=name in layout.by_name;info=layout.by_name[name] if existing else template;offsets[name]=outgoing.tell()
            if name not in modified:
                incoming.seek(info.header_offset)
                for data in chunks(incoming,layout.ends[name]-info.header_offset):outgoing.write(data)
                payloads[name]=(info.CRC,info.compress_size,info.file_size);continue
            local_header=layout.local[info.filename] if existing else renamed(layout.local[info.filename],name)
            outgoing.write(local_header);start=outgoing.tell();crc=0;size=0;buffer=bytearray()
            # Respect the compression method and its recorded option flags.
            level=9 if info.flag_bits&2 else 1 if info.flag_bits&4 else 6
            compressor=zipfile._get_compressor(info.compress_type,level)
            def emit(data):
                nonlocal crc,size
                crc=zlib.crc32(data,crc);size+=len(data)
                outgoing.write(compressor.compress(data) if compressor else data)
            for data in modified[name]:
                buffer.extend(data)
                if len(buffer)>=1024*1024:emit(buffer);buffer.clear()
            if buffer:emit(buffer)
            if compressor:outgoing.write(compressor.flush())
            compressed=outgoing.tell()-start;end=outgoing.tell();outgoing.seek(offsets[name]);outgoing.write(local(local_header,crc,compressed,size));outgoing.seek(end)
            descriptor=layout.descriptors[info.filename]
            if descriptor:
                signature=b'PK\x07\x08' if descriptor.startswith(b'PK\x07\x08') else b'';wide=len(descriptor)-len(signature)==20
                if not wide and (compressed>=LIMIT or size>=LIMIT):raise EditConflict('This edit would require a ZIP64 descriptor')
                outgoing.write(signature+struct.pack('<LQQ' if wide else '<LLL',crc,compressed,size))
            if existing:
                padding=info.header_offset+len(layout.local[name])+info.compress_size+len(descriptor);incoming.seek(padding)
                for data in chunks(incoming,layout.ends[name]-padding):outgoing.write(data)
            payloads[name]=(crc,compressed,size)
        directory=outgoing.tell();order=[info.filename for info in layout.infos]+new
        for name in order:
            if name in omitted:continue
            record=layout.central[name] if name in layout.central else renamed(layout.central[template.filename],name,True)
            outgoing.write(central(record,*payloads[name],offsets[name]-layout.bias))
        size=outgoing.tell()-directory;outgoing.write(layout.trailer_bytes(directory,size,len(offsets)))


def verify_packaging(original,output,modified,omitted=()):
    before=Layout(original);after=Layout(output);modified=set(modified);omitted=set(omitted)
    existing=[info.filename for info in before.infos if info.filename not in omitted]
    actual=[info.filename for info in after.infos]
    if actual[:len(existing)]!=existing or set(actual)!=set(existing)|modified-omitted:raise EditConflict('Output ZIP member names or order changed unexpectedly')
    if before.zip64!=after.zip64:raise EditConflict('Output ZIP64 packaging style changed')
    identical=[];retained=[]
    with open(original,'rb') as left,open(output,'rb') as right:
        for name in existing:
            old,new=before.by_name[name],after.by_name[name]
            expected=central(before.central[name],new.CRC,new.compress_size,new.file_size,new.header_offset-before.bias)
            if expected!=after.central[name]:raise EditConflict('Original central-directory metadata changed',file=name)
            expected_local=local(before.local[name],new.CRC,new.compress_size,new.file_size) if name in modified else before.local[name]
            if expected_local!=after.local[name]:raise EditConflict('Original local-header metadata changed',file=name)
            if bool(before.descriptors[name])!=bool(after.descriptors[name]) or len(before.descriptors[name])!=len(after.descriptors[name]):raise EditConflict('Original descriptor style changed',file=name)
            if name not in modified:
                length=before.ends[name]-old.header_offset
                if after.ends[name]-new.header_offset!=length:raise EditConflict('Untouched compressed ZIP entry length changed',file=name)
                left.seek(old.header_offset);right.seek(new.header_offset)
                for data in chunks(left,length):
                    if right.read(len(data))!=data:raise EditConflict('Untouched compressed ZIP entry changed',file=name)
                identical.append(name)
            retained.append({'file':name,'creator_system':new.create_system,'external_attributes':new.external_attr,'mode':format((new.external_attr>>16)&0o777,'04o') if new.create_system==3 else None})
    if before.trailer_bytes(after.directory,after.central_end-after.directory,len(after.infos))!=after.trailer:raise EditConflict('Original ZIP trailer metadata changed')
    return {'metadata':'original entry metadata preserved','unchanged_compressed_entries':identical,'entries':retained,'zip64':{'end_records':after.zip64,'style':'original layout retained; no ZIP64 structures added'}}
