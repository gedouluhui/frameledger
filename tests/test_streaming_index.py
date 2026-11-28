from fractions import Fraction
import gc
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import weakref

import numpy as np

from fixtures import make_video
from frameledger.decode import scan_video


def canonical_index(rows):
    encoded = b'[' + b','.join(
        json.dumps(row, sort_keys=True, separators=(',', ':')).encode('ascii')
        for row in rows
    ) + b']'
    return hashlib.sha256(encoded).hexdigest()


class SyntheticFrame:
    width = 1
    height = 1
    is_corrupt = False

    def __init__(self, index):
        self.pts = index
        self.time_base = Fraction(1, 1000)

    def to_ndarray(self, format):
        return np.zeros((1, 1, 3), dtype=np.uint8)


class SyntheticStream:
    index = 0
    width = 1
    height = 1
    codec_context = SimpleNamespace(thread_count=1)


class TrackedRow(dict):
    pass


class SyntheticContainer:
    def __init__(self, count):
        self.count = count
        self.streams = SimpleNamespace(video=[SyntheticStream()])

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def decode(self, selected):
        for index in range(self.count):
            yield SyntheticFrame(index)


class StreamingIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root/'vfr.mkv'
        self.expected = make_video(self.video)

    def test_default_scan_omits_frame_rows(self):
        result = scan_video(self.video)
        self.assertEqual(result['frame_count'], 12)
        self.assertRegex(result['index_sha256'], r'^[a-f0-9]{64}$')
        self.assertNotIn('frames', result)

    def test_explicit_legacy_scan_retains_all_rows(self):
        result = scan_video(self.video, include_frames=True)
        self.assertEqual(len(result['frames']), 12)
        observed = [Fraction(row['media_time']) for row in result['frames']]
        self.assertEqual(observed, self.expected)

    def test_streaming_hash_matches_legacy_canonical_bytes(self):
        streaming = scan_video(self.video)
        legacy = scan_video(self.video, include_frames=True)
        self.assertEqual(streaming['index_sha256'], legacy['index_sha256'])
        self.assertEqual(streaming['index_sha256'], canonical_index(legacy['frames']))
        self.assertEqual(streaming['index_sha256'],
                         '1a40c7dbe1713c3d436ff764391256bdb09e2f92b21ddd2aba29801a2cd83bb4')

    def test_large_synthetic_sequence_does_not_retain_row_metadata(self):
        source = self.root/'synthetic.mkv'
        source.write_bytes(b'synthetic container bytes')
        count = 12000
        original_dumps = json.dumps
        row_references = []

        def observe(value, *args, **kwargs):
            if isinstance(value, dict) and {'index', 'pts', 'media_time', 'rgb_sha256'} <= value.keys():
                row_references.append(weakref.ref(value))
            elif isinstance(value, list):
                self.fail('streaming scan serialized an accumulated frame list')
            return original_dumps(value, *args, **kwargs)

        with patch('frameledger.decode.av.open', return_value=SyntheticContainer(count)), \
                patch('frameledger.decode.dict', TrackedRow, create=True), \
                patch('frameledger.decode.json.dumps', side_effect=observe):
            result = scan_video(source)
        gc.collect()
        self.assertEqual(result['frame_count'], count)
        self.assertEqual(len(row_references), count)
        self.assertTrue(all(reference() is None for reference in row_references),
                        'frame row metadata remained reachable after the scan')

    def test_record_callback_cannot_mutate_hashed_legacy_rows(self):
        def mutate(index, row):
            row['pts'] = -999

        result = scan_video(self.video, include_frames=True, _on_record=mutate)
        self.assertEqual(result['frames'][0]['pts'], 5000)
        self.assertEqual(result['index_sha256'],
                         '1a40c7dbe1713c3d436ff764391256bdb09e2f92b21ddd2aba29801a2cd83bb4')

    def test_record_callback_cannot_mutate_nested_hashed_rows(self):
        def mutate(index, row):
            row['time_base']['num'] = -999

        result = scan_video(self.video, include_frames=True, _on_record=mutate)
        self.assertEqual(result['frames'][0]['time_base']['num'], 1)
        self.assertEqual(result['index_sha256'],
                         '1a40c7dbe1713c3d436ff764391256bdb09e2f92b21ddd2aba29801a2cd83bb4')

    def test_record_callback_can_retain_only_selected_rows(self):
        baseline = scan_video(self.video)
        selected = {1, 7, 11}
        captured = {}
        rgb_calls = []

        def capture_record(index, row):
            if index in selected:
                captured[index] = row

        def count_rgb(index, rgb):
            rgb_calls.append(index)

        result = scan_video(self.video, _on_record=capture_record, _on_frame=count_rgb)
        self.assertEqual(set(captured), selected)
        self.assertEqual(rgb_calls, list(range(12)))
        self.assertEqual(result['index_sha256'], baseline['index_sha256'])
        self.assertNotIn('frames', result)


if __name__ == '__main__':
    unittest.main()
