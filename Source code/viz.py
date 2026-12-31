import builtins
import io
import os
from pathlib import Path
import sys

from functions.recordings.find_folders import (LOCATION, find_clinical, find_library, find_saved_file, find_support,
                                               project_library, save_library)


def delivery_directory():
    if os.environ.get('VIZ_DELIVERY'):
        return Path(os.environ['VIZ_DELIVERY'])
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parents[3]
    return Path(__file__).resolve().parents[1]


delivery = delivery_directory()
support = Path(os.environ.get('VIZ_SUPPORT') or find_support(delivery))
recordings = find_library(delivery, support)
if recordings is not None and recordings not in (project_library(delivery).resolve(),
                                                 (delivery / 'raw_UCSF').resolve()):
    location = support / LOCATION
    if not location.is_file() or location.read_text().strip() != str(recordings):
        save_library(support, recordings)
os.environ['VIZ_SUPPORT'] = str(support)
os.environ['VIZ_CLINICAL'] = str(find_clinical(delivery, support))
os.environ['VIZ_SAVED_FILE'] = str(find_saved_file(delivery))
os.environ['VIZ_DELIVERY'] = str(delivery)
os.environ['VIZ_RECORDINGS'] = str(recordings or support / 'No recordings')


def in_recordings(path):
    if isinstance(path, int):
        return False
    try:
        resolved = Path(os.fspath(path)).resolve()
    except (TypeError, ValueError, OSError):
        return False
    return ((recordings is not None and (resolved == recordings or recordings in resolved.parents)) or
            resolved.suffix.lower() in ('.map', '.mpx', '.plx'))


_open = builtins.open
_os_open = os.open


def read_only_open(file, mode='r', *args, **kwargs):
    if in_recordings(file) and any(flag in mode for flag in 'wax+'):
        raise PermissionError('Viz opens original recordings read-only')
    return _open(file, mode, *args, **kwargs)


def read_only_os_open(file, flags, *args, **kwargs):
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    if in_recordings(file) and flags & write_flags:
        raise PermissionError('Viz opens original recordings read-only')
    return _os_open(file, flags, *args, **kwargs)


builtins.open = read_only_open
io.open = read_only_open
os.open = read_only_os_open

if recordings is not None and not any(arg == '--root' or arg.startswith('--root=') for arg in sys.argv[1:]):
    sys.argv.extend(['--root', str(recordings)])

from functions.window.main import main

if __name__ == '__main__':
    main()
