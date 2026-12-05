"""Export a declared sampling contract from real sequential observations."""
import hashlib
import json
from fractions import Fraction
from pathlib import Path

from PIL import Image

from . import __version__
from .budgets import Budget
from .decode import scan_video
from .errors import BudgetExhausted, InputError
from .local_io import local_path
from .output import output_transaction
from .selection import MAX_SELECTION_REQUESTS, StreamingSelector, parse_time

MAX_SAMPLES=MAX_SELECTION_REQUESTS


def requested_times(requests,origin,frames):
    if not isinstance(requests,list) or not 0<len(requests)<=MAX_SAMPLES:
        raise InputError('requests must contain 1..128 exact time strings')
    if origin not in ('first-frame','media'):
        raise InputError('origin must be first-frame or media')
    offset=Fraction(frames[0]['media_time']) if origin=='first-frame' else Fraction(0)
    return [parse_time(t)+offset for t in requests]


def dump_json(path,data):
    Path(path).write_text(json.dumps(data,ensure_ascii=True,allow_nan=False,indent=2),encoding='utf-8')


def _budget_finding(exc):
    return dict(code='budget_exhausted',detail=str(exc),budget=exc.budget,limit=exc.limit,sample=None)


def _incomplete_sample(path,out_dir,*,stream_index,origin,policy,observation,exc,staging=None):
    if staging is not None:
        for png in staging.glob('frame-*.png'):
            png.unlink()
    source=(observation['source'] if observation is not None else
            dict(name=Path(path).name,sha256=None,stream_index=stream_index))
    report=dict(schema_version=1,tool_version=__version__,status='incomplete',findings=[_budget_finding(exc)],
                source=source,decoder=observation['decoder'] if observation is not None else None,
                origin=origin,policy=policy,
                coverage='Incomplete: sampling budget stopped evidence collection; no sample was exported or verified.',
                samples=[])
    if staging is None:
        with output_transaction(out_dir) as destination:
            from .report import _write_into
            _write_into(report,destination)
    else:
        from .report import _write_into
        _write_into(report,staging)
    return report


def sample_video(path,requests,out_dir,*,policy='nearest',origin='first-frame',stream_index=None,
                 max_frames=250000,max_pixels=16777216,max_seconds=120.0):
    out_dir=local_path(out_dir)
    if out_dir.exists():raise InputError('output exists; choose a new directory')
    budget=Budget(max_frames=max_frames,max_pixels=max_pixels,max_seconds=max_seconds)
    selector=StreamingSelector(requests,origin=origin,policy=policy)
    observation=None
    try:
        observation=scan_video(path,stream_index,max_frames=max_frames,max_pixels=max_pixels,
                               max_seconds=budget.remaining_seconds(),_on_record=selector)
        budget.check()
        wanted,indices=selector.finish()
        selected=set(indices)
        with output_transaction(out_dir) as staging:
            try:
                from .preview import thumbnail_data
                previews={};records={}
                def capture(index,row):
                    if index in selected:records[index]=row
                def save(index,rgb):
                    if index in selected:
                        Image.fromarray(rgb).save(staging/f'frame-{index:06d}.png',format='PNG')
                        previews[index]=thumbnail_data(rgb)
                second=scan_video(path,observation['source']['stream_index'],max_frames=max_frames,
                                  max_pixels=max_pixels,max_seconds=budget.remaining_seconds(),
                                  _on_record=capture,_on_frame=save)
                budget.check()
                if any(observation[key]!=second[key] for key in ['source','decoder','frame_count','index_sha256']):
                    raise InputError('source or decoder changed between observation and export')
                if set(records)!=selected:raise InputError('selected source records were not decoded')
                rows=[]
                for request,index,want in zip(requests,indices,wanted,strict=True):
                    budget.check()
                    frame=records[index]
                    filename=f'frame-{index:06d}.png'
                    rows.append(dict(frame,request=request,request_media_time=str(want),
                                     error_seconds=str(Fraction(frame['media_time'])-want),png=filename,
                                     png_sha256=hashlib.sha256((staging/filename).read_bytes()).hexdigest()))
                budget.check()
                manifest=dict(schema_version=1,tool_version=__version__,source=observation['source'],decoder=observation['decoder'],
                              index_sha256=observation['index_sha256'],frame_count=observation['frame_count'],
                              origin=origin,policy=policy,requests=requests,samples=rows)
                dump_json(staging/'manifest.json',manifest)
                from .audit import load_manifest
                load_manifest(staging/'manifest.json')  # exported derived fractions must be admissible
                budget.check()
                report=dict(schema_version=1,tool_version=__version__,status='sampled',findings=[],
                            source=observation['source'],decoder=observation['decoder'],origin=origin,policy=policy,
                            coverage=observation['coverage'],samples=[dict(r,preview_png=previews[r['index']]) for r in rows])
                from .report import _write_into
                _write_into(report,staging)
                return report
            except BudgetExhausted as exc:
                return _incomplete_sample(path,out_dir,stream_index=stream_index,origin=origin,policy=policy,
                                          observation=observation,exc=exc,staging=staging)
    except BudgetExhausted as exc:
        return _incomplete_sample(path,out_dir,stream_index=stream_index,origin=origin,policy=policy,
                                  observation=observation,exc=exc)
