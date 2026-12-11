import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .errors import InputError
from .local_io import local_path


def main(argv=None):
    parser=argparse.ArgumentParser(
        prog='frameledger',
        description='Verify video sampling claims by decoding the source again.',
        epilog=('examples:\n'
                '  frameledger demo --out demo-output\n'
                '  frameledger sample video.mp4 --policy policy.json --out frames\n'),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--version',action='version',version=__version__)
    subs=parser.add_subparsers(dest='command',required=True)
    sample=subs.add_parser('sample',help='Export frames and an exact sampling contract')
    sample.add_argument('video',type=Path);sample.add_argument('--times',required=True)
    sample.add_argument('--policy',choices=['nearest','previous'],default='nearest')
    sample.add_argument('--origin',choices=['media','first-frame'],default='first-frame')
    sample.add_argument('--stream',type=int)
    sample.add_argument('--max-frames',type=int,default=250000)
    sample.add_argument('--max-seconds',type=float,default=120.0,
                        help='operation-wide cooperative deadline in seconds (0, 86400]')
    sample.add_argument('--max-pixels',type=int,default=16777216,
                        help='maximum decoded pixels per frame')
    sample.add_argument('--out',type=Path,required=True)
    audit=subs.add_parser('audit',help='Re-decode video and verify manifest plus exported PNGs')
    audit.add_argument('video',type=Path);audit.add_argument('manifest',type=Path)
    audit.add_argument('--max-frames',type=int,default=250000)
    audit.add_argument('--max-seconds',type=float,default=120.0,
                       help='operation-wide cooperative deadline in seconds (0, 86400]')
    audit.add_argument('--max-pixels',type=int,default=16777216,
                       help='maximum decoded pixels per frame')
    audit.add_argument('--out',type=Path,required=True)
    batch=subs.add_parser('batch',help='Stream a dataset manifest of bounded video audits')
    batch.add_argument('manifest',type=Path)
    batch.add_argument('--max-frames',type=int,default=250000)
    batch.add_argument('--max-seconds',type=float,default=120.0,
                       help='per-item cooperative deadline in seconds (0, 86400]')
    batch.add_argument('--max-pixels',type=int,default=16777216,
                       help='maximum decoded pixels per frame for each item')
    batch.add_argument('--resume',action='store_true',
                       help='resume an interrupted checkpointed batch in an existing output directory')
    batch.add_argument('--out',type=Path,required=True)
    demo=subs.add_parser('demo',help='Create real VFR video and run positive/tampered controls')
    demo.add_argument('--out',type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        args.out=local_path(args.out)
        if args.out.exists() and not (args.command=='batch' and args.resume):
            raise InputError('output exists; choose a new directory')
        if args.command=='sample':
            from .manifest import sample_video
            r=sample_video(args.video,args.times.split(','),args.out,policy=args.policy,origin=args.origin,
                           stream_index=args.stream,max_frames=args.max_frames,max_pixels=args.max_pixels,
                           max_seconds=args.max_seconds)
            result=dict(status=r['status'],samples=len(r['samples']));code={'sampled':0,'incomplete':2}[r['status']]
        elif args.command=='audit':
            from .audit import audit_manifest
            from .report import write_report
            r=audit_manifest(args.video,args.manifest,max_frames=args.max_frames,max_pixels=args.max_pixels,
                             max_seconds=args.max_seconds);write_report(r,args.out)
            result=dict(status=r['status'],findings=len(r['findings']))
            code={'pass':0,'fail':1,'incomplete':2}[r['status']]
        elif args.command=='batch':
            from .batch import audit_dataset
            r=audit_dataset(args.manifest,args.out,max_frames=args.max_frames,max_pixels=args.max_pixels,
                            max_seconds=args.max_seconds,resume=args.resume)
            result=dict(status=r['status'],summary=r['summary'])
            code={'pass':0,'fail':1,'incomplete':2}[r['status']]
        else:
            from .demo import make_demo
            result=make_demo(args.out);code=0
        result['report']=str(args.out/('aggregate.json' if args.command=='batch' else 'index.html'))
        print(json.dumps(result,ensure_ascii=True));return code
    except (InputError,OSError) as exc:
        print(f'frameledger: {exc}',file=sys.stderr);return 2
