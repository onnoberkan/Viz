"""Start Viz: find the recordings and markings, and open recordings read-only."""

import builtins
import io
import os
from pathlib import Path
import sys

from recording_locator import find_clinical, find_export, find_library, find_support, project_library, save_library


def delivery_directory():
    if os.environ.get('VIZ_DELIVERY'):
        return Path(os.environ['VIZ_DELIVERY'])
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parents[3]
    return Path(__file__).resolve().parents[2]


delivery = delivery_directory()
support = find_support(delivery)
recordings = find_library(delivery, support)
# Recordings in Shared or beside the app need no saved path, so the folder works on any Mac.
if recordings is not None and recordings not in (project_library(delivery).resolve(), (delivery / 'raw_UCSF').resolve()):
    location = support / 'Workspace/00 Viz/library-location.txt'
    if not location.is_file() or location.read_text().strip() != str(recordings):
        save_library(support, recordings)
os.environ['VIZ_SUPPORT'] = str(support)
os.environ['VIZ_CLINICAL'] = str(find_clinical(delivery, support))
os.environ['VIZ_EXPORT'] = str(find_export(delivery, support))
os.environ['VIZ_RECORDINGS'] = str(recordings or support / 'Workspace')


def in_recordings(path):
    if isinstance(path, int):
        return False
    try:
        resolved = Path(os.fspath(path)).resolve()
    except (TypeError, ValueError, OSError):
        return False
    return ((recordings is not None and (resolved == recordings or recordings in resolved.parents)) or
            resolved.suffix.lower() in ('.map','.mpx','.plx'))


_builtin_open = builtins.open
_io_open = io.open
_os_open = os.open


def read_only_open(file, mode='r', *args, **kwargs):
    if in_recordings(file) and any(flag in mode for flag in 'wax+'):
        raise PermissionError('Viz opens original recordings read-only')
    return _builtin_open(file, mode, *args, **kwargs)


def read_only_io_open(file, mode='r', *args, **kwargs):
    if in_recordings(file) and any(flag in mode for flag in 'wax+'):
        raise PermissionError('Viz opens original recordings read-only')
    return _io_open(file, mode, *args, **kwargs)


def read_only_os_open(file, flags, *args, **kwargs):
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    if in_recordings(file) and flags & write_flags:
        raise PermissionError('Viz opens original recordings read-only')
    return _os_open(file, flags, *args, **kwargs)


builtins.open = read_only_open
io.open = read_only_io_open
os.open = read_only_os_open

if recordings is not None and not any(arg == '--root' or arg.startswith('--root=') for arg in sys.argv[1:]):
    sys.argv.extend(['--root', str(recordings)])

from alpha_viewer import main  # noqa: E402


if __name__ == '__main__':
    main()
