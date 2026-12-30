"""Build a comparison from verified snapshot rows and matching local recordings."""

from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3

import alpha_reader as reader
import channel_quality
from channel_roles import ChannelRoleStore
from recording_flags import RecordingFlags
from recording_spans import RecordingSpan, SpanStore
from review_sharing import check, rebase_sorts, recording_file, table_columns, trusted_database, verify_recordings
from spike_sorting import SpikeSortStore, channel_identity
from unit_acceptance import UnitAcceptanceStore


VIEWS = {
    'EMG spans': 'Crop Data',
    'Recording quality': 'Crop Data',
    'Sorting span': 'Crop Data',
    'Saved crop choice': 'Crop Data',
    'Spike channel choice': 'Crop Data',
    'Channel label': 'Spectra',
    'Legacy channel label': 'Spectra',
    'Spike sort': 'Sort spikes',
    'Unit review': 'Sort spikes',
}


class PreviewFlags(RecordingFlags):
    """Give the existing views their own in-memory annotation store."""

    def __init__(self, root, rows):
        self.root = Path(root).resolve()
        self.connection = trusted_database(':memory:')
        try:
            with self.connection:
                for table, row in rows:
                    columns = table_columns(self.connection, table)
                    if set(row) != set(columns):
                        raise ValueError(f'Unsupported {table} columns in this version.')
                    names = ','.join(f'"{name}"' for name in columns)
                    fields = ','.join('?' for _ in columns)
                    self.connection.execute(f'INSERT INTO "{table}" ({names}) VALUES ({fields})',
                                            [row[name] for name in columns])
        except Exception:
            self.close()
            raise

    def connect(self):
        if self.connection is None:
            raise RuntimeError('This comparison is closed.')
        return self.connection

    def is_good(self, view):
        key, _ = self.identity(view)
        row = self.connect().execute('SELECT good FROM recording_flags WHERE recording_id=?', (key,)).fetchone()
        return bool(row and row[0])


@dataclass
class Preview:
    rows: list
    roles: dict
    sort: tuple | None = None


@dataclass
class PreviewPair:
    view: reader.Trajectory
    relative: str
    patient: str
    channels: list
    focus: list
    qualities: dict
    sides: list


def load_recording(path, cancelled):
    check(cancelled)
    if not path.is_file():
        raise FileNotFoundError(f'Local recording is missing: {path}')
    views, issues = reader.recordings([path])
    check(cancelled)
    if issues:
        raise ValueError(issues[0])
    return views[0]


def select_recording(root, indices, change, active_paths, progress, cancelled):
    subject = change.subject_id
    if change.category != 'Channel label':
        relatives = next((index.sources[subject] for index in indices if subject in index.sources), [])
        if len(relatives) != 1:
            raise ValueError('This change does not identify a single recording.')
        relative = relatives[0]
        return relative, load_recording(recording_file(root, relative), cancelled)

    # A patient label applies across matching PLX channels. Compare the
    # same raw recording on both sides, preferring the one already open.
    patient = subject.removeprefix('patient:')
    common = indices[0].raw_files.keys() & indices[1].raw_files.keys()
    choices = sorted(relative for relative in common if relative.lower().endswith('.plx')
                     and RecordingFlags.patient_scope([relative]) == patient
                     and indices[0].raw_files[relative]['sha256'] == indices[1].raw_files[relative]['sha256'])
    choices.sort(key=lambda relative: relative not in active_paths)
    selector = tuple(json.loads((change.after or change.before).channel_key))
    for relative in choices:
        progress(f'Finding the labeled channel in {Path(relative).name}…')
        try:
            view = load_recording(recording_file(root, relative), cancelled)
        except InterruptedError:
            raise
        except (OSError, ValueError):
            continue
        if any(RecordingFlags.channel_selector(channel.key) == selector for channel in reader.channel_options(view)):
            return relative, view
    raise ValueError(f'No matching local PLX recording shared by both versions contains {change.channel}.')


def sort_preview(flags, view, channels, rows, key, traces, cancelled):
    channel = next((channel for channel in channels if channel.key == key), None)
    if channel is None:
        raise ValueError('The sorted channel is missing from the local recording.')
    row = next((row for table, row in rows if table == 'spike_sorts'
                and row['channel_key'] == channel_identity(channel)), None)
    span = RecordingSpan(row['span_start'], row['span_end']) if row else SpanStore(flags).load(view)
    if span is None:
        raise ValueError('This version has no sorting span for the recording.')
    span.validate(view.duration)
    if key not in traces:
        resolved = reader.resolve_channels([channel], cancelled=cancelled)[0]
        traces[key] = reader.read_channel(resolved, 0., view.duration)
    pieces = traces[key]
    check(cancelled)
    result = SpikeSortStore(flags).load(view, channel, span, preview=pieces)
    review = UnitAcceptanceStore(flags).load(view, channel) if result is not None else None

    cardiac = next((candidate for candidate in channels if any(
        label in candidate.name.lower() for label in ('ecg','ekg','pulse','cardiac'))), None)
    cardiac_trace = None
    if cardiac is not None:
        resolved = reader.resolve_channels([cardiac], cancelled=cancelled)[0]
        cardiac_trace = (cardiac.name, reader.read_channel(resolved, span.start, span.end))
    return channel, span, result, review, pieces if result is None else None, row is not None, cardiac_trace


def prepare_pair(root, indices, change, active_paths, *, progress, cancelled):
    kind = VIEWS[change.category]
    relative, view = select_recording(root, indices, change, active_paths, progress, cancelled)
    patient_key = RecordingFlags.patient_scope([relative])
    patient = Path(patient_key).name or Path(relative).parent.name
    subjects = ('', 'patient:' + patient_key, 'patient:' + patient, RecordingFlags(root).identity(view)[0])
    # A short patient key and a relative patient key can be identical.
    subjects = tuple(dict.fromkeys(subjects))
    channels = reader.channel_options(view)
    key = tuple(json.loads((change.after or change.before).channel_key or '[]'))
    focus = [c.key for c in channels if c.key == key or RecordingFlags.channel_selector(c.key) == key]
    tables = {
        'Crop Data': {'crop_reviews', 'recording_flags', 'recording_spans', 'spike_sorts', 'unit_acceptance',
                      'patient_good_ecog', 'patient_channel_labels', 'recording_channel_labels',
                      'channel_label_migrations'},
        'Spectra': {'patient_channel_labels', 'recording_channel_labels', 'channel_label_migrations'},
        'Sort spikes': {'recording_spans', 'spike_sorts', 'unit_acceptance'},
    }[kind]

    verified, traces = {}, {}
    sides = []
    for title, index in zip(('Before', 'After'), indices):
        progress(f'Loading {title.lower()} annotations for {Path(relative).name}…')
        expected = index.raw_files.get(relative)
        if expected is None:
            sides.append('This recording is absent from this version.')
            continue
        try:
            identity = expected['size'], expected['sha256']
            if identity not in verified:
                verified[identity] = verify_recordings(root, {'raw_files': {relative: expected}},
                                                       lambda _: None, cancelled)
            local = verified[identity]
            rows = list(index.rows(subjects, tables, cancelled))
            with closing(PreviewFlags(root, rows)) as flags:
                rebase_sorts(flags.connect(), index.raw_files, local)
                if kind == 'Crop Data':
                    # The GUI creates a fresh in-memory store on its own thread.
                    for table, row in rows:
                        if table == 'spike_sorts':
                            row['source_signature'] = flags.connect().execute(
                                'SELECT source_signature FROM spike_sorts WHERE recording_id=? AND channel_key=?',
                                (row['recording_id'], row['channel_key'])).fetchone()[0]
                    sides.append(Preview(rows, {}))
                elif kind == 'Spectra':
                    roles = ChannelRoleStore(flags).load(view)
                    if change.category == 'Legacy channel label':
                        roles.pop(key, None)
                        roles.update({tuple(json.loads(row['channel_key'])): row['label'] for table, row in rows
                                      if table == 'recording_channel_labels'})
                    sides.append(Preview([], roles))
                else:
                    sides.append(Preview([], {}, sort_preview(flags, view, channels, rows, key, traces, cancelled)))
        except InterruptedError:
            raise
        except (KeyError, OSError, ValueError, TypeError, sqlite3.Error) as error:
            sides.append(str(error))
    qualities = {}
    if kind == 'Spectra' and any(isinstance(side, Preview) for side in sides):
        progress(f'Calculating spectra for {Path(relative).name}…')
        qualities = channel_quality.qualities(channels, cancelled=cancelled)
    return PreviewPair(view, relative, patient, channels, focus, qualities, sides)
