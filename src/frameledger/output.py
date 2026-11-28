"""Transactional output directories with crash-recoverable cooperative exclusion.

An OS-backed per-destination guard is released automatically on process exit.
Stale staging directories are removed only while that guard is held. This is not
a hostile-filesystem sandbox or a power-loss durability guarantee.
"""
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from .errors import InputError
from .local_io import local_path

_PUBLISH_DELAYS = (0, 0.05, 0.1, 0.2, 0.4, 0.8)
_REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)


def _same_identity(left, right):
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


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
        if os.name == 'posix':
            import fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise InputError('another output transaction holds this destination') from None
            except OSError:
                raise InputError('output lock cannot be acquired') from None
        else:
            import msvcrt
            try:
                if opened.st_size == 0:
                    os.write(descriptor, b'\0')
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise InputError('another output transaction holds this destination') from None
                raise InputError('output lock cannot be acquired') from None
        try:
            yield
        finally:
            try:
                if os.name == 'posix':
                    import fcntl
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                else:
                    import msvcrt
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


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
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            raise InputError('stale output staging path cannot be verified')


def _reservation_identity(destination):
    try:
        info = os.stat(destination, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE:
        raise InputError('output reservation identity changed')
    return info


def _release_reservation(destination, expected):
    try:
        current = os.stat(destination, follow_symlinks=False)
        if _same_identity(current, expected) and not any(destination.iterdir()):
            destination.rmdir()
    except OSError:
        pass


def _publish_posix(staged, destination):
    reserved = None
    try:
        for attempt, delay in enumerate(_PUBLISH_DELAYS, 1):
            if delay:
                time.sleep(delay)
            if reserved is None:
                if os.path.lexists(destination):
                    raise InputError('output appeared before publication')
                try:
                    destination.mkdir()
                except FileExistsError as exc:
                    raise InputError('output appeared before publication') from exc
                reserved = _reservation_identity(destination)
            else:
                current = _reservation_identity(destination)
                if current is None or not _same_identity(current, reserved):
                    raise InputError('output reservation changed during publication')
            try:
                staged.rename(destination)
                return
            except FileExistsError as exc:
                raise InputError('output appeared before publication') from exc
            except PermissionError:
                if attempt == len(_PUBLISH_DELAYS):
                    raise
            except OSError:
                raise
    finally:
        if reserved is not None:
            _release_reservation(destination, reserved)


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
                raise InputError('output appeared before publication')
            if attempt == len(_PUBLISH_DELAYS):
                raise
        except OSError:
            if os.path.lexists(destination):
                raise InputError('output appeared before publication')
            raise


def _publish(staged, destination):
    if os.name == 'posix':
        _publish_posix(staged, destination)
    else:
        _publish_windows(staged, destination)


@contextmanager
def output_transaction(destination):
    destination = local_path(destination)
    if os.path.lexists(destination):
        raise InputError('output exists; choose a new directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with _acquisition_guard(destination):
        _remove_stale(destination)
        if os.path.lexists(destination):
            raise InputError('output appeared during reservation')
        temporary = tempfile.mkdtemp(prefix='.' + destination.name + '.stage-', dir=destination.parent)
        staged = Path(temporary) / 'payload'
        staged.mkdir()
        try:
            yield staged
            _publish(staged, destination)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
