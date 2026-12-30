"""Saved good_channels versions and comparisons of their annotation rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
from os import fstat, link
from pathlib import Path
import tempfile
import uuid

import numpy as np

from crop_data import canonical_tremors
from review_sharing import FORMAT, LEGACY_FORMAT, check, decode_row, packed, parse, read_field, read_line


@dataclass(frozen=True)
class Version:
    path: Path
    id: str
    parent_id: str | None
    author: str
    created_at: datetime

    @property
    def label(self):
        local = self.created_at.astimezone().strftime('%Y-%m-%d %H:%M:%S')
        return f'{local} · {self.author} · {self.id[:8]}'


def new_version(author, parent_id):
    return {'id': uuid.uuid4().hex, 'parent_id': parent_id, 'author': author}


def read_header(file, path):
    if read_line(file) != '{' or read_field(file, 'format') not in (FORMAT, LEGACY_FORMAT):
        raise ValueError('Choose a complete Viz v4 or v5 markings export.')
    manifest = read_field(file, 'manifest')
    saved = manifest.get('version', {})
    if (not isinstance(saved, dict) or ('id' in saved and not isinstance(saved['id'], str))
            or ('parent_id' in saved and saved['parent_id'] is not None and not isinstance(saved['parent_id'], str))):
        raise ValueError('Invalid version details in the export.')
    created = datetime.fromisoformat(manifest['created_at'])
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    version = Version(path, str(saved.get('id') or hashlib.sha256(packed(manifest).encode()).hexdigest()),
                      saved.get('parent_id'), str(saved.get('author') or 'Unknown author'), created)
    return version, manifest


def list_versions(folder):
    versions = {}
    for path in sorted(Path(folder).glob('*.json')):
        try:
            with path.open(encoding='utf-8') as file:
                version, _ = read_header(file, path)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        versions.setdefault(version.id, version)
    return sorted(versions.values(), key=lambda version: (version.created_at, version.id), reverse=True)


@dataclass(eq=False)
class SortEvents:
    samples: np.ndarray
    runs: np.ndarray
    labels: np.ndarray
    unit: str

    @classmethod
    def read(cls, payload):
        with np.load(io.BytesIO(payload), allow_pickle=False) as events:
            labels = events['labels']
            if 'sample_indices' in events and 'run_indices' in events:
                return cls(events['sample_indices'], events['run_indices'], labels, 'sample')
            return cls(events['times'], np.zeros(len(labels), dtype=np.int64), labels, 'seconds')

    @property
    def digest(self):
        digest = hashlib.sha256(self.unit.encode())
        for array in (self.samples, self.runs, self.labels):
            dtype = '<f8' if array.dtype.kind == 'f' else '<i8'
            digest.update(np.asarray(array, dtype=dtype).tobytes())
        return digest.hexdigest()

    def assignments(self):
        return dict(zip(zip(self.runs.tolist(), self.samples.tolist()), self.labels.tolist()))


@dataclass
class Marking:
    value: object
    events: SortEvents | None = None
    channel_key: str = ''


@dataclass
class Snapshot:
    version: Version
    subjects: dict
    markings: dict
    preview: PreviewIndex | None = None


@dataclass
class Change:
    subject: str
    category: str
    channel: str
    before: Marking | None
    after: Marking | None
    subject_id: str = ''

    @property
    def status(self):
        return 'Added' if self.before is None else 'Removed' if self.after is None else 'Changed'


TRACKED_TABLES = {
    'recording_flags', 'neuron_notes', 'recording_spans', 'crop_reviews',
    'spike_sorts', 'unit_acceptance', 'patient_good_ecog',
    'patient_channel_labels', 'recording_channel_labels', 'patient_channels',
    'patient_channel_modes', 'spike_features',
}


PREVIEW_TABLES = {
    'recording_flags', 'recording_spans', 'crop_reviews', 'spike_sorts',
    'unit_acceptance', 'patient_good_ecog', 'patient_channel_labels',
    'recording_channel_labels', 'channel_label_migrations',
}


def file_stamp(file):
    stat = fstat(file.fileno())
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@dataclass
class PreviewIndex:
    path: Path
    stamp: tuple
    raw_files: dict
    sources: dict
    layout: dict
    offsets: dict

    def rows(self, subjects, tables, cancelled):
        with self.path.open(encoding='utf-8') as file:
            if file_stamp(file) != self.stamp:
                raise ValueError('This version changed on disk. Compare the versions again.')
            for subject in subjects:
                for table, offset in self.offsets.get(subject, ()):
                    if table not in tables:
                        continue
                    check(cancelled)
                    file.seek(offset)
                    values = decode_row(parse(read_line(file).removeprefix(','))['values'])
                    yield table, dict(zip(self.layout[table]['columns'], values, strict=True))
            if file_stamp(file) != self.stamp:
                raise ValueError('This version changed on disk. Compare the versions again.')


def readable_channel(key):
    name, number, rate, amplitude, gain = json.loads(key)
    return f'{name} · channel {number} · {rate} Hz · amp {amplitude} · gain {gain}'


def describe_selector(selector):
    if isinstance(selector, (list, tuple)) and len(selector) == 2:
        return f'Channel {selector[1]}' if selector[0] == 'id' else str(selector[1])
    return str(selector)


def add_markings(markings, subjects, table, row):
    subject = row.get('recording_id') or 'patient:' + (row.get('patient_key') or row['patient'])
    if 'source_files' in row:
        subjects[subject] = ' + '.join(json.loads(row['source_files']))

    def add(category, value, key='', events=None, channel_key=''):
        markings[subject, category, key] = Marking(value, events, channel_key)

    if table == 'recording_flags':
        add('Recording quality', 'Good recording' if row['good'] else 'Not marked good')
    elif table == 'neuron_notes':
        if row['note']:
            add('Neuron notes', row['note'])
    elif table == 'recording_spans':
        add('Sorting span', {'Start (s)': row['start_seconds'], 'End (s)': row['end_seconds']})
    elif table == 'crop_reviews':
        for key, intervals in canonical_tremors(json.loads(row['tremors'])).items():
            if intervals:
                add('EMG spans', [f'{span[0]}–{span[1]} s   '
                                  f'{(span[2] if len(span) > 2 and span[2] else "movement")}'
                                  for span in sorted(intervals, key=lambda span: tuple(span[:2]))],
                    readable_channel(key), channel_key=key)
        if row['spike_channel']:
            add('Spike channel choice', readable_channel(row['spike_channel']))
        if row['crop_basis'] != 'span' and (row['crop_start'] is not None or row['requested_spikes'] is not None):
            add('Saved crop choice', {'Mode': row['crop_basis'], 'Requested spikes': row['requested_spikes'],
                                      'Start (s)': row['crop_start'], 'End (s)': row['crop_end']})
    elif table == 'spike_sorts':
        events = SortEvents.read(row['events'])
        numbers, counts = np.unique(events.labels, return_counts=True)
        p = json.loads(row['parameters'])
        value = {'Selected cluster': row['selected_cluster'] + 1, 'Spikes': int(len(events.labels)),
                 'Spikes per cluster': {int(n) + 1: int(c) for n, c in zip(numbers, counts)},
                 'Start (s)': row['span_start'], 'End (s)': row['span_end'],
                 'Sample rate (Hz)': row['sampling_rate'],
                 'Sort settings': {name: p[name] for name in ('threshold_sd','filtering','filter_hz',
                                   'filter_order','refractory_ms','before_ms','after_ms','polarity') if name in p}}
        add('Spike sort', value, readable_channel(row['channel_key']), events, row['channel_key'])
    elif table == 'unit_acceptance':
        value = {'Decision': row['decision'], 'Selected cluster': row['selected_cluster'] + 1}
        value.update({key.replace('_', ' ').capitalize(): row[key] for key in
                      ('notes','cardiac','cardiac_evidence','distinct_waveforms','clear_refractory')})
        add('Unit review', value, readable_channel(row['channel_key']), channel_key=row['channel_key'])
    elif table in ('patient_good_ecog', 'patient_channels'):
        selectors = json.loads(row['channel_selectors'])
        add('Good ECoG channels' if table == 'patient_good_ecog' else 'Visible channels',
            sorted(describe_selector(item) for item in selectors))
    elif table == 'patient_channel_modes':
        add('Automatic channel selection', bool(row['automatic']))
    elif table == 'patient_channel_labels':
        add('Channel label', row['label'], describe_selector(json.loads(row['channel_selector'])),
            channel_key=row['channel_selector'])
    elif table == 'recording_channel_labels':
        add('Legacy channel label', row['label'], readable_channel(row['channel_key']), channel_key=row['channel_key'])
    elif table == 'spike_features':
        results = json.loads(row['results'])
        results.pop('sort_token', None)
        add('Saved spike features', results, f'{readable_channel(row["channel_key"])} · {row["method"]}')


def read_snapshot(path, cancelled=lambda: False, *, index_previews=False):
    """Stream annotated values contained in an export and check their integrity."""
    path = Path(path)
    markings, subjects = {}, {}
    offsets, sources = {}, {}
    with path.open(encoding='utf-8') as file:
        stamp = file_stamp(file)
        version, manifest = read_header(file, path)
        layout = manifest['tables']
        if read_line(file) != '"review_rows":[':
            raise ValueError('This export is missing the saved annotations.')
        counts = dict.fromkeys(layout, 0)
        digests = {table: hashlib.sha256() for table in layout}
        while True:
            offset = file.tell() if index_previews else None
            line = read_line(file)
            if line == '],':
                break
            check(cancelled)
            line = line.removeprefix(',')
            # The writer puts the table first. Skip decoding large legacy history arrays.
            if not line.startswith('{"table":"') or '","values":' not in line[:160]:
                raise ValueError('This is not an original Viz annotation row.')
            table = line[10:line.index('","values":')]
            if table not in layout:
                raise ValueError('Unknown annotation row.')
            counts[table] += 1
            digests[table].update((line + '\n').encode())
            if table in TRACKED_TABLES:
                columns = layout[table]['columns']
                row = dict(zip(columns, decode_row(parse(line)['values']), strict=True))
                add_markings(markings, subjects, table, row)
                if index_previews:
                    subject = row.get('recording_id') or 'patient:' + (row.get('patient_key') or row['patient'])
                    if 'source_files' in row:
                        sources[subject] = json.loads(row['source_files'])
                    if table in PREVIEW_TABLES:
                        offsets.setdefault(subject, []).append((table, offset))
            elif index_previews and table == 'channel_label_migrations':
                offsets.setdefault('', []).append((table, offset))
        checksums = read_field(file, 'review_checksums')
        records = read_field(file, 'recordings', comma=False)
        if (read_line(file) != '}' or file.read(1)
                or counts != {table: spec['count'] for table, spec in layout.items()}
                or checksums['manifest'] != hashlib.sha256(packed(manifest).encode()).hexdigest()
                or checksums['recordings'] != hashlib.sha256(packed(records).encode()).hexdigest()
                or checksums['tables'] != {table: digest.hexdigest() for table, digest in digests.items()}):
            raise ValueError('The version is incomplete or its checksums do not match.')
        for entry in records:
            if entry.get('recording_relative_path'):
                subjects.setdefault(entry['recording_id'], entry['recording_relative_path'])
                if index_previews:
                    sources.setdefault(entry['recording_id'], [entry['recording_relative_path']])
        if file_stamp(file) != stamp:
            raise ValueError('The version changed while it was being read.')
    for relative, identity in manifest['raw_files'].items():
        subjects[relative] = relative
        markings[relative, 'Source recording', ''] = Marking({'Bytes': identity['size'],
                                                               'SHA-256': identity['sha256']})
    preview = PreviewIndex(path, stamp, manifest['raw_files'], sources, layout, offsets) if index_previews else None
    return Snapshot(version, subjects, markings, preview)


def display_subject(subject, before, after):
    if subject.startswith('patient:'):
        return 'Patient ' + subject.removeprefix('patient:')
    return after.subjects.get(subject) or before.subjects.get(subject) or subject


def compare_versions(before, after):
    changes = []
    for key in before.markings.keys() | after.markings.keys():
        left, right = before.markings.get(key), after.markings.get(key)
        if left and right and left.value == right.value:
            if not left.events and not right.events:
                continue
            if left.events and right.events and left.events.digest == right.events.digest:
                continue
        subject, category, channel = key
        changes.append(Change(display_subject(subject, before, after), category, channel, left, right, subject))
    return sorted(changes, key=lambda change: (change.subject, change.category, change.channel))


def add_version(source, folder, *, progress, cancelled):
    """Keep an intact version for comparison without activating its workspace."""
    source, folder = Path(source), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with source.open(encoding='utf-8') as file:
        version, _ = read_header(file, source)
    for existing in list_versions(folder):
        if existing.id == version.id:
            return existing.path
    with tempfile.TemporaryDirectory(prefix='.viz-version-', dir=folder) as work:
        copy = Path(work) / 'incoming.json'
        progress('Copying version…')
        with source.open('rb') as incoming, copy.open('wb') as output:
            while chunk := incoming.read(4 * 1024 * 1024):
                check(cancelled)
                output.write(chunk)
        progress('Checking version and annotations…')
        actual = read_snapshot(copy, cancelled).version
        if actual.id != version.id:
            raise ValueError('The incoming version changed during the copy.')
        check(cancelled)
        # A stable filename lets multiple copies of the same version converge.
        safe_id = hashlib.sha256(version.id.encode()).hexdigest()[:16]
        name = f'good_channels-received-{safe_id}.json'
        target = folder / name
        try:
            link(copy, target)
        except FileExistsError:
            with target.open(encoding='utf-8') as file:
                existing, _ = read_header(file, target)
            if existing.id != version.id:
                raise ValueError('Another version already uses the destination filename.')
        return target
