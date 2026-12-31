from collections import namedtuple
from dataclasses import dataclass, field
import json
import math
import re
import struct

from functions.recordings import reader
from functions.recordings.channels import ChannelRoleStore, is_plx, role_for_key
from functions.recordings.spans import RecordingSpan, SpanStore
from functions.spikes.sorting import channel_identity, SpikeSortStore


SPAN_TYPES = {'rest': 'Rest', 'tremor': 'Involuntary movement (tremor)', 'voluntary': 'Voluntary movement'}
RETIRED_SPAN_TYPES = {'sustained': 'voluntary'}
WHOLE_RANGES = ('whole_recording', 'span')
SPK_NAME = re.compile(r'^c?spk(?:[_ /-]*\d|[_ /-]|$)', re.I)
ECOG_NAME = re.compile('ecog', re.I)
READ_ERRORS = (OSError, ValueError, KeyError, TypeError, struct.error)

ReviewRow = namedtuple('ReviewRow', '''spike_channel crop_start crop_end detected_spikes selected_cluster
    selected_cluster_spikes crop_basis sort_updated_at tremors good_ecog requested_spikes''')
REVIEW_COLUMNS = ','.join(ReviewRow._fields)
UnitRow = namedtuple('UnitRow', '''sort_updated_at selected_cluster decision distinct_waveforms clear_refractory
    cardiac cardiac_evidence notes reviewed_at''')
SavedTables = namedtuple('SavedTables', 'good labels reviews sorts units')


def first_spikes(times, count):
    if not isinstance(count, int) or count < 2:
        raise ValueError('Choose at least 2 spikes for a time interval.')
    if len(times) < count:
        return None
    start, end = float(times[0]), float(times[count-1])
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        raise ValueError('Saved selected-cluster spike times are invalid')
    return RecordingSpan(start, end)


def clear_crop(review, basis='span'):
    review.crop = None
    review.crop_basis = basis
    review.requested_spikes = None
    review.detected_spikes = 0
    review.selected_cluster = None
    review.selected_cluster_spikes = None
    review.sort_updated_at = None


def copy_sort_counts(review, saved):
    review.detected_spikes = len(saved.times)
    review.selected_cluster = int(saved.selected)
    review.selected_cluster_spikes = len(saved.spike_times)


def use_selected_cluster(review, saved, revision, count=1000):
    copy_sort_counts(review, saved)
    review.crop = first_spikes(saved.spike_times, count)
    review.requested_spikes = count
    review.sort_updated_at = revision
    review.crop_basis = 'selected_cluster'


def spikes_requested(basis, requested):
    return 1000 if requested is None and basis not in WHOLE_RANGES else requested


def normalize_span_types(intervals):
    spans = []
    for start, end, *kind in intervals:
        kind = [RETIRED_SPAN_TYPES.get(name, name) for name in kind]
        if kind and spans and spans[-1][2:] == kind and abs(start - spans[-1][1]) <= 1e-3:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end, *kind])
    return spans


def clipped_intervals(intervals, span):
    if span is None:
        return [list(pair) for pair in intervals]
    return [[max(float(a), span.start), min(float(b), span.end), *kind] for a, b, *kind in intervals
            if max(float(a), span.start) < min(float(b), span.end)]


@dataclass
class CropReview:
    spike_channel: str | None = None
    crop: RecordingSpan | None = None
    detected_spikes: int = 0
    selected_cluster: int | None = None
    selected_cluster_spikes: int | None = None
    crop_basis: str = 'span'
    sort_updated_at: str | None = None
    tremors: dict = field(default_factory=dict)
    good_ecog: list = field(default_factory=list)
    requested_spikes: int | None = None


class CropStore:
    def __init__(self, flags):
        self.flags = flags

    @staticmethod
    def ensure(connection):
        connection.execute('''CREATE TABLE IF NOT EXISTS crop_reviews (
            recording_id TEXT PRIMARY KEY,
            source_files TEXT NOT NULL,
            patient TEXT NOT NULL,
            spike_channel TEXT,
            crop_start REAL,
            crop_end REAL,
            detected_spikes INTEGER NOT NULL DEFAULT 0,
            selected_cluster INTEGER,
            selected_cluster_spikes INTEGER,
            crop_basis TEXT NOT NULL DEFAULT 'all_detected',
            sort_updated_at TEXT,
            tremors TEXT NOT NULL DEFAULT '{}',
            good_ecog TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')
        columns = {row[1] for row in connection.execute('PRAGMA table_info(crop_reviews)')}
        for name, definition in (
            ('selected_cluster', 'INTEGER'), ('selected_cluster_spikes', 'INTEGER'),
            ('crop_basis', "TEXT NOT NULL DEFAULT 'all_detected'"),
            ('requested_spikes', 'INTEGER')):
            if name not in columns:
                connection.execute(f'ALTER TABLE crop_reviews ADD COLUMN {name} {definition}')
        connection.execute('''CREATE TABLE IF NOT EXISTS patient_good_ecog (
            patient TEXT PRIMARY KEY,
            channel_selectors TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')

    def load_good_ecog(self, patient):
        connection = self.flags.connect()
        self.ensure(connection)
        row = connection.execute('SELECT channel_selectors FROM patient_good_ecog WHERE patient=?',
                                 (patient,)).fetchone()
        if row is not None:
            return {tuple(selector) for selector in json.loads(row[0])}
        selectors = set()
        for (value,) in connection.execute('SELECT good_ecog FROM crop_reviews WHERE patient=?', (patient,)):
            for encoded in json.loads(value):
                selectors.add(self.flags.channel_selector(tuple(json.loads(encoded))))
        if selectors:
            self.save_good_ecog(patient, selectors)
        return selectors

    def save_good_ecog(self, patient, selectors):
        value = json.dumps(sorted(set(map(tuple, selectors))), ensure_ascii=False)
        with self.flags.connect() as connection:
            self.ensure(connection)
            connection.execute('''INSERT INTO patient_good_ecog (patient,channel_selectors)
                VALUES (?,?) ON CONFLICT(patient) DO UPDATE SET
                channel_selectors=excluded.channel_selectors,updated_at=CURRENT_TIMESTAMP''',
                (patient, value))

    def load(self, view):
        if self.flags.connection is None and not self.flags.path.exists():
            return CropReview()
        connection = self.flags.connect()
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='crop_reviews'").fetchone():
            return CropReview()
        self.ensure(connection)
        saved = connection.execute(f'SELECT patient,{REVIEW_COLUMNS} FROM crop_reviews WHERE recording_id=?',
                                   (self.flags.identity(view)[0],)).fetchone()
        if saved is None:
            return CropReview()
        patient, row = saved[0], ReviewRow(*saved[1:])
        crop = None
        if row.crop_start is not None and row.crop_end is not None:
            crop = RecordingSpan(row.crop_start, row.crop_end)
            crop.validate(view.duration)
        tremors = {channel: normalize_span_types(intervals) for channel, intervals in json.loads(row.tremors).items()}
        review = CropReview(row.spike_channel, crop, int(row.detected_spikes), row.selected_cluster,
                            row.selected_cluster_spikes, row.crop_basis, row.sort_updated_at, tremors,
                            json.loads(row.good_ecog), spikes_requested(row.crop_basis, row.requested_spikes))
        if row.crop_basis == 'all_detected' and row.spike_channel:
            self.replace_oldest_crop(view, patient, review)
        return review

    def replace_oldest_crop(self, view, patient, review):
        try:
            channel = next((candidate for candidate in reader.channel_options(view)
                            if channel_identity(candidate) == review.spike_channel), None)
            span = SpanStore(self.flags).load(view)
            if channel is None or span is None:
                return
            saved = SpikeSortStore(self.flags).load(view, channel, span)
            if saved is not None:
                use_selected_cluster(review, saved, self.sort_revision(view, channel))
                self.save(view, patient, review)
        except READ_ERRORS:
            pass

    def save(self, view, patient, review):
        if review.crop_basis in WHOLE_RANGES:
            if review.crop is not None or review.requested_spikes is not None:
                raise ValueError('Whole recording and Span must not specify a spike crop.')
        elif review.crop_basis == 'selected_cluster':
            if not isinstance(review.requested_spikes, int) or review.requested_spikes < 2:
                raise ValueError('Choose at least 2 spikes for a crop.')
        if review.crop is not None:
            review.crop.validate(view.duration)
        for intervals in review.tremors.values():
            for start, end, *kind in intervals:
                if kind and (len(kind) > 1 or kind[0] not in SPAN_TYPES):
                    raise ValueError('Unknown EMG span type.')
                RecordingSpan(float(start), float(end)).validate(view.duration)
        key, sources = self.flags.identity(view)
        values = (key, sources, patient, review.spike_channel,
                  review.crop.start if review.crop else None, review.crop.end if review.crop else None,
                  review.detected_spikes, review.selected_cluster, review.selected_cluster_spikes,
                  review.crop_basis, review.sort_updated_at,
                  json.dumps(review.tremors, ensure_ascii=False), json.dumps(review.good_ecog, ensure_ascii=False),
                  review.requested_spikes)
        with self.flags.connect() as connection:
            self.ensure(connection)
            connection.execute('''INSERT INTO crop_reviews
                (recording_id,source_files,patient,spike_channel,crop_start,crop_end,
                 detected_spikes,selected_cluster,selected_cluster_spikes,crop_basis,
                 sort_updated_at,tremors,good_ecog,requested_spikes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(recording_id) DO UPDATE SET
                source_files=excluded.source_files,patient=excluded.patient,
                spike_channel=excluded.spike_channel,crop_start=excluded.crop_start,
                crop_end=excluded.crop_end,detected_spikes=excluded.detected_spikes,
                selected_cluster=excluded.selected_cluster,
                selected_cluster_spikes=excluded.selected_cluster_spikes,
                crop_basis=excluded.crop_basis,
                sort_updated_at=excluded.sort_updated_at,tremors=excluded.tremors,
                good_ecog=excluded.good_ecog,requested_spikes=excluded.requested_spikes,
                updated_at=CURRENT_TIMESTAMP''', values)

    def sort_revision(self, view, channel):
        if self.flags.connection is None and not self.flags.path.exists():
            return None
        row = self.flags.connect().execute('''SELECT updated_at FROM spike_sorts
            WHERE recording_id=? AND channel_key=?''',
            (self.flags.identity(view)[0], channel_identity(channel))).fetchone()
        return row[0] if row else None

    def effective_crop(self, view, review=None):
        review = review or self.load(view)
        if review.crop_basis == 'span':
            return SpanStore(self.flags).load(view)
        if (review.crop is None or review.spike_channel is None or
                review.crop_basis != 'selected_cluster' or review.selected_cluster is None):
            return None
        if is_plx(view) and role_for_key(json.loads(review.spike_channel),
                ChannelRoleStore(self.flags).load(view)) != 'Spike':
            return None
        connection = self.flags.connect()
        row = connection.execute('''SELECT updated_at,selected_cluster FROM spike_sorts
            WHERE recording_id=? AND channel_key=?''',
            (self.flags.identity(view)[0], review.spike_channel)).fetchone()
        return review.crop if row and row == (review.sort_updated_at, review.selected_cluster) else None

    def export_document(self, catalog, source_cache=None):
        saved = self.read_tables()
        recordings = []
        for patient, paths in sorted(catalog.items()):
            good_selectors = self.load_good_ecog(patient)
            for path in sorted(paths, key=str):
                recordings.append(self.export_recording(patient, path, saved, good_selectors, source_cache))
        return {'format': 'viz-test-good-channels-v3', 'recordings': recordings}

    def read_tables(self):
        connection = self.flags.connect()
        self.ensure(connection)
        good = {key: bool(value) for key, value in connection.execute('SELECT recording_id,good FROM recording_flags')}
        labels = ChannelRoleStore(self.flags).all_labels()
        reviews = {key: ReviewRow(*row) for key, *row in connection.execute(
            f'SELECT recording_id,{REVIEW_COLUMNS} FROM crop_reviews')}
        tables = {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        sorts = {}
        if 'spike_sorts' in tables:
            sorts = {(key, channel): (updated, selected) for key, channel, updated, selected in connection.execute(
                'SELECT recording_id,channel_key,updated_at,selected_cluster FROM spike_sorts')}
        units = {}
        if 'unit_acceptance' in tables:
            units = {(key, channel): UnitRow(*row) for key, channel, *row in connection.execute(
                f'SELECT recording_id,channel_key,{",".join(UnitRow._fields)} FROM unit_acceptance')}
        return SavedTables(good, labels, reviews, sorts, units)

    def export_recording(self, patient, path, saved, good_selectors, source_cache):
        key, sources = self.flags.paths_identity([path])
        kind = path.suffix.lower()
        patient_key = self.flags.patient_scope(json.loads(sources))
        labels = saved.labels.get(patient_key, {}) if kind == '.plx' else {}
        entry = {'patient': patient, 'recording_path': str(path.resolve()),
                 'good_recording': saved.good.get(key, False),
                 'recording_id': key, 'status': 'span_ready', 'spike_channel': None,
                 'spike_channels': [],
                 'channel_labels': [],
                 'detected_spikes': None, 'selected_cluster': None,
                 'selected_cluster_spikes': None, 'crop_basis': 'span',
                 'first_1000_spikes_seconds': None,
                 'crop': {'mode': 'span', 'requested_spikes': None, 'interval_seconds': None},
                 'single_unit_review': None, 'single_unit_analysis_ready': False,
                 'emg_tremor_segments': [], 'emg_spans': [], 'good_ecog_channels': []}
        if kind == '.plx':
            self.add_sorted_channels(entry, saved, labels)
        row = saved.reviews.get(key)
        if row:
            row = row._replace(crop_start=None, crop_end=None, crop_basis='span', requested_spikes=None)
            relabeled = (kind == '.plx' and row.spike_channel is not None
                         and role_for_key(json.loads(row.spike_channel), labels) != 'Spike')
            add_review(entry, row, saved.sorts.get((key, row.spike_channel)), relabeled)
        view = None
        try:
            views, _ = reader.recordings([path], source_cache)
            if views:
                view = views[0]
                self.add_range_and_unit(entry, view, saved, labels, source_cache)
        except READ_ERRORS as error:
            entry['recording_range_error'] = str(error)
            if entry['crop']['mode'] == 'span':
                entry['status'] = 'span_unavailable'
            entry['single_unit_analysis_ready'] = False
        if kind in ('.mpx', '.plx') or good_selectors:
            try:
                if view is not None:
                    source = view.sources[0]
                else:
                    source = source_cache.source(path) if source_cache else reader.index_file(path)
                self.add_channels(entry, source, kind, labels, good_selectors)
            except READ_ERRORS as error:
                entry['channel_index_error'] = str(error)
        if entry['crop']['mode'] == 'span' and entry['crop']['interval_seconds'] is None:
            entry['status'] = 'span_unavailable'
            entry['single_unit_analysis_ready'] = False
        add_emg_spans(entry)
        return entry

    def add_sorted_channels(self, entry, saved, labels):
        for recording, encoded in saved.sorts:
            if recording != entry['recording_id']:
                continue
            channel = json.loads(encoded)
            selector = self.flags.channel_selector(tuple(channel))
            if selector in labels:
                entry['channel_labels'].append({'channel': channel[0], 'channel_key': channel,
                                                'label': labels[selector]})
            if role_for_key(channel, labels) == 'Spike':
                entry['spike_channels'].append({'channel': channel[0], 'channel_key': channel})
        if entry['spike_channels']:
            entry['spike_channel'] = entry['spike_channels'][0]['channel_key']

    def add_range_and_unit(self, entry, view, saved, labels, source_cache):
        key = entry['recording_id']
        crop = entry['crop']
        if crop['mode'] == 'span':
            span = SpanStore(self.flags).load(view)
            if span is not None:
                crop['interval_seconds'] = {'start': span.start, 'end': span.end}
            else:
                entry['status'] = 'span_unavailable'
        elif crop['mode'] == 'whole_recording':
            crop['interval_seconds'] = {'start': 0., 'end': view.duration}
        channels = reader.channel_options(view, source_cache)
        if entry['spike_channel'] is None:
            candidates = [c for c in channels if (key, channel_identity(c)) in saved.sorts
                          and role_for_key(c.key, labels) == 'Spike']
            accepted = [c for c in candidates if (unit := saved.units.get((key, channel_identity(c))))
                        and unit.decision == 'accepted']
            if candidates:
                entry['spike_channel'] = list((accepted or candidates)[0].key)
        channel = next((c for c in channels if list(c.key) == entry['spike_channel']), None)
        if channel is None:
            return
        sort = SpikeSortStore(self.flags).load(view, channel, SpanStore(self.flags).load(view))
        if sort is None:
            return
        if crop['mode'] in WHOLE_RANGES:
            entry['detected_spikes'] = len(sort.times)
            entry['selected_cluster'] = sort.selected+1
            entry['selected_cluster_spikes'] = len(sort.spike_times)
            entry['crop_basis'] = crop['mode']
        unit = saved.units.get((key, channel_identity(channel)))
        if unit is None or saved.sorts.get((key, channel_identity(channel))) != unit[:2]:
            return
        entry['single_unit_review'] = {
            'decision': unit.decision, 'distinct_waveforms': bool(unit.distinct_waveforms),
            'clear_3_ms_refractory': bool(unit.clear_refractory), 'cardiac_assessment': unit.cardiac,
            'cardiac_evidence': unit.cardiac_evidence, 'notes': unit.notes, 'reviewed_at': unit.reviewed_at}
        entry['single_unit_analysis_ready'] = (unit.decision == 'accepted' and
                                               entry['status'] in ('whole_recording', 'span_ready', 'crop_ready'))

    def add_channels(self, entry, source, kind, labels, good_selectors):
        channels = [((definition['name'], number, definition['fs'], definition['amp'], definition['gain']), definition)
                    for number, definition in source.definitions.items() if definition.get('sample_count', 0) > 0]

        def described(key):
            return {'channel': key[0], 'channel_key': list(key)}

        def has_role(key, role, name_pattern):
            return role_for_key(key, labels) == role if kind == '.plx' else bool(name_pattern.search(key[0]))

        if kind == '.plx':
            entry['channel_labels'] = [{**described(key), 'label': labels[selector]} for key, _ in channels
                                       if (selector := self.flags.channel_selector(key)) in labels]
        if kind in ('.mpx', '.plx'):
            entry['spike_channels'] = [described(key) for key, definition in channels
                                       if has_role(key, 'Spike', SPK_NAME) and definition['fs'] >= reader.MIN_FS]
            if entry['spike_channel'] is None and entry['spike_channels']:
                entry['spike_channel'] = entry['spike_channels'][0]['channel_key']
        if good_selectors:
            entry['good_ecog_channels'] = [described(key) for key, _ in channels if has_role(key, 'ECoG', ECOG_NAME)
                                           and self.flags.channel_selector(key) in good_selectors]


def crop_status(row, valid, relabeled):
    if row.crop_basis == 'span':
        return 'span_ready'
    if row.crop_basis == 'whole_recording':
        return 'whole_recording'
    if valid:
        return 'crop_ready'
    if row.crop_start is not None:
        if row.crop_basis != 'selected_cluster':
            return 'legacy_crop'
        return 'stale_channel_label' if relabeled else 'stale_sort'
    if (row.selected_cluster_spikes is not None
            and row.selected_cluster_spikes < spikes_requested(row.crop_basis, row.requested_spikes)):
        return 'insufficient_spikes'
    return 'needs_spike_sort'


def add_review(entry, row, sort, relabeled):
    requested = spikes_requested(row.crop_basis, row.requested_spikes)
    valid = (row.crop_basis == 'selected_cluster' and row.selected_cluster_spikes is not None
             and row.selected_cluster_spikes >= requested
             and row.crop_start is not None and row.crop_end is not None
             and sort == (row.sort_updated_at, row.selected_cluster) and not relabeled)
    entry['spike_channel'] = json.loads(row.spike_channel) if row.spike_channel else None
    entry['detected_spikes'] = int(row.detected_spikes)
    entry['selected_cluster'] = row.selected_cluster+1 if row.selected_cluster is not None else None
    entry['selected_cluster_spikes'] = row.selected_cluster_spikes
    entry['crop_basis'] = row.crop_basis
    entry['crop'] = {'mode': row.crop_basis if row.crop_basis in WHOLE_RANGES else 'first_n_spikes',
                     'requested_spikes': requested, 'interval_seconds': None}
    entry['status'] = crop_status(row, valid, relabeled)
    crop = RecordingSpan(float(row.crop_start), float(row.crop_end)) if valid else None
    if crop:
        entry['crop']['interval_seconds'] = {'start': crop.start, 'end': crop.end}
        if requested == 1000:
            entry['first_1000_spikes_seconds'] = entry['crop']['interval_seconds']
    for encoded, intervals in json.loads(row.tremors).items():
        channel = json.loads(encoded)
        entry['emg_tremor_segments'].append({
            'channel': channel[0], 'channel_key': channel,
            'intervals_seconds': clipped_intervals(normalize_span_types(intervals), crop)})


def add_emg_spans(entry):
    interval = entry['crop']['interval_seconds']
    for segment in entry['emg_tremor_segments']:
        intervals = segment['intervals_seconds']
        if entry['crop']['mode'] == 'span':
            intervals = clipped_intervals(intervals, RecordingSpan(**interval)) if interval else []
        entry['emg_spans'].append({
            'channel': segment['channel'], 'channel_key': segment['channel_key'],
            'spans': [{'start': a, 'end': b, 'type': kind[0] if kind else None} for a, b, *kind in intervals]})
        segment['intervals_seconds'] = [[a, b] for a, b, *kind in intervals if kind != ['rest']]
