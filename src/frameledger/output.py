"""Transactional output directories with crash-recoverable cooperative exclusion.

An OS-backed per-destination guard is released automatically on process exit.
Stale staging directories are removed only while that guard is held. This is not
a hostile-filesystem sandbox or a power-loss durability guarantee.
"""
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import InputError
from .local_io import local_path

_PUBLISH_DELAYS = (0, 0.05, 0.1, 0.2, 0.4, 0.8)
_REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
_RESERVATION_MARKER = '.reservation.json'
_RESERVATION_DIRECTORY = 'reservation'
_RESERVATION_VERSION = 1
_STAGE_MARKER = '.stage.json'
_STAGE_VERSION = 1
_RECOVERY_DIRECTORY = 'recovered-reservation'
_MAX_RESERVATION_MARKER = 8192


class _OwnershipConflict(InputError):
    """A private transaction path no longer has its recorded identity."""


def _same_identity(left, right):
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def _lock(descriptor):
    """Take the exclusive OS lock, mapping failure modes to one InputError."""
    if os.name == 'posix':
        import fcntl
        try:
            # typeshed exposes these members only on POSIX; this branch is the
            # unreachable half on Windows and vice versa. ``unused-ignore`` keeps
            # the same source clean whichever platform mypy is run on.
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)  # type: ignore[attr-defined, unused-ignore]
        except BlockingIOError:
            raise InputError('another output transaction holds this destination') from None
        except OSError:
            raise InputError('output lock cannot be acquired') from None
    else:
        import msvcrt
        try:
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b'\0')
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined, unused-ignore]
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise InputError('another output transaction holds this destination') from None
            raise InputError('output lock cannot be acquired') from None


def _unlock(descriptor):
    try:
        if os.name == 'posix':
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_UN)  # type: ignore[attr-defined, unused-ignore]
        else:
            import msvcrt
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined, unused-ignore]
    except OSError:
        pass


@contextmanager
def _acquisition_guard(destination):
    root = Path.home() / '.cache' / 'frameledger-locks'
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE:
            raise InputError('output lock namespace cannot be verified')
        canonical = os.path.normcase(os.path.realpath(destination.absolute()))
        path = root / (hashlib.sha256(os.fsencode(canonical)).hexdigest() + '.guard')
        try:
            before = path.lstat()
        except FileNotFoundError:
            before = None
        if before is not None and (not stat.S_ISREG(before.st_mode) or
                                   getattr(before, 'st_file_attributes', 0) & _REPARSE):
            raise InputError('output lock cannot be verified')
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    except InputError:
        raise
    except (OSError, RuntimeError):
        raise InputError('output lock cannot be opened') from None
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or (before is not None and not _same_identity(before, opened)):
            raise InputError('output lock identity cannot be verified')
        _lock(descriptor)
        try:
            yield
        finally:
            _unlock(descriptor)
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _destination_key(destination):
    return os.path.normcase(os.path.realpath(destination.absolute()))


def _write_metadata(marker, record, description):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = None
    try:
        descriptor = os.open(marker, flags, 0o600)
        stream = os.fdopen(descriptor, 'w', encoding='ascii', newline='\n')
        descriptor = None
        with stream:
            json.dump(record, stream, sort_keys=True, separators=(',', ':'))
            stream.write('\n')
    except OSError:
        raise InputError(description + ' cannot be written') from None
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass


def _read_metadata(marker, fields, description, version=_RESERVATION_VERSION):
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        descriptor = os.open(marker, flags)
    except FileNotFoundError:
        return None
    except OSError:
        raise InputError(description + ' cannot be verified') from None
    try:
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_RESERVATION_MARKER or
                    getattr(info, 'st_file_attributes', 0) & _REPARSE):
                raise InputError(description + ' cannot be verified')
            data = stream.read(_MAX_RESERVATION_MARKER + 1)
    except OSError:
        raise InputError(description + ' cannot be verified') from None
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    try:
        record = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise InputError(description + ' cannot be verified') from None
    if not isinstance(record, dict) or set(record) != fields:
        raise InputError(description + ' cannot be verified')
    if (type(record['version']) is not int or record['version'] != version or
            not isinstance(record['destination'], str)):
        raise InputError(description + ' cannot be verified')
    for field in fields - {'version', 'destination', 'transaction'}:
        if type(record[field]) is not int or record[field] < 0:
            raise InputError(description + ' cannot be verified')
    return record


def _write_reservation_marker(stage, destination, identity):
    record = {
        'version': _RESERVATION_VERSION,
        'destination': _destination_key(destination),
        'device': identity.st_dev,
        'inode': identity.st_ino,
    }
    _write_metadata(stage / _RESERVATION_MARKER, record, 'output reservation marker')


def _read_reservation_marker(stage, destination):
    record = _read_metadata(
        stage / _RESERVATION_MARKER, {'version', 'destination', 'device', 'inode'},
        'output reservation marker')
    if record is None:
        return None
    if record['destination'] != _destination_key(destination):
        raise InputError('output reservation marker cannot be verified')
    return record['device'], record['inode']


def _write_stage_marker(stage, destination, identity, payload):
    record = {
        'version': _STAGE_VERSION,
        'destination': _destination_key(destination),
        'transaction': stage.name,
        'device': identity.st_dev,
        'inode': identity.st_ino,
        'payload_device': payload.st_dev,
        'payload_inode': payload.st_ino,
    }
    _write_metadata(stage / _STAGE_MARKER, record, 'output stage marker')


def _read_stage_marker(stage, destination):
    try:
        info = stage.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE:
        raise _OwnershipConflict('output staging path identity changed')
    record = _read_metadata(
        stage / _STAGE_MARKER,
        {'version', 'destination', 'transaction', 'device', 'inode',
         'payload_device', 'payload_inode'},
        'output stage marker', _STAGE_VERSION)
    if record is None or record['destination'] != _destination_key(destination):
        return None
    if (record['version'] != _STAGE_VERSION or record['transaction'] != stage.name or
            (record['device'], record['inode']) != (info.st_dev, info.st_ino)):
        raise _OwnershipConflict('output staging path identity changed')
    return record


def _remove_owned_stage(stage, owner):
    current = _reservation_identity(stage)
    if current is None or (current.st_dev, current.st_ino) != (owner['device'], owner['inode']):
        raise _OwnershipConflict('output staging path identity changed')
    if _read_stage_marker(stage, Path(owner['destination'])) != owner:
        raise _OwnershipConflict('output staging ownership changed')
    shutil.rmtree(stage)


def _recover_stage(stage, destination, owner):
    """Recover private state using the platform's verified reservation protocol."""
    current = _reservation_identity(stage)
    if current is None or (current.st_dev, current.st_ino) != (owner['device'], owner['inode']):
        raise _OwnershipConflict('output staging path identity changed')
    if os.name != 'posix':
        # Preserve the existing Windows recovery behavior and public preflight.
        reservation = _read_reservation_marker(stage, destination)
        if reservation is not None and os.path.lexists(destination):
            current = _reservation_identity(destination)
            if (current is None or (current.st_dev, current.st_ino) != reservation or
                    any(destination.iterdir())):
                raise _OwnershipConflict('output reservation identity changed')
            try:
                destination.rmdir()
            except OSError:
                raise _OwnershipConflict('output reservation cannot be recovered') from None
        _remove_owned_stage(stage, owner)
        return
    payload_identity = (owner['payload_device'], owner['payload_inode'])
    payload = stage / 'payload'
    recovery = stage / _RECOVERY_DIRECTORY
    reservation = _read_reservation_marker(stage, destination)
    try:
        payload_info = os.stat(payload, follow_symlinks=False)
    except FileNotFoundError:
        payload_info = None
    if payload_info is not None and not stat.S_ISDIR(payload_info.st_mode):
        raise _OwnershipConflict('output staged payload identity changed')

    if os.path.lexists(recovery):
        recovered = _reservation_identity(recovery)
        if (reservation is None or recovered is None or
                (recovered.st_dev, recovered.st_ino) != reservation or
                (payload_info is None or
                 (payload_info.st_dev, payload_info.st_ino) != payload_identity) or
                os.path.lexists(destination)):
            raise _OwnershipConflict('output reservation recovery identity changed')
        _remove_owned_stage(stage, owner)
        return

    if reservation is None:
        if (os.path.lexists(destination) or payload_info is None or
                (payload_info.st_dev, payload_info.st_ino) != payload_identity):
            raise _OwnershipConflict('output staged payload identity changed')
        _remove_owned_stage(stage, owner)
        return

    try:
        destination_info = os.stat(destination, follow_symlinks=False)
    except FileNotFoundError:
        destination_info = None
    if destination_info is not None and not stat.S_ISDIR(destination_info.st_mode):
        raise _OwnershipConflict('output destination identity changed')
    destination_identity = (None if destination_info is None else
                            (destination_info.st_dev, destination_info.st_ino))

    if destination_identity == reservation:
        if (payload_info is None or
                (payload_info.st_dev, payload_info.st_ino) != payload_identity or
                any(destination.iterdir())):
            raise _OwnershipConflict('output reservation identity changed')
        _recover_reservation(stage, destination, reservation, payload_identity)
    elif destination_identity == payload_identity:
        # The exchange completed: the old, empty reservation is now at payload.
        if (payload_info is None or (payload_info.st_dev, payload_info.st_ino) != reservation or
                any(payload.iterdir())):
            raise _OwnershipConflict('output reservation recovery identity changed')
    else:
        raise _OwnershipConflict('output destination identity changed')
    _remove_owned_stage(stage, owner)


def _remove_stale(destination):
    legacy = destination.with_name('.' + destination.name + '.lock')
    if os.path.lexists(legacy):
        info = legacy.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size or getattr(info, 'st_file_attributes', 0) & _REPARSE:
            raise InputError('legacy output lock cannot be verified')
        legacy.unlink()
    prefix = '.' + destination.name + '.stage-'
    for path in destination.parent.iterdir():
        if not path.name.startswith(prefix):
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        # Prefix matches are only candidates. Files, links and unowned directories
        # (including active transactions for prefix-colliding destinations) survive.
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE:
            continue
        owner = _read_stage_marker(path, destination)
        if owner is not None:
            _recover_stage(path, destination, owner)


def _reservation_identity(destination):
    try:
        info = os.stat(destination, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE:
        raise InputError('output reservation identity changed')
    return info


def _rename_posix(source, destination, flags):
    import ctypes

    # Bind the platform string once. mypy folds a literal ``sys.platform``
    # comparison to the host platform and then treats the other branches as
    # unreachable, which leaves ``symbol``/``argtypes``/``arguments`` unbound at
    # the call site below. A plain ``str`` local keeps every branch visible to
    # the type checker while behaving identically at runtime.
    platform = sys.platform
    symbol: str
    argtypes: list[object]
    arguments: tuple[object, ...]
    if platform.startswith('linux'):
        symbol = 'renameat2'
        argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                    ctypes.c_char_p, ctypes.c_uint]
        arguments = (-100, os.fsencode(source), -100, os.fsencode(destination), flags)
    elif platform == 'darwin':
        symbol = 'renamex_np'
        argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        arguments = (os.fsencode(source), os.fsencode(destination), flags)
    else:
        raise InputError('atomic directory rename is unsupported on this POSIX platform')
    try:
        library = ctypes.CDLL(None, use_errno=True)
        native = getattr(library, symbol)
        native.argtypes = argtypes
        native.restype = ctypes.c_int
    except (AttributeError, OSError):
        raise InputError('atomic directory rename is unavailable') from None
    ctypes.set_errno(0)
    if native(*arguments) == 0:
        return
    code = ctypes.get_errno()
    error = OSError(code, os.strerror(code), os.fspath(destination))
    if code in (errno.EEXIST, errno.ENOTEMPTY):
        raise FileExistsError(error.errno, error.strerror, error.filename) from None
    if code in (errno.EACCES, errno.EPERM):
        raise PermissionError(error.errno, error.strerror, error.filename) from None
    raise error


def _rename_noreplace_posix(staged, destination):
    _rename_posix(staged, destination, 1 if sys.platform.startswith('linux') else 4)


def _rename_exchange_posix(staged, destination):
    _rename_posix(staged, destination, 2)


def _exchange_reservation(staged, destination, reservation_identity, payload_identity):
    current = _reservation_identity(destination)
    private = _reservation_identity(staged)
    if (current is None or (current.st_dev, current.st_ino) != reservation_identity or
            private is None or (private.st_dev, private.st_ino) != payload_identity or
            any(destination.iterdir())):
        raise _OwnershipConflict('output reservation changed during publication')
    _rename_exchange_posix(staged, destination)
    current = _reservation_identity(destination)
    private = _reservation_identity(staged)
    if (current is None or (current.st_dev, current.st_ino) != payload_identity or
            private is None or (private.st_dev, private.st_ino) != reservation_identity or
            any(staged.iterdir())):
        raise _OwnershipConflict('output reservation changed during publication')


def _recover_reservation(stage, destination, reservation_identity, payload_identity):
    """Move a verified reservation into private state, never delete its pathname."""
    private = _reservation_identity(stage / 'payload')
    if private is None or (private.st_dev, private.st_ino) != payload_identity:
        raise _OwnershipConflict('output staged payload identity changed')
    current = _reservation_identity(destination)
    if current is None:
        return
    if (current.st_dev, current.st_ino) != reservation_identity or any(destination.iterdir()):
        raise _OwnershipConflict('output reservation changed during publication')
    recovery = stage / _RECOVERY_DIRECTORY
    try:
        _rename_noreplace_posix(destination, recovery)
    except FileExistsError:
        raise _OwnershipConflict('output reservation recovery path already exists') from None
    recovered = _reservation_identity(recovery)
    if (recovered is None or
            (recovered.st_dev, recovered.st_ino) != reservation_identity or
            os.path.lexists(destination)):
        raise _OwnershipConflict('output reservation recovery identity changed')


def _publish_posix(staged, destination):
    stage = staged.parent
    owner = _read_stage_marker(stage, destination)
    if owner is None:
        raise _OwnershipConflict('output staging ownership cannot be verified')
    payload = _reservation_identity(staged)
    if payload is None or (payload.st_dev, payload.st_ino) != (
            owner['payload_device'], owner['payload_inode']):
        raise _OwnershipConflict('output staged payload identity changed')
    payload_identity = (payload.st_dev, payload.st_ino)
    reservation = stage / _RESERVATION_DIRECTORY
    reservation.mkdir()
    identity = _reservation_identity(reservation)
    _write_reservation_marker(stage, destination, identity)
    reservation_identity = (identity.st_dev, identity.st_ino)
    reservation_moved = False
    exchanged = False
    try:
        for attempt, delay in enumerate(_PUBLISH_DELAYS, 1):
            if delay:
                time.sleep(delay)
            try:
                _rename_noreplace_posix(reservation, destination)
            except FileExistsError as exc:
                raise InputError('output appeared before publication') from exc
            except PermissionError:
                if os.path.lexists(destination):
                    raise InputError('output appeared before publication') from None
                if attempt == len(_PUBLISH_DELAYS):
                    raise
                continue
            reservation_moved = True
            current = _reservation_identity(destination)
            if current is None or (current.st_dev, current.st_ino) != reservation_identity:
                raise _OwnershipConflict('output reservation changed during publication')
            break
        for attempt, delay in enumerate(_PUBLISH_DELAYS, 1):
            if delay:
                time.sleep(delay)
            try:
                _exchange_reservation(staged, destination, reservation_identity, payload_identity)
                exchanged = True
                current = _reservation_identity(destination)
                if current is None or (current.st_dev, current.st_ino) != payload_identity:
                    raise _OwnershipConflict('output destination identity changed after publication')
                return
            except PermissionError:
                current = _reservation_identity(destination)
                if current is None or (current.st_dev, current.st_ino) != reservation_identity:
                    raise _OwnershipConflict('output reservation changed during publication') from None
                if attempt == len(_PUBLISH_DELAYS):
                    raise
            except FileExistsError as exc:
                raise InputError('output appeared before publication') from exc
    finally:
        if reservation_moved and not exchanged:
            _recover_reservation(stage, destination, reservation_identity, payload_identity)


def _publish_windows(staged, destination):
    for attempt, delay in enumerate(_PUBLISH_DELAYS, 1):
        if delay:
            time.sleep(delay)
        if os.path.lexists(destination):
            raise InputError('output appeared before publication')
        try:
            staged.rename(destination)
            return
        except FileExistsError as exc:
            raise InputError('output appeared before publication') from exc
        except PermissionError:
            if os.path.lexists(destination):
                raise InputError('output appeared before publication') from None
            if attempt == len(_PUBLISH_DELAYS):
                raise
        except OSError:
            if os.path.lexists(destination):
                raise InputError('output appeared before publication') from None
            raise


def _publish(staged, destination):
    if os.name == 'posix':
        _publish_posix(staged, destination)
    else:
        _publish_windows(staged, destination)


@contextmanager
def destination_guard(destination):
    """Hold the OS-backed exclusive guard for one destination's full transaction."""
    with _acquisition_guard(local_path(destination)):
        yield


@contextmanager
def output_transaction(destination):
    destination = local_path(destination)
    if os.name != 'posix' and os.path.lexists(destination):
        raise InputError('output exists; choose a new directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination_guard(destination):
        _remove_stale(destination)
        if os.path.lexists(destination):
            raise InputError('output appeared during reservation')
        temporary = tempfile.mkdtemp(prefix='.' + destination.name + '.stage-', dir=destination.parent)
        staged = Path(temporary) / 'payload'
        staged.mkdir()
        owner = None
        try:
            identity = _reservation_identity(Path(temporary))
            payload = _reservation_identity(staged)
            _write_stage_marker(Path(temporary), destination, identity, payload)
            owner = _read_stage_marker(Path(temporary), destination)
            yield staged
            if owner is not None:
                current = _reservation_identity(Path(temporary))
                if current is None or (current.st_dev, current.st_ino) != (
                        owner['device'], owner['inode']):
                    raise _OwnershipConflict('output staging path identity changed')
            _publish(staged, destination)
        finally:
            if owner is None:
                shutil.rmtree(temporary, ignore_errors=True)
            else:
                _recover_stage(Path(temporary), destination, owner)
