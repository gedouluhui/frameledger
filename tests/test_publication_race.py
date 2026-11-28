import errno
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fixtures import make_video
from frameledger import output as output_module
from frameledger.demo import make_demo
from frameledger.errors import InputError
from frameledger.manifest import sample_video
from frameledger.output import output_transaction


def write_stage_metadata(stage, destination, payload):
    stage_info = stage.stat()
    payload_info = payload.stat()
    record = {
        'version': 1,
        'destination': os.path.normcase(os.path.realpath(destination.absolute())),
        'transaction': stage.name,
        'device': stage_info.st_dev,
        'inode': stage_info.st_ino,
        'payload_device': payload_info.st_dev,
        'payload_inode': payload_info.st_ino,
    }
    (stage/'.stage.json').write_text(json.dumps(record), encoding='ascii')


def write_reservation_metadata(stage, destination, reservation):
    info = reservation.stat()
    record = {
        'version': 1,
        'destination': os.path.normcase(os.path.realpath(destination.absolute())),
        'device': info.st_dev,
        'inode': info.st_ino,
    }
    (stage/'.reservation.json').write_text(json.dumps(record), encoding='ascii')


class PosixOSProxy:
    name = 'posix'

    def __getattr__(self, name):
        return getattr(os, name)


def simulated_noreplace(source, destination):
    if os.path.lexists(destination):
        raise FileExistsError(17, 'destination exists', os.fspath(destination))
    os.rename(source, destination)


def simulated_exchange(source, destination):
    holder = source.parent/(source.name + '.exchange-holder')
    if os.path.lexists(holder):
        raise FileExistsError(17, 'exchange holder exists', os.fspath(holder))
    os.rename(source, holder)
    os.rename(destination, source)
    os.rename(holder, destination)


@contextmanager
def posix_transaction_filesystem():
    """Run real transaction/identity logic with only native rename primitives simulated."""
    with patch.object(output_module, 'os', PosixOSProxy()), \
            patch.object(output_module, '_acquisition_guard', lambda destination: nullcontext()), \
            patch('frameledger.output._rename_noreplace_posix', simulated_noreplace), \
            patch('frameledger.output._rename_exchange_posix', simulated_exchange):
        yield


class OutputOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def owned_stage(self, destination, suffix='stale'):
        stage = self.root/f'.{destination.name}.stage-{suffix}'
        payload = stage/'payload'
        payload.mkdir(parents=True)
        write_stage_metadata(stage, destination, payload)
        return stage, payload

    def identity(self, path):
        info = path.stat()
        return info.st_dev, info.st_ino

    def test_transaction_always_writes_owned_stage_marker(self):
        destination = self.root / 'release'
        with output_transaction(destination) as staging:
            stage = staging.parent
            owner = output_module._read_stage_marker(stage, destination)
            self.assertIsNotNone(owner)
            self.assertEqual((owner['device'], owner['inode']), self.identity(stage))
            (staging / 'result.txt').write_text('complete', encoding='utf-8')
        self.assertFalse(stage.exists())
        self.assertEqual((destination / 'result.txt').read_text(encoding='utf-8'), 'complete')

    def test_foreign_swap_after_exchange_preserves_private_reservation(self):
        destination = self.root/'release'
        foreign_holder = self.root/'foreign-holder'
        payload = None

        def swap(path, target):
            simulated_exchange(path, target)
            destination.rename(foreign_holder)
            destination.mkdir()
            (destination/'foreign.txt').write_text('foreign', encoding='utf-8')

        with posix_transaction_filesystem(), \
                patch('frameledger.output._rename_exchange_posix', swap), \
                self.assertRaises(InputError):
            with output_transaction(destination) as staging:
                stage = staging.parent
                payload = staging
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'foreign.txt').read_text(encoding='utf-8'), 'foreign')
        self.assertEqual((foreign_holder/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertTrue(stage.is_dir())
        self.assertTrue((stage/'.stage.json').is_file())
        self.assertTrue((stage/'payload').is_dir())
        self.assertEqual(list((stage/'payload').iterdir()), [])

    def test_foreign_private_payload_swap_after_exchange_is_preserved(self):
        destination = self.root/'release'
        private_holder = self.root/'private-reservation'
        payload = None

        def swap_private(path, target):
            simulated_exchange(path, target)
            path.rename(private_holder)
            path.mkdir()
            (path/'keep.txt').write_text('foreign private content', encoding='utf-8')

        with posix_transaction_filesystem(), \
                patch('frameledger.output._rename_exchange_posix', swap_private), \
                self.assertRaises(InputError):
            with output_transaction(destination) as staging:
                payload = staging
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertTrue(private_holder.is_dir())
        self.assertEqual(list(private_holder.iterdir()), [])
        self.assertTrue(payload.parent.is_dir())
        self.assertEqual((payload/'keep.txt').read_text(encoding='utf-8'),
                         'foreign private content')
        self.assertTrue((payload.parent/'.stage.json').is_file())

    def test_matching_reservation_is_moved_to_private_recovery_before_cleanup(self):
        destination = self.root/'recover'
        destination.mkdir()
        reservation_identity = self.identity(destination)
        stage, payload = self.owned_stage(destination, 'recover')
        (payload/'partial.txt').write_text('partial', encoding='utf-8')
        write_reservation_metadata(stage, destination, destination)
        moved = []

        def record_recovery(source, target):
            simulated_noreplace(source, target)
            moved.append((self.identity(target), os.path.lexists(destination)))

        with posix_transaction_filesystem(), \
                patch('frameledger.output._rename_noreplace_posix', record_recovery):
            output_module._remove_stale(destination)
        self.assertEqual(moved, [(reservation_identity, False)])
        self.assertFalse(stage.exists())
        self.assertFalse(destination.exists())

    def test_foreign_recovery_path_swap_preserves_private_state(self):
        destination = self.root/'recover'
        destination.mkdir()
        reservation_identity = self.identity(destination)
        stage, payload = self.owned_stage(destination, 'recover')
        (payload/'partial.txt').write_text('partial', encoding='utf-8')
        write_reservation_metadata(stage, destination, destination)
        native = simulated_noreplace

        def swap_recovery(path, target):
            result = native(path, target)
            if Path(path) == destination and Path(target).parent == stage:
                original_reservation = stage/'original-reservation'
                target.rename(original_reservation)
                target.mkdir()
                (target/'keep.txt').write_text('foreign recovery', encoding='utf-8')
                destination.mkdir()
                (destination/'foreign.txt').write_text('foreign', encoding='utf-8')
            return result

        with posix_transaction_filesystem(), \
                patch('frameledger.output._rename_noreplace_posix', swap_recovery):
            with self.assertRaises(InputError):
                output_module._remove_stale(destination)
        self.assertEqual((destination/'foreign.txt').read_text(encoding='utf-8'), 'foreign')
        self.assertTrue(stage.is_dir())
        self.assertTrue((stage/'original-reservation').is_dir())
        self.assertEqual((stage/'recovered-reservation'/'keep.txt').read_text(encoding='utf-8'),
                         'foreign recovery')
        self.assertEqual(self.identity(stage/'original-reservation'), reservation_identity)

    def test_prefix_collision_active_transaction_is_preserved(self):
        destination = self.root/'out'
        active_destination = self.root/'out.stage-active'
        stage, payload = self.owned_stage(active_destination, 'live')
        (payload/'keep.txt').write_text('active', encoding='utf-8')
        with output_module._acquisition_guard(active_destination):
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertEqual((payload/'keep.txt').read_text(encoding='utf-8'), 'active')

    def test_unrelated_literal_prefix_file_is_preserved(self):
        destination = self.root/'out'
        unrelated = self.root/'.out.stage-notes.txt'
        unrelated.write_text('unrelated', encoding='utf-8')
        with output_transaction(destination) as staging:
            (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual(unrelated.read_text(encoding='utf-8'), 'unrelated')

    def test_unmarked_literal_prefix_directory_is_preserved(self):
        destination = self.root/'out'
        unrelated = self.root/'.out.stage-unmarked'
        unrelated.mkdir()
        (unrelated/'keep.txt').write_text('unrelated', encoding='utf-8')
        with output_transaction(destination) as staging:
            (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((unrelated/'keep.txt').read_text(encoding='utf-8'), 'unrelated')

    def test_completed_exchange_private_reservation_is_cleaned(self):
        destination = self.root/'out'
        stage, payload = self.owned_stage(destination, 'completed')
        (payload/'result.txt').write_text('complete', encoding='utf-8')
        payload_identity = self.identity(payload)
        payload.rename(destination)
        private_reservation = stage/'payload'
        private_reservation.mkdir()
        write_reservation_metadata(stage, destination, private_reservation)
        with posix_transaction_filesystem():
            output_module._remove_stale(destination)
        self.assertFalse(stage.exists())
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertEqual(self.identity(destination), payload_identity)

    def test_owned_abandoned_stage_without_reservation_is_cleaned(self):
        destination = self.root/'out'
        stage, payload = self.owned_stage(destination, 'abandoned')
        (payload/'partial.txt').write_text('partial', encoding='utf-8')
        with posix_transaction_filesystem():
            output_module._remove_stale(destination)
        self.assertFalse(stage.exists())
        self.assertFalse(destination.exists())

    def test_stage_identity_conflict_preserves_both_temporary_directories(self):
        destination = self.root/'out'
        original_stage = self.root/'original-stage'
        foreign_stage = self.root/'.out.stage-foreign'
        with posix_transaction_filesystem(), self.assertRaises(InputError):
            with output_transaction(destination) as staging:
                stage = staging.parent
                stage.rename(original_stage)
                foreign_stage.mkdir()
                (foreign_stage/'keep.txt').write_text('foreign', encoding='utf-8')
        self.assertTrue(original_stage.is_dir())
        self.assertEqual((original_stage/'payload').is_dir(), True)
        self.assertEqual((foreign_stage/'keep.txt').read_text(encoding='utf-8'), 'foreign')
        self.assertFalse(destination.exists())

    def test_normal_success_publishes_payload_and_removes_owned_stage(self):
        destination = self.root/'out'
        before = {path.name for path in self.root.iterdir()}
        with output_transaction(destination) as staging:
            stage = staging.parent
            if os.name == 'posix':
                self.assertTrue((stage/'.stage.json').is_file())
            (staging/'nested').mkdir()
            (staging/'nested'/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'nested'/'result.txt').read_text(encoding='utf-8'),
                         'complete')
        self.assertFalse(stage.exists())
        self.assertEqual({path.name for path in self.root.iterdir()}, before | {'out'})

    def test_posix_success_exchanges_payload_and_cleans_private_reservation(self):
        destination = self.root/'out'
        with posix_transaction_filesystem():
            with output_transaction(destination) as staging:
                stage = staging.parent
                payload_identity = self.identity(staging)
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertEqual(self.identity(destination), payload_identity)
        self.assertFalse(stage.exists())

    def test_unsupported_posix_preserves_owned_temporary_state(self):
        destination = self.root/'out'
        native = output_module._rename_noreplace_posix
        with posix_transaction_filesystem(), \
                patch('frameledger.output._rename_noreplace_posix', native), \
                patch('frameledger.output.sys.platform', 'freebsd'), \
                self.assertRaises(InputError):
            with output_transaction(destination) as staging:
                stage = staging.parent
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertFalse(destination.exists())
        self.assertTrue((stage/'.stage.json').is_file())
        self.assertEqual((stage/'payload'/'result.txt').read_text(encoding='utf-8'), 'complete')


class PublicationRaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root/'source.mkv'
        make_video(self.video)

    def assert_no_transaction_leaks(self, before):
        after = {path.name for path in self.root.iterdir()}
        self.assertEqual(after, before)

    def patch_publish_rename(self, replacement):
        if os.name == 'posix':
            return patch('frameledger.output._rename_exchange_posix', replacement)
        return patch.object(Path, 'rename', replacement)

    def preserve_stage_for_cleanup(self, destination):
        stages = list(self.root.glob(f'.{destination.name}.stage-*'))
        self.assertEqual(len(stages), 1)
        stage = stages[0]
        self.assertTrue((stage/'.stage.json').is_file())
        self.addCleanup(shutil.rmtree, stage, ignore_errors=True)
        return stage.name

    def race_at_final_rename(self, destination):
        if os.name == 'posix':
            original = output_module._rename_exchange_posix

            def race(path, target):
                if Path(target) == destination and path.name == 'payload':
                    holder = self.root/(destination.name + '-reservation')
                    destination.rename(holder)
                    self.addCleanup(shutil.rmtree, holder, ignore_errors=True)
                    destination.mkdir()
                    (destination/'concurrent.txt').write_text('created by another writer', encoding='utf-8')
                    raise FileExistsError(17, 'destination appeared', str(destination))
                return original(path, target)
        else:
            original = Path.rename

            def race(path, target):
                if Path(target) == destination and path.name == 'payload':
                    destination.mkdir(exist_ok=True)
                    (destination/'concurrent.txt').write_text('created by another writer', encoding='utf-8')
                    raise FileExistsError(17, 'destination appeared', str(destination))
                return original(path, target)

        return race

    def deny_final_rename(self, destination, attempts):
        if os.name == 'posix':
            original = output_module._rename_exchange_posix

            def deny(path, target):
                if Path(target) == destination and path.name == 'payload':
                    attempts.append(path)
                    raise PermissionError(13, 'Access is denied', str(path))
                return original(path, target)
        else:
            original = Path.rename

            def deny(path, target):
                if Path(target) == destination and path.name == 'payload':
                    attempts.append(path)
                    raise PermissionError(13, 'Access is denied', str(path))
                return original(path, target)

        return deny

    def test_sample_concurrent_destination_is_not_overwritten(self):
        destination = self.root/'sample'
        before = {path.name for path in self.root.iterdir()}
        with self.patch_publish_rename(self.race_at_final_rename(destination)), \
                self.assertRaises(InputError):
            sample_video(self.video, ['0'], destination)
        self.assertEqual({path.name for path in destination.iterdir()}, {'concurrent.txt'})
        self.assertEqual((destination/'concurrent.txt').read_text(encoding='utf-8'),
                         'created by another writer')
        if os.name == 'posix':
            stage = self.preserve_stage_for_cleanup(destination)
            self.assert_no_transaction_leaks(before | {'sample', stage, 'sample-reservation'})
        else:
            self.assert_no_transaction_leaks(before | {'sample'})

    def test_demo_concurrent_destination_is_not_overwritten(self):
        destination = self.root/'demo'
        before = {path.name for path in self.root.iterdir()}
        with self.patch_publish_rename(self.race_at_final_rename(destination)), \
                self.assertRaises(InputError):
            make_demo(destination)
        self.assertEqual({path.name for path in destination.iterdir()}, {'concurrent.txt'})
        self.assertEqual((destination/'concurrent.txt').read_text(encoding='utf-8'),
                         'created by another writer')
        if os.name == 'posix':
            stage = self.preserve_stage_for_cleanup(destination)
            self.assert_no_transaction_leaks(before | {'demo', stage, 'demo-reservation'})
        else:
            self.assert_no_transaction_leaks(before | {'demo'})

    def test_sample_persistent_permission_error_leaves_no_output(self):
        destination = self.root/'denied'
        before = {path.name for path in self.root.iterdir()}
        attempts = []
        with self.patch_publish_rename(self.deny_final_rename(destination, attempts)), \
                patch('frameledger.output.time.sleep'), self.assertRaises(PermissionError):
            sample_video(self.video, ['0'], destination)
        self.assertGreater(len(attempts), 1)
        self.assertLess(len(attempts), 20)
        self.assertFalse(destination.exists())
        self.assert_no_transaction_leaks(before)

    def test_demo_persistent_permission_error_leaves_no_output(self):
        destination = self.root/'denied'
        before = {path.name for path in self.root.iterdir()}
        attempts = []
        with self.patch_publish_rename(self.deny_final_rename(destination, attempts)), \
                patch('frameledger.output.time.sleep'), self.assertRaises(PermissionError):
            make_demo(destination)
        self.assertGreater(len(attempts), 1)
        self.assertLess(len(attempts), 20)
        self.assertFalse(destination.exists())
        self.assert_no_transaction_leaks(before)

    def test_sample_retries_transient_denial_and_publishes_complete_payload(self):
        destination = self.root/'published'
        original = (output_module._rename_exchange_posix if os.name == 'posix'
                    else Path.rename)
        attempts = []

        def flaky(path, target, *expected):
            if Path(target) == destination and path.name == 'payload':
                attempts.append(path)
                if len(attempts) <= 2:
                    raise PermissionError(13, 'Access is denied', str(path))
            return original(path, target, *expected)

        with self.patch_publish_rename(flaky), patch('frameledger.output.time.sleep'):
            result = sample_video(self.video, ['0', '0.14'], destination)
        self.assertEqual(result['status'], 'sampled')
        self.assertEqual(len(attempts), 3)
        for name in ('manifest.json', 'report.json', 'index.html', 'frame-000000.png', 'frame-000002.png'):
            self.assertTrue((destination/name).is_file(), name)

    def test_matching_reservation_marker_recovers_crashed_empty_destination(self):
        destination = self.root/'recover'
        destination.mkdir()
        identity = output_module._reservation_identity(destination)
        stale = self.root/'.recover.stage-crashed'
        (stale/'payload').mkdir(parents=True)
        (stale/'payload'/'partial.txt').write_text('partial', encoding='utf-8')
        write_stage_metadata(stale, destination, stale/'payload')
        output_module._write_reservation_marker(stale, destination, identity)
        if os.name == 'posix':
            with output_module._acquisition_guard(destination):
                with self.assertRaisesRegex(InputError, 'another output transaction'):
                    with output_transaction(destination):
                        self.fail('recovery must wait for the destination guard')
            self.assertTrue(destination.is_dir())
            self.assertTrue(stale.exists())
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        else:
            # Windows keeps its public preflight refusal; recovery remains POSIX-only.
            with output_module._acquisition_guard(destination):
                output_module._remove_stale(destination)
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertFalse(stale.exists())

    @unittest.skipUnless(sys.platform.startswith(('linux', 'darwin')),
                         'native POSIX exchange directory rename')
    def test_posix_marker_precedes_visible_reservation(self):
        stage = self.root/'.marker-order.stage-test'
        staged = stage/'payload'
        staged.mkdir(parents=True)
        (staged/'result.txt').write_text('complete', encoding='utf-8')
        write_stage_metadata(stage, self.root/'marker-order', staged)
        destination = self.root/'marker-order'
        original = os.rename
        original_exchange = output_module._rename_exchange_posix
        calls = []
        payload_identity = output_module._reservation_identity(staged)

        def checked_rename(path, target):
            calls.append(path.name)
            if path.name == 'reservation':
                self.assertTrue((stage/'.reservation.json').is_file())
                self.assertFalse(destination.exists())
                original(path, target)
                identity = output_module._reservation_identity(destination)
                marker = output_module._read_reservation_marker(stage, destination)
                self.assertEqual(marker, (identity.st_dev, identity.st_ino))
            else:
                self.fail('payload publication must use an exchange')

        def checked_exchange(path, target):
            calls.append(path.name)
            self.assertEqual(path, staged)
            marker = output_module._read_reservation_marker(stage, destination)
            self.assertEqual(output_module._reservation_identity(target).st_ino, marker[1])
            original_exchange(path, target)
            self.assertEqual(output_module._reservation_identity(target).st_ino,
                             payload_identity.st_ino)

        with patch('frameledger.output._rename_noreplace_posix', checked_rename), \
                patch('frameledger.output._rename_exchange_posix', checked_exchange):
            output_module._publish_posix(staged, destination)
        self.assertEqual(calls, ['reservation', 'payload'])
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertEqual(list((stage/'payload').iterdir()), [])

    def test_empty_destination_without_reservation_marker_is_refused(self):
        destination = self.root/'unmarked'
        destination.mkdir()
        with self.assertRaises(InputError):
            with output_transaction(destination):
                self.fail('an unmarked empty destination must not be reused')
        self.assertTrue(destination.is_dir())
        self.assertEqual(list(destination.iterdir()), [])

    def test_foreign_empty_reservation_with_mismatched_marker_is_refused(self):
        destination = self.root/'foreign'
        destination.mkdir()
        other = self.root/'other'
        other.mkdir()
        stale = self.root/'.foreign.stage-crashed'
        stale.mkdir()
        (stale/'payload').mkdir()
        write_stage_metadata(stale, destination, stale/'payload')
        output_module._write_reservation_marker(
            stale, destination, output_module._reservation_identity(other))
        with output_module._acquisition_guard(destination):
            with self.assertRaises(InputError):
                output_module._remove_stale(destination)
        self.assertTrue(destination.is_dir())
        self.assertEqual(list(destination.iterdir()), [])
        self.assertTrue(stale.exists())

    def test_nonempty_reservation_with_matching_marker_is_refused(self):
        destination = self.root/'nonempty'
        destination.mkdir()
        identity = output_module._reservation_identity(destination)
        stale = self.root/'.nonempty.stage-crashed'
        stale.mkdir()
        (stale/'payload').mkdir()
        write_stage_metadata(stale, destination, stale/'payload')
        output_module._write_reservation_marker(stale, destination, identity)
        (destination/'keep.txt').write_text('foreign content', encoding='utf-8')
        with output_module._acquisition_guard(destination):
            with self.assertRaises(InputError):
                output_module._remove_stale(destination)
        self.assertEqual((destination/'keep.txt').read_text(encoding='utf-8'), 'foreign content')
        self.assertTrue(stale.exists())

    @unittest.skipUnless(sys.platform.startswith(('linux', 'darwin')),
                         'native POSIX no-replace directory rename')
    def test_posix_native_rename_refuses_to_replace_foreign_empty_directory(self):
        staged = self.root/'native-staged'
        staged.mkdir()
        (staged/'payload.txt').write_text('staged', encoding='utf-8')
        destination = self.root/'native-foreign'
        destination.mkdir()
        with self.assertRaises(FileExistsError):
            output_module._rename_noreplace_posix(staged, destination)
        self.assertEqual((staged/'payload.txt').read_text(encoding='utf-8'), 'staged')
        self.assertEqual(list(destination.iterdir()), [])

    def test_posix_native_abi_uses_no_replace_flags(self):
        staged = self.root/'abi-staged'
        destination = self.root/'abi-destination'
        cases = (
            ('linux', 'renameat2', (-100, os.fsencode(staged), -100,
                                    os.fsencode(destination), 1)),
            ('darwin', 'renamex_np', (os.fsencode(staged), os.fsencode(destination), 4)),
        )
        for platform, symbol, expected in cases:
            with self.subTest(platform=platform):
                native = Mock(return_value=0)
                library = SimpleNamespace(**{symbol: native})
                with patch('frameledger.output.sys.platform', platform), \
                        patch('ctypes.CDLL', return_value=library):
                    output_module._rename_noreplace_posix(staged, destination)
                self.assertEqual(native.call_args.args, expected)

    def test_posix_native_abi_uses_exchange_flags(self):
        staged = self.root/'abi-staged'
        destination = self.root/'abi-destination'
        cases = (
            ('linux', 'renameat2', (-100, os.fsencode(staged), -100,
                                    os.fsencode(destination), 2)),
            ('darwin', 'renamex_np', (os.fsencode(staged), os.fsencode(destination), 2)),
        )
        for platform, symbol, expected in cases:
            with self.subTest(platform=platform):
                native = Mock(return_value=0)
                library = SimpleNamespace(**{symbol: native})
                with patch('frameledger.output.sys.platform', platform), \
                        patch('ctypes.CDLL', return_value=library):
                    output_module._rename_exchange_posix(staged, destination)
                self.assertEqual(native.call_args.args, expected)

    def test_posix_native_rename_maps_existing_destination_to_file_exists(self):
        native = Mock(return_value=-1)
        library = SimpleNamespace(renameat2=native)
        with patch('frameledger.output.sys.platform', 'linux'), \
                patch('ctypes.CDLL', return_value=library), \
                patch('ctypes.get_errno', return_value=errno.EEXIST):
            with self.assertRaises(FileExistsError):
                output_module._rename_noreplace_posix(self.root/'staged', self.root/'foreign')

    def test_unsupported_posix_fails_closed_without_overwriting_rename(self):
        staged = self.root/'unsupported-staged'
        staged.mkdir()
        destination = self.root/'unsupported-destination'
        with patch('frameledger.output.sys.platform', 'freebsd'), \
                patch('ctypes.CDLL') as library, \
                patch.object(Path, 'rename', side_effect=AssertionError('overwriting rename')) as rename:
            with self.assertRaises(InputError):
                output_module._rename_noreplace_posix(staged, destination)
        library.assert_not_called()
        rename.assert_not_called()
        self.assertTrue(staged.is_dir())
        self.assertFalse(destination.exists())

    def test_crashed_stale_stage_and_legacy_lock_are_recovered(self):
        destination = self.root/'crashed'
        stale = self.root/'.crashed.stage-stale'
        (stale/'payload').mkdir(parents=True)
        (stale/'payload'/'partial.txt').write_text('partial', encoding='utf-8')
        write_stage_metadata(stale, destination, stale/'payload')
        (self.root/'.crashed.lock').write_bytes(b'')
        with output_transaction(destination) as staging:
            (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertFalse(stale.exists())
        self.assertFalse((self.root/'.crashed.lock').exists())

    def test_cleanup_error_after_publication_does_not_report_failure(self):
        destination = self.root/'published-cleanup'
        original = Path.unlink

        def deny_legacy_lock(path, *args, **kwargs):
            if path.name == '.published-cleanup.lock':
                raise PermissionError('injected legacy lock cleanup failure')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'unlink', deny_legacy_lock):
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')

    def test_stale_stage_cleanup_uses_literal_destination_prefix(self):
        destination = self.root/'victim[1]'
        other = self.root/'.victim1.stage-active'
        (other/'payload').mkdir(parents=True)
        (other/'payload'/'keep.txt').write_text('active', encoding='utf-8')
        with output_transaction(destination) as staging:
            (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((other/'payload'/'keep.txt').read_text(encoding='utf-8'), 'active')

    def test_guard_unlock_failure_does_not_mask_successful_publication(self):
        destination = self.root/'unlock-failure'
        if os.name == 'nt':
            import msvcrt
            original = msvcrt.locking

            def fail_unlock(descriptor, mode, length):
                if mode == msvcrt.LK_UNLCK:
                    raise PermissionError('injected unlock failure')
                return original(descriptor, mode, length)

            patcher = patch('msvcrt.locking', fail_unlock)
        else:
            import fcntl
            original = fcntl.flock

            def fail_unlock(descriptor, mode):
                if mode == fcntl.LOCK_UN:
                    raise PermissionError('injected unlock failure')
                return original(descriptor, mode)

            patcher = patch('fcntl.flock', fail_unlock)
        with patcher:
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')

    def test_demo_success_publishes_complete_payload(self):
        destination = self.root/'demo'
        receipt = make_demo(destination)
        self.assertEqual(receipt, {'valid': 'pass', 'tampered': 'fail',
                                   'source_sha256': receipt['source_sha256']})
        for name in ('index.html', 'demo-receipt.json', 'synthetic-vfr.mkv',
                     'samples/manifest.json', 'samples/report.json',
                     'valid/report.json', 'valid/index.html',
                     'tampered/report.json', 'tampered/index.html'):
            self.assertTrue((destination/name).is_file(), name)


if __name__ == '__main__':
    unittest.main()
