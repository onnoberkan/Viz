import hashlib
import os
from pathlib import Path
import subprocess


SHARED = 'Shared'
PROJECT_DATA = '001_data'
SAVED_FILE = 'UCSF_units_ECoG.json'
LOCATION = 'library-location.txt'
HEMISPHERES = ('left_hemisphere', 'right_hemisphere', 'unknown_hemisphere')


def valid_library(path):
    path = Path(path).expanduser().resolve()
    if not path.is_dir():
        return False
    try:
        return any(child.is_dir() and any((child / side).is_dir() for side in HEMISPHERES)
                   for child in path.iterdir())
    except OSError:
        return False


def project_library(delivery):
    return Path(delivery).parent.parent / SHARED / 'raw_UCSF'


def find_clinical(delivery, support):
    shared = Path(delivery).parent.parent / SHARED / 'clinical_data/clinical-data.json'
    return shared if shared.is_file() else Path(support) / 'clinical-data.json'


def find_support(delivery):
    project = Path(delivery).resolve().parent
    name = f"{project.name}-{hashlib.sha256(str(project).encode('utf-8')).hexdigest()[:8]}"
    return Path.home() / 'Library/Application Support/Viz working copy' / name


def find_saved_file(delivery):
    data = Path(delivery).parent / PROJECT_DATA
    return (data if data.is_dir() else Path(delivery)) / SAVED_FILE


def find_old_markings(delivery):
    delivery = Path(delivery)
    for folder in (delivery / 'Viz markings', delivery.parent / PROJECT_DATA / 'Viz markings',
                   delivery / 'Viz Test Support'):
        try:
            active = folder / (folder / 'active-review.txt').read_text().strip() / 'Data'
        except OSError:
            active = folder / 'Workspace/00 Viz/Data'
        if (active / 'recording_flags.db').is_file():
            return active
    return None


def find_library(delivery, support):
    delivery = Path(delivery)
    candidates = [os.environ.get('VIZ_RECORDINGS'), project_library(delivery), delivery / 'raw_UCSF']
    try:
        candidates.append((Path(support) / LOCATION).read_text().strip())
    except OSError:
        pass
    candidates += [delivery.parent / 'raw_UCSF', Path.home() / 'Desktop/raw_UCSF', Path.home() / 'Documents/raw_UCSF']
    for candidate in candidates:
        if candidate and valid_library(candidate):
            return Path(candidate).expanduser().resolve()
    in_project = (delivery.parent / PROJECT_DATA).is_dir()
    if not in_project and Path('/usr/bin/mdfind').is_file():
        try:
            result = subprocess.run(['/usr/bin/mdfind', '-name', 'raw_UCSF'],
                                    capture_output=True, text=True, timeout=3, check=False)
            for candidate in result.stdout.splitlines():
                if Path(candidate).name == 'raw_UCSF' and valid_library(candidate):
                    return Path(candidate).resolve()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def save_library(support, path):
    path = Path(path).expanduser().resolve()
    if not valid_library(path):
        raise ValueError('Choose the raw_UCSF folder containing patient folders.')
    location = Path(support) / LOCATION
    location.parent.mkdir(parents=True, exist_ok=True)
    location.write_text(str(path) + '\n')
    return path
