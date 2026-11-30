"""Checksummed, atomically replaced checkpoints for resumable batch audits."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

import av

from . import __version__
from .decode import MAX_SOURCE_BYTES
from .errors import InputError
from .fleet import write_fleet
from .local_io import local_path

RESUME_FILE = 'resume.json'
_STATE_VERSION = 1
_MAX_STATE_BYTES = 64 * 1024 * 1024
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_PNG_BYTES = 64 * 1024 * 1024
_HASH = re.compile(r'[a-f0-9]{64}')
_REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def decoder_fingerprint():
    """Identify the exact decoding semantics available to this process."""
    value = dict(pyav=av.__version__,
                 ffmpeg_libraries={key: list(versions) for key, versions in av.library_versions.items()},
                 pixel_format='rgb24', orientation='raw')
    return hashlib.sha256(_canonical(value)).hexdigest()


def _file_digest(path, limit):
    try:
        path = local_path(path)
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        count = 0
        with path.open('rb') as source:
            while True:
                block = source.read(1024 * 1024)
                if not block:
                    return digest.hexdigest()
                count += len(block)
                if limit is not None and count > limit:
                    return None
                digest.update(block)
    except (InputError, OSError):
        return None


def _sample_evidence_digest(manifest_path, manifest_sha256):
    if manifest_sha256 is None:
        return None
    try:
        from .audit import load_manifest, png_path

        manifest, _ = load_manifest(manifest_path)
        evidence = []
        for row in manifest['samples']:
            path = png_path(manifest_path.parent, row['png'])
            digest = _file_digest(path, _MAX_PNG_BYTES)
            if digest is None:
                return None
            evidence.append([row['png'], digest])
        value = dict(manifest_sha256=manifest_sha256, pngs=evidence)
        return hashlib.sha256(_canonical(value)).hexdigest()
    except (InputError, OSError, ValueError, RecursionError):
        return None


def item_identity(number, entry, video, sample_manifest, budgets, fingerprint=None):
    manifest_sha256 = _file_digest(sample_manifest, _MAX_MANIFEST_BYTES)
    identity = dict(
        item=number,
        video=entry['video'],
        manifest=entry['manifest'],
        video_sha256=_file_digest(video, MAX_SOURCE_BYTES),
        manifest_sha256=manifest_sha256,
        sample_evidence_sha256=_sample_evidence_digest(sample_manifest, manifest_sha256),
        decoder_fingerprint=fingerprint or decoder_fingerprint(),
        tool_version=__version__,
        budgets=dict(max_frames=budgets['max_frames'], max_pixels=budgets['max_pixels'],
                     max_seconds=budgets['max_seconds']),
    )
    return hashlib.sha256(_canonical(identity)).hexdigest(), identity


def artifact_hashes(directory, names=('report.json', 'index.html')):
    result = {}
    for name in names:
        digest = _file_digest(Path(directory) / name, None)
        if digest is None:
            raise InputError('completed item artifact cannot be verified')
        result[name] = digest
    return result


def artifacts_valid(directory, hashes):
    if not isinstance(hashes, dict) or set(hashes) != {'report.json', 'index.html'}:
        return False
    return all(_file_digest(Path(directory) / name, None) == digest
               for name, digest in hashes.items())


def publish_item(out_dir, relative, report):
    """Publish a completed item without exposing a partially written report pair."""
    from .report import _write_into

    items = out_dir / 'items'
    destination = items / relative
    if os.path.lexists(destination):
        info = destination.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE:
            raise InputError('completed item path cannot be verified')
    temporary = Path(tempfile.mkdtemp(prefix='.item-', dir=items))
    try:
        _write_into(report, temporary)
        if not os.path.lexists(destination):
            os.replace(temporary, destination)
        else:
            for name in ('report.json', 'index.html'):
                os.replace(temporary / name, destination / name)
            temporary.rmdir()
        return artifact_hashes(destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate state key')
        result[key] = value
    return result


def load_state(path):
    """Return a verified state, or None when absent/corrupt/incompatible."""
    try:
        path = local_path(path)
        with path.open('rb') as source:
            raw = source.read(_MAX_STATE_BYTES + 1)
        if len(raw) > _MAX_STATE_BYTES:
            return None
        state = json.loads(raw.decode('utf-8'), object_pairs_hook=_object)
    except (FileNotFoundError, InputError, OSError, UnicodeError, ValueError, RecursionError):
        return None
    if not isinstance(state, dict) or state.get('schema_version') != _STATE_VERSION:
        return None
    if state.get('kind') != 'frameledger-batch-resume':
        return None
    checksum = state.pop('checksum', None)
    if not isinstance(checksum, str) or not _HASH.fullmatch(checksum):
        return None
    try:
        actual = hashlib.sha256(_canonical(state)).hexdigest()
    except (TypeError, ValueError, RecursionError):
        return None
    if actual != checksum:
        return None
    if (state.get('status') not in ('incomplete', 'pass', 'fail') or
            not isinstance(state.get('dataset'), str) or
            not isinstance(state.get('items'), list) or
            not isinstance(state.get('summary'), dict) or
            not isinstance(state.get('budgets'), dict)):
        return None
    return state


def _atomic_json(path, value):
    path = Path(path)
    descriptor, temporary_name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as output:
            json.dump(value, output, ensure_ascii=True, allow_nan=False, indent=2, sort_keys=True)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def write_state(out_dir, state):
    value = dict(state)
    value.pop('checksum', None)
    value['checksum'] = hashlib.sha256(_canonical(value)).hexdigest()
    _atomic_json(Path(out_dir) / RESUME_FILE, value)


def new_state(dataset_path, budgets, fingerprint=None):
    return dict(
        schema_version=_STATE_VERSION,
        kind='frameledger-batch-resume',
        tool_version=__version__,
        dataset=str(dataset_path),
        decoder_fingerprint=fingerprint or decoder_fingerprint(),
        budgets=dict(max_frames=budgets['max_frames'], max_pixels=budgets['max_pixels'],
                     max_seconds=budgets['max_seconds']),
        status='incomplete',
        generated_at=None,
        summary={'total': 0, 'pass': 0, 'fail': 0, 'incomplete': 0, 'error': 0},
        items=[],
    )


def public_item(record):
    return {key: value for key, value in record.items() if not key.startswith('_')}


def summarize(records):
    counts = {'total': len(records), 'pass': 0, 'fail': 0, 'incomplete': 0, 'error': 0}
    for record in records:
        status = record.get('status')
        if status in ('pass', 'fail', 'incomplete', 'error'):
            counts[status] += 1
    return counts


def final_status(counts):
    return ('incomplete' if counts['incomplete'] or counts['error'] else
            'fail' if counts['fail'] else 'pass')


def checkpoint(out_dir, state, *, complete=False):
    """Publish a coherent incomplete checkpoint, or commit final status last."""
    counts = summarize(state['items'])
    state['summary'] = counts
    state['status'] = final_status(counts) if complete else 'incomplete'
    state['generated_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    items = [public_item(record) for record in state['items']]
    header = dict(schema_version=1, tool_version=__version__, resume=True,
                  generated_at=state['generated_at'], status=state['status'],
                  summary=counts, budgets=state['budgets'])
    # A complete checksummed state is the commit marker, so write it before any
    # terminal aggregate/dashboard status becomes visible.
    write_state(out_dir, state)
    _atomic_json(Path(out_dir) / 'aggregate.json', dict(header, items=items))
    write_fleet(out_dir, header, items=items)
    return dict(status=state['status'], summary=counts)
