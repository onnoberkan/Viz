import hashlib
import json
import os
import uuid
from pathlib import Path

HEMISPHERE_FOLDERS = {'left_hemisphere': 'Left', 'right_hemisphere': 'Right', 'unknown_hemisphere': None}
LOCATION = 'library-location.txt'
SUPPORT = Path(os.environ['VIZ_SUPPORT']).resolve()
WORKSPACE = SUPPORT / 'Workspace/00 Viz'
RECORDINGS = Path(os.environ['VIZ_RECORDINGS']).resolve()
CLINICAL = Path(os.environ.get('VIZ_CLINICAL', SUPPORT / 'clinical-data.json'))
EXPORT = Path(os.environ.get('VIZ_EXPORT', SUPPORT / 'Exports/UCSF_units_ECoG.json'))   # the one file to share
RESULTS = EXPORT.parent / 'results'   # the lists behind the figures, when Viz is in its project
CACHE_ROOT = SUPPORT / 'Cache'
_workspaces = {}
_files = {}


def active_workspace():
    try:
        relative = (SUPPORT / 'active-review.txt').read_text().strip()
        selected = (SUPPORT / relative).resolve()
        if (selected.parent == (SUPPORT / 'Review copies').resolve()
                and (selected / 'Data/recording_flags.db').is_file()):
            return selected
    except OSError:
        pass
    return WORKSPACE


def select_workspace(path):
    selected = Path(path).resolve()
    if selected != WORKSPACE and (selected.parent != (SUPPORT / 'Review copies').resolve()
                                      or not (selected / 'Data/recording_flags.db').is_file()):
        raise ValueError('Choose a completed Viz review copy.')
    SUPPORT.mkdir(parents=True, exist_ok=True)
    temporary = SUPPORT / f'.active-review-{uuid.uuid4().hex}.tmp'
    try:
        with temporary.open('x') as file:
            file.write(str(selected.relative_to(SUPPORT)))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, SUPPORT / 'active-review.txt')
    finally:
        temporary.unlink(missing_ok=True)


def open_root(root):
    _files.clear()
    root = Path(root).resolve()
    library = root
    try:
        lines = (root / '00 Viz' / LOCATION).read_text().splitlines()
        location = next(line.strip() for line in lines if line.strip() and not line.startswith('#'))
        selected = (root / location).resolve()
        if selected.is_dir():
            library = selected
            _workspaces[library] = WORKSPACE
    except (OSError, StopIteration):
        pass
    if library.is_dir() and any(is_patient(child) for child in library.iterdir() if child.is_dir()):
        _workspaces[library] = WORKSPACE
    found = workspace(library)
    if found:
        try:
            records = json.loads((found / 'Data/library-files.json').read_text())['files']
            _files.update({Path(path).name: record for path, record in records.items() if isinstance(record, dict)})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return library


def workspace(root):
    root = Path(root).resolve()
    if root in (RECORDINGS, WORKSPACE.parent) or (root / '00 Viz').is_dir():
        return active_workspace()
    return active_workspace() if root in _workspaces else None


def is_library(root):
    return workspace(root) is not None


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
        if not relative or (is_patient(parent / relative[0]) and
                            (len(relative) == 1 or relative[1] in HEMISPHERE_FOLDERS)):
            return parent
    return path


def cache_dir(root):
    root = Path(root).resolve()
    return CACHE_ROOT / f"{root.name}-{hashlib.sha256(str(root).encode('utf-8')).hexdigest()[:12]}"


def data_dir(root):
    found = workspace(root)
    return found / 'Data' if found else None


def database_path(root):
    return active_workspace() / 'Data/recording_flags.db'
