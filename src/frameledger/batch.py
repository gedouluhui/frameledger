"""Streaming dataset audits with deterministic, transactional summaries."""
from datetime import datetime,timezone
import json
import math
from pathlib import Path
import shutil

from . import __version__
from .audit import audit_manifest
from .budgets import validate_budgets
from .errors import InputError
from .local_io import local_path
from .output import output_transaction
from .report import _write_into

MAX_ENTRY_BYTES=1024*1024
_READ_CHUNK=64*1024


def _object(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise InputError('duplicate dataset manifest key')
        result[key]=value
    return result


def _finite_float(text):
    value=float(text)
    if not math.isfinite(value):raise InputError('nonfinite dataset manifest number')
    return value


def _invalid_constant(_value):
    raise InputError('nonfinite dataset manifest number')


_DECODER=json.JSONDecoder(object_pairs_hook=_object,parse_float=_finite_float,parse_constant=_invalid_constant)


class _Reader:
    """A bounded look-ahead buffer around one incremental JSON document."""

    def __init__(self,handle):
        self.handle=handle
        self.buffer=''
        self.position=0
        self.eof=False

    def _fill(self):
        if self.eof:return False
        if self.position:
            self.buffer=self.buffer[self.position:]
            self.position=0
        chunk=self.handle.read(_READ_CHUNK)
        if not chunk:
            self.eof=True
            return False
        self.buffer+=chunk
        return True

    def peek(self):
        while True:
            while self.position<len(self.buffer) and self.buffer[self.position] in ' \t\r\n':
                self.position+=1
            if self.position<len(self.buffer):return self.buffer[self.position]
            if not self._fill():return ''

    def expect(self,token):
        if self.peek()!=token:raise InputError('invalid dataset manifest structure')
        self.position+=1

    def decode(self):
        self.peek()
        if len(self.buffer)-self.position>MAX_ENTRY_BYTES:
            raise InputError('dataset manifest entry exceeds 1 MiB')
        while True:
            try:
                value,end=_DECODER.raw_decode(self.buffer,self.position)
            except InputError:
                raise
            except json.JSONDecodeError as exc:
                if len(self.buffer)-self.position>MAX_ENTRY_BYTES:
                    raise InputError('dataset manifest entry exceeds 1 MiB') from exc
                if not self._fill():raise InputError('invalid or truncated dataset manifest JSON') from exc
                continue
            except (ValueError,RecursionError) as exc:
                raise InputError('invalid dataset manifest value') from exc
            self.position=end
            return value

    def finish(self):
        if self.peek():raise InputError('trailing data after dataset manifest')


def _array(reader):
    reader.expect('[')
    if reader.peek()==']':
        reader.position+=1
        return
    while True:
        yield reader.decode()
        if reader.peek()==']':
            reader.position+=1
            return
        reader.expect(',')
        if reader.peek()==']':raise InputError('trailing comma in dataset manifest')


def _wrapped_array(reader):
    reader.expect('{')
    keys=set()
    if reader.peek()=='}':raise InputError('dataset manifest requires schema_version and items')
    while True:
        key=reader.decode()
        if not isinstance(key,str) or key in keys:raise InputError('invalid or duplicate dataset manifest key')
        keys.add(key)
        reader.expect(':')
        if key=='schema_version':
            value=reader.decode()
            if type(value) is not int or value!=1:raise InputError('unsupported dataset manifest schema')
        elif key=='items':
            yield from _array(reader)
        else:
            raise InputError('unsupported dataset manifest field')
        if reader.peek()=='}':
            reader.position+=1
            break
        reader.expect(',')
        if reader.peek()=='}':raise InputError('trailing comma in dataset manifest')
    reader.finish()
    if keys!={'schema_version','items'}:raise InputError('dataset manifest requires schema_version and items')


def _jsonl(handle):
    while True:
        line=handle.readline(MAX_ENTRY_BYTES+1)
        if not line:return
        if len(line)>MAX_ENTRY_BYTES:raise InputError('dataset manifest entry exceeds 1 MiB')
        if line.strip():yield json.loads(line,object_pairs_hook=_object,parse_float=_finite_float,
                                        parse_constant=_invalid_constant)


def _entry(value):
    if not isinstance(value,dict) or set(value)!={'video','manifest'}:
        raise InputError('each dataset item requires exactly video and manifest')
    if any(not isinstance(value[key],str) or not 1<=len(value[key])<=4096 for key in ('video','manifest')):
        raise InputError('dataset video and manifest paths must be nonempty strings of at most 4096 characters')
    return value


def iter_dataset_entries(path):
    """Yield validated entries without retaining the dataset list."""
    path=local_path(path)
    if not path.is_file():raise InputError('dataset manifest is not a local regular file')
    count=0
    try:
        with path.open('r',encoding='utf-8',newline=None) as handle:
            jsonl=path.suffix.lower() in ('.jsonl','.ndjson')
            wrapped=False
            if jsonl:
                values=_jsonl(handle)
            else:
                reader=_Reader(handle)
                if reader.peek()=='[':
                    values=_array(reader)
                elif reader.peek()=='{':
                    values=_wrapped_array(reader)
                    wrapped=True
                else:
                    raise InputError('dataset manifest must be a JSON array, schema-1 object, JSONL, or NDJSON')
            for value in values:
                count+=1
                yield _entry(value)
            if not jsonl and not wrapped:reader.finish()
    except InputError:
        raise
    except (OSError,UnicodeError,ValueError,RecursionError) as exc:
        raise InputError('invalid or unreadable dataset manifest') from exc
    if not count:raise InputError('dataset manifest must contain at least one item')


def _resolve(root,value):
    return local_path(root/value)


def _located_findings(report,item,report_path):
    findings=[]
    for finding in report['findings']:
        location={'item':item,'report':report_path}
        if type(finding.get('sample')) is int:location['sample']=finding['sample']
        findings.append(dict(finding,location=location))
    return findings


def _write_aggregate(staging,header,body):
    encoded=json.dumps(header,ensure_ascii=True,allow_nan=False,indent=2)
    with (staging/'aggregate.json').open('w',encoding='utf-8',newline='\n') as output:
        output.write(encoded[:-2])
        output.write(',\n')
        with body.open('r',encoding='utf-8',newline='') as items:
            shutil.copyfileobj(items,output,length=64*1024)
        output.write('\n}\n')
    body.unlink()


def audit_dataset(manifest_path,out_dir,*,max_frames=250000,max_pixels=16777216,max_seconds=120.0):
    """Audit entries serially and stream aggregate JSON; return counts only."""
    validate_budgets(max_frames=max_frames,max_pixels=max_pixels,max_seconds=max_seconds)
    manifest_path=local_path(manifest_path)
    out_dir=local_path(out_dir)
    root=manifest_path.parent
    counts={'total':0,'pass':0,'fail':0,'incomplete':0,'error':0}
    with output_transaction(out_dir) as staging:
        (staging/'items').mkdir()
        body=staging/'aggregate-items.json'
        with body.open('w',encoding='utf-8',newline='\n') as output:
            output.write('  "items": [')
            first=True
            for number,entry in enumerate(iter_dataset_entries(manifest_path),1):
                counts['total']+=1
                item=dict(item=number,video=entry['video'],manifest=entry['manifest'])
                try:
                    video=_resolve(root,entry['video'])
                    sample_manifest=_resolve(root,entry['manifest'])
                    report=audit_manifest(video,sample_manifest,max_frames=max_frames,
                                          max_pixels=max_pixels,max_seconds=max_seconds)
                except (InputError,OSError) as exc:
                    status='error'
                    item.update(status=status,findings=[dict(code='input_error',detail=str(exc),sample=None,
                                                            location=dict(item=number,manifest=entry['manifest']))])
                else:
                    status=report['status']
                    relative=f'items/item-{number:06d}'
                    directory=staging/relative
                    directory.mkdir()
                    _write_into(report,directory)
                    item.update(status=status,report=relative+'/report.json',
                                findings=_located_findings(report,number,relative+'/report.json'))
                counts[status]+=1
                output.write(('\n    ' if first else ',\n    ')+
                             json.dumps(item,ensure_ascii=True,allow_nan=False,sort_keys=True,separators=(',',':')))
                first=False
            output.write('\n  ]')
        status=('incomplete' if counts['incomplete'] or counts['error'] else
                'fail' if counts['fail'] else 'pass')
        header=dict(schema_version=1,tool_version=__version__,
                    generated_at=datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z'),
                    status=status,summary=counts,
                    budgets=dict(max_frames=max_frames,max_pixels=max_pixels,max_seconds=max_seconds))
        _write_aggregate(staging,header,body)
    return dict(status=status,summary=counts)
