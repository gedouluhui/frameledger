"""Offline fleet dashboards streamed from batch item summaries."""
import json
import math
import os
import tempfile
from importlib.resources import files
from pathlib import Path

PAGE_SIZE = 50


def _safe_json(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False,
                      separators=(',', ':')).replace('<', '\\u003c')


def _copy_safe(source, output):
    while True:
        chunk = source.read(64 * 1024)
        if not chunk:
            return
        output.write(chunk.replace('<', '\\u003c'))


def write_fleet(directory, metadata, *, items=None, body=None):
    """Atomically write a self-contained dashboard from an item iterable/body."""
    if (items is None) == (body is None):
        raise ValueError('provide exactly one item source')
    directory = Path(directory)
    total = metadata['summary']['total']
    page_count = max(1, math.ceil(total / PAGE_SIZE))
    template = files('frameledger').joinpath('templates/fleet.html').read_text(encoding='utf-8')
    prefix, suffix = template.split('__FLEET_DATA__', 1)
    descriptor, temporary_name = tempfile.mkstemp(prefix='.index.html.', dir=directory)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as output:
            output.write(prefix)
            output.write(_safe_json(metadata)[:-1])
            output.write(',"page_size":')
            output.write(str(PAGE_SIZE))
            output.write(',"page_count":')
            output.write(str(page_count))
            output.write(',"items":[')
            if body is not None:
                with Path(body).open('r', encoding='utf-8', newline='') as source:
                    _copy_safe(source, output)
            else:
                for index, item in enumerate(items):
                    if index:
                        output.write(',')
                    output.write(_safe_json(item))
            output.write(']}')
            output.write(suffix)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, directory / 'index.html')
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
