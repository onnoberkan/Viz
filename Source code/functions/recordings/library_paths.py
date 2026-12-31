import hashlib
import json
import os
from pathlib import Path


HEMISPHERE_FOLDERS = {'left_hemisphere': 'Left', 'right_hemisphere': 'Right', 'unknown_hemisphere': None}
SUPPORT = Path(os.environ['VIZ_SUPPORT']).resolve()
DATA = SUPPORT / 'Data'
CACHE = SUPPORT / 'Cache'
RECORDINGS = Path(os.environ['VIZ_RECORDINGS']).resolve()
CLINICAL = Path(os.environ.get('VIZ_CLINICAL', SUPPORT / 'clinical-data.json'))
SAVED_FILE = Path(os.environ.get('VIZ_SAVED_FILE', SUPPORT / 'UCSF_units_ECoG.json'))
_libraries = set()
_files = {}


def open_root(root):
    root = Path(root).resolve()
    if root.is_dir() and any(is_patient(child) for child in root.iterdir() if child.is_dir()):
        _libraries.add(root)
    load_file_records(root)
    return root


def load_file_records(root):
    _files.clear()
    if not is_library(root):
        return
    try:
        records = json.loads((DATA / 'library-files.json').read_text())['files']
        _files.update({Path(path).name: record for path, record in records.items() if isinstance(record, dict)})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass


def is_library(root):
    root = Path(root).resolve()
    return root == RECORDINGS or root in _libraries


def is_patient(folder):
    return any((Path(folder) / name).is_dir() for name in HEMISPHERE_FOLDERS)


def patient_parts(parts):
    parts = tuple(parts)
    for i, part in enumerate(parts[1:], 1):
        if part in HEMISPHERE_FOLDERS:
            return parts[:i]
    return None


def hemisphere_folder(path):
    name = Path(path).parent.name
    return HEMISPHERE_FOLDERS[name] if name in HEMISPHERE_FOLDERS else False


def file_record(path):
    return _files.get(Path(path).name, {})


def acquisition_name(path):
    return file_record(path).get('acquisition_name') or Path(path).stem


def library_root(path):
    path = Path(path).resolve()
    if path.is_file():
        path = path.parent
    for parent in (path, *path.parents):
        if not is_library(parent):
            continue
        relative = path.relative_to(parent).parts
        if not relative or (is_patient(parent / relative[0])
                            and (len(relative) == 1 or relative[1] in HEMISPHERE_FOLDERS)):
            return parent
    return path


def cache_dir(root):
    root = Path(root).resolve()
    return CACHE / f"{root.name}-{hashlib.sha256(str(root).encode('utf-8')).hexdigest()[:12]}"


def data_dir(root):
    return DATA if is_library(root) else None


def database_path(root):
    return DATA / 'recording_flags.db'
