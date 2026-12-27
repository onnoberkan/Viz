"""Find the recordings, the clinical data and the saved markings without sharing machine-specific paths.

The recordings and the clinical data are in Shared, next to the project folder. The markings are beside the app, and the
file to share is in the project's 001_data. In a clone of the repository they all sit beside the app."""

import os
from pathlib import Path
import subprocess


SHARED = 'Shared'
PROJECT_DATA = '001_data'
LOCATION = Path('Workspace/00 Viz/library-location.txt')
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
    """The folder with the markings, sorts and notes."""
    delivery = Path(delivery)
    choices = (delivery / 'Viz markings',
               delivery.parent / PROJECT_DATA / 'Viz markings',  # the place before version 3.14.0
               delivery / 'Viz Test Support')  # the name before version 3.13.2
    # An empty folder must not hide the one that holds the markings.
    return next((folder for folder in choices if any(folder.glob('*/*/Data/recording_flags.db'))),
                next((folder for folder in choices if folder.is_dir()), choices[0]))


def find_export(delivery, support):
    """The one file that holds everything to share."""
    project = Path(delivery).parent / PROJECT_DATA
    return (project if project.is_dir() else Path(support) / 'Exports') / 'UCSF_units_ECoG.json'


def find_library(delivery, support):
    delivery, support = Path(delivery), Path(support)
    saved = support / LOCATION
    candidates = []
    override = os.environ.get('VIZ_RECORDINGS')
    if override:
        candidates.append(override)
    candidates += [project_library(delivery), delivery / 'raw_UCSF']
    try:
        candidates.append(saved.read_text().strip())
    except OSError:
        pass
    candidates.extend((delivery.parent / 'raw_UCSF',
                       Path.home() / 'Desktop/raw_UCSF', Path.home() / 'Documents/raw_UCSF'))
    for candidate in candidates:
        if candidate and valid_library(candidate):
            return Path(candidate).expanduser().resolve()
    # Another project has a raw_UCSF with other patient numbers, so inside a project Viz asks instead of searching the Mac.
    in_project = (delivery.parent / PROJECT_DATA).is_dir()
    if not in_project and os.name == 'posix' and Path('/usr/bin/mdfind').is_file():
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
