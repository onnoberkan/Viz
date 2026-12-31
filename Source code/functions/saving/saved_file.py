import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import tempfile
import uuid


SCHEMA = {
    'channel_label_migrations': '''CREATE TABLE channel_label_migrations (
                name TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''',
    'crop_reviews': '''CREATE TABLE crop_reviews (
            recording_id TEXT PRIMARY KEY,
            source_files TEXT NOT NULL,
            patient TEXT NOT NULL,
            spike_channel TEXT,
            crop_start REAL,
            crop_end REAL,
            detected_spikes INTEGER NOT NULL DEFAULT 0,
            sort_updated_at TEXT,
            tremors TEXT NOT NULL DEFAULT '{}',
            good_ecog TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        , selected_cluster INTEGER, selected_cluster_spikes INTEGER, \
crop_basis TEXT NOT NULL DEFAULT 'all_detected', requested_spikes INTEGER)''',
    'neuron_notes': '''CREATE TABLE neuron_notes (
                recording_id TEXT PRIMARY KEY,
                source_files TEXT NOT NULL,
                note TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )''',
    'patient_channel_labels': '''CREATE TABLE patient_channel_labels (
            patient_key TEXT NOT NULL,
            channel_selector TEXT NOT NULL,
            label TEXT NOT NULL CHECK (label IN ('Spike','ECoG','EMG','Other')),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (patient_key,channel_selector)
        )''',
    'patient_channel_modes': '''CREATE TABLE patient_channel_modes (
                    patient_key TEXT PRIMARY KEY,
                    automatic INTEGER NOT NULL CHECK (automatic IN (0, 1))
                )''',
    'patient_channels': '''CREATE TABLE patient_channels (
                    patient_key TEXT PRIMARY KEY,
                    channel_selectors TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )''',
    'patient_good_ecog': '''CREATE TABLE patient_good_ecog (
            patient TEXT PRIMARY KEY,
            channel_selectors TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''',
    'recording_channel_labels': '''CREATE TABLE recording_channel_labels (
            recording_id TEXT NOT NULL,
            source_files TEXT NOT NULL,
            channel_key TEXT NOT NULL,
            label TEXT NOT NULL CHECK (label IN ('Spike','ECoG','EMG','Other')),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (recording_id,channel_key)
        )''',
    'recording_flag_history': '''CREATE TABLE recording_flag_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recording_id TEXT NOT NULL,
                    patient TEXT NOT NULL,
                    recording TEXT NOT NULL,
                    old_good INTEGER,
                    new_good INTEGER NOT NULL CHECK (new_good IN (0, 1)),
                    changed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
                    origin TEXT NOT NULL DEFAULT 'app'
                )''',
    'recording_flag_migrations': '''CREATE TABLE recording_flag_migrations (
            name TEXT PRIMARY KEY,applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''',
    'recording_flags': '''CREATE TABLE recording_flags (
                    recording_id TEXT PRIMARY KEY,
                    patient TEXT NOT NULL,
                    recording TEXT NOT NULL,
                    source_files TEXT NOT NULL,
                    good INTEGER NOT NULL CHECK (good IN (0, 1)),
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )''',
    'recording_spans': '''CREATE TABLE recording_spans (
                recording_id TEXT PRIMARY KEY,
                source_files TEXT NOT NULL,
                start_seconds REAL NOT NULL,
                end_seconds REAL NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK (start_seconds >= 0 AND end_seconds > start_seconds)
            )''',
    'spike_features': '''CREATE TABLE spike_features (
                recording_id TEXT NOT NULL, channel_key TEXT NOT NULL, sort_token TEXT NOT NULL,
                method TEXT NOT NULL, results TEXT NOT NULL,
                calculated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(recording_id,channel_key,sort_token,method))''',
    'spike_sort_history': '''CREATE TABLE spike_sort_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recording_id TEXT NOT NULL, channel_key TEXT NOT NULL, source_files TEXT NOT NULL,
                source_signature TEXT NOT NULL, span_start REAL NOT NULL, span_end REAL NOT NULL,
                sampling_rate REAL NOT NULL, selected_cluster INTEGER NOT NULL,
                parameters TEXT NOT NULL, events BLOB NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f','now')), \
action TEXT NOT NULL DEFAULT 'apply')''',
    'spike_sorts': '''CREATE TABLE spike_sorts (
                recording_id TEXT NOT NULL, channel_key TEXT NOT NULL, source_files TEXT NOT NULL,
                source_signature TEXT NOT NULL, span_start REAL NOT NULL, span_end REAL NOT NULL,
                sampling_rate REAL NOT NULL, selected_cluster INTEGER NOT NULL,
                parameters TEXT NOT NULL, events BLOB NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, selected_spike_count INTEGER,
                PRIMARY KEY (recording_id,channel_key))''',
    'unit_acceptance': '''CREATE TABLE unit_acceptance (
            recording_id TEXT NOT NULL, channel_key TEXT NOT NULL,
            sort_updated_at TEXT NOT NULL, selected_cluster INTEGER NOT NULL,
            decision TEXT NOT NULL, distinct_waveforms INTEGER NOT NULL,
            clear_refractory INTEGER NOT NULL, cardiac TEXT NOT NULL,
            cardiac_evidence TEXT NOT NULL, notes TEXT NOT NULL,
            reviewed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            PRIMARY KEY (recording_id, channel_key))''',
    'viz_test_migrations': '''CREATE TABLE viz_test_migrations (name TEXT PRIMARY KEY, \
applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''',
}


FORMAT = 'viz-intraop-v6'
READABLE = (FORMAT, 'viz-intraop-v5')
BACKUP_FORMAT = 'viz-test-review-rows-v1'
METADATA = ('library-files.json', 'patient-target-evidence.json')
MAX_LINE = 256 * 1024 * 1024
IMPORTED_LISTS = 'figure-lists.json'
TOKEN_COLUMNS = ('source_signature', 'span_start', 'span_end', 'sampling_rate', 'selected_cluster', 'parameters',
                 'events')
ABOUT = {
    'contents':
        'Markings, spike sorts, notes, clinical data and figure lists for the intraoperative recordings. The '
        'recordings themselves are not included. Times are in seconds from the start of the recording file. The '
        'dates of the recordings are left out. The dates in review_rows are the dates of the review.',
    'patients':
        'Clinical data by study ID. No names, birth dates or calendar dates.',
    'recordings':
        'One entry per recording file, in the folder layout of raw_UCSF. person_id is the first study ID of the '
        'same person, for people with two IDs. good_recording is the quality flag, neuron_notes the comment, '
        'single_unit_review the decision on the neuron. In that review, false for distinct_waveforms or '
        'clear_3_ms_refractory means not confirmed, which includes not assessed. repeat_of names the recording '
        'that holds the same neuron; the figures leave out the entry that has it. spike_times_seconds are the '
        'spikes of the selected cluster. firing_rate_hz is their number divided by the length of crop. '
        'good_ecog_channels are the usable ECoG channels.',
    'emg_spans':
        'The EMG spans marked in Viz, cut to the span used for sorting. review_rows has them uncut.',
    'emg_spans_in_figures':
        'How the figures use each span, after an automatic check: used_as is rest, tremor, movement or left out. '
        'Of a movement or tremor span with active_seconds, only those stretches count. quiet_until is the end of a '
        'quiet start of the span. doubtful means that the check disagreed with a rest or tremor label, which the '
        'figures keep. Movement: at least one channel has movement and none has tremor or a span left out because '
        'it looks like tremor. Tremor: at least one channel has tremor. Rest in the main analysis: more than 0.5 s '
        'from any movement, tremor or left-out span on any channel, not counting quiet starts. Recordings without '
        'EMG spans count as rest throughout.',
    'figure_lists':
        'The lists behind the figures, under their file names: the checked EMG spans, the neurons, the repeated '
        'recordings that are left out, the ECoG contacts, and an index of the recordings. person in units.json is '
        'the first study ID of the person.',
    'manifest':
        'For Viz: size and SHA-256 of every recording, original file names, how each target was found, '
        'and the layout of review_rows.',
    'review_rows':
        'For Viz: the rows of its database. Spike sorts hold the position and cluster of each detected spike. Viz '
        'cuts the waveforms from the recordings when it opens the file. Clusters count from 0 here and from 1 in '
        'recordings. Older versions of the sorts are not included.',
    'how_to_open':
        'In Viz 3.17.0 or later, put the file in the data folder of the project and open Viz. In Python, use json.load.'
}


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def stamp():
    return datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')


def check(cancelled):
    if cancelled():
        raise InterruptedError('Sharing cancelled. Existing markings have been kept.')


def checksum(value):
    return hashlib.sha256(packed(value).encode()).hexdigest()


def file_state(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def file_hash(path, cancelled=lambda: False):
    digest = hashlib.sha256()
    with Path(path).open('rb') as file:
        while block := file.read(4 * 1024 * 1024):
            check(cancelled)
            digest.update(block)
    return digest.hexdigest()


def readonly(path):
    connection = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    connection.execute('PRAGMA trusted_schema=OFF')
    return connection


def trusted_database(path):
    connection = sqlite3.connect(path)
    for sql in SCHEMA.values():
        connection.execute(sql)
    connection.commit()
    return connection


def table_columns(connection, table):
    return [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]


def database_layout(connection):
    with closing(trusted_database(':memory:')) as reference:
        allowed = {name: table_columns(reference, name) for name in (*SCHEMA, 'sqlite_sequence')}
    actual = list(connection.execute("SELECT name,type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
    for name, kind in actual:
        if kind == 'index' and name == 'spike_sorts_progress':
            continue
        if kind != 'table' or name not in SCHEMA:
            raise ValueError(f'Unrecognized saved data: {name}. Export stopped to avoid leaving anything out.')
    names = sorted(name for name, kind in actual if kind == 'table')
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        names.append('sqlite_sequence')
    layout = {}
    for name in names:
        columns = table_columns(connection, name)
        if set(columns) != set(allowed[name]):
            raise ValueError(f'The {name} schema needs an updated sharing format.')
        layout[name] = {'columns': columns,
                        'count': connection.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]}
    return layout


def relative_path(value):
    if not isinstance(value, str) or '\\' in value:
        raise ValueError('Invalid recording path in review file.')
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(p in ('.', '..') for p in path.parts) or str(path) != value:
        raise ValueError('Recording paths must stay inside the selected raw_UCSF folder.')
    if path.suffix.lower() not in ('.map', '.mpx', '.plx'):
        raise ValueError('Unsupported recording path in review file.')
    return path


def recording_file(root, value):
    path = (Path(root) / relative_path(value)).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('A recording path points outside the selected recordings folder.')
    return path


class SaveCache:
    def __init__(self, path):
        self.path = path
        self.hashes = {}
        self.sorts = {}
        if path is None or not path.is_file():
            return
        try:
            with closing(sqlite3.connect(path)) as connection:
                self.hashes = {name: (size, modified, sha) for name, size, modified, sha in
                               connection.execute('SELECT * FROM recordings')}
                self.sorts = {key: (events, json.loads(times)) for key, events, times in
                              connection.execute('SELECT * FROM sorts')}
        except (sqlite3.Error, ValueError):
            self.hashes, self.sorts = {}, {}

    def store(self, hashes, sorts):
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        waiting = self.path.with_name(f'.{self.path.name}-{uuid.uuid4().hex[:8]}')
        try:
            with closing(sqlite3.connect(waiting)) as connection:
                connection.execute('CREATE TABLE recordings (path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, '
                                   'sha TEXT)')
                connection.execute('CREATE TABLE sorts (key TEXT PRIMARY KEY, events BLOB, times TEXT)')
                connection.executemany('INSERT INTO recordings VALUES (?,?,?,?)',
                                       [(name, *values) for name, values in hashes.items()])
                connection.executemany('INSERT INTO sorts VALUES (?,?,?)',
                                       [(key, events, packed(times)) for key, (events, times) in sorts.items()])
                connection.commit()
            os.replace(waiting, self.path)
        finally:
            waiting.unlink(missing_ok=True)


def raw_manifest(root, catalog, connection, layout, cache, progress, cancelled):
    paths = {str(Path(p).resolve().relative_to(root)) for files in catalog.values() for p in files}
    for table, spec in layout.items():
        if 'source_files' in spec['columns']:
            for sources, in connection.execute(f'SELECT DISTINCT source_files FROM "{table}"'):
                paths.update(json.loads(sources))
    records = {}
    for i, relative in enumerate(sorted(paths), 1):
        check(cancelled)
        progress(f'Checking original recording {i} of {len(paths)}…')
        path = recording_file(root, relative)
        size, modified, changed = before = file_state(path)
        known = cache.hashes.get(relative)
        if known and known[:2] == (size, modified):
            sha = known[2]
        else:
            sha = file_hash(path, cancelled)
            if file_state(path) != before:
                raise ValueError(f'Recording changed while being checked: {relative}')
        records[relative] = {'size': size, 'mtime_ns': modified, 'ctime_ns': changed, 'sha256': sha}
    return records


def publish(finished, target):
    waiting = target.with_name(f'.{target.name}-{uuid.uuid4().hex[:8]}')
    try:
        shutil.copyfile(finished, waiting)
        os.replace(waiting, target)
    finally:
        waiting.unlink(missing_ok=True)


def encode_row(row):
    return [{'blob_base64': base64.b64encode(value).decode('ascii')} if isinstance(value, bytes) else value
            for value in row]


def decode_row(values):
    if not isinstance(values, list):
        raise ValueError('Invalid saved annotation row.')
    result = []
    for value in values:
        if isinstance(value, dict) and set(value) == {'blob_base64'}:
            result.append(base64.b64decode(value['blob_base64'], validate=True))
        elif value is None or type(value) in (str, int, float):
            if type(value) is float and not math.isfinite(value):
                raise ValueError('Invalid non-finite annotation value.')
            result.append(value)
        else:
            raise ValueError('Invalid annotation value type.')
    return result


def normalize_row_span_types(table, columns, values):
    if table != 'crop_reviews' or 'tremors' not in columns:
        return values
    from functions.emg.spans import normalize_span_types
    index = list(columns).index('tremors')
    try:
        saved = json.loads(values[index])
        current = {channel: normalize_span_types(intervals) for channel, intervals in saved.items()}
    except (ValueError, TypeError, AttributeError):
        return values
    if current == saved:
        return values
    values = list(values)
    values[index] = json.dumps(current, ensure_ascii=False)
    return values


def clinical_patients(path):
    if not path or not Path(path).is_file():
        return {}
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('version') != 1:
        raise ValueError('The clinical data file has an unknown version.')
    return {name: {key: value for key, value in record.items() if key != 'database_id'}
            for name, record in data['patients'].items()}


def figure_lists(data_dir):
    path = data_dir / IMPORTED_LISTS
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def repeats(lists):
    units, excluded = lists.get('units.json', ()), lists.get('exclude.json', {'exclude': (), 'groups': ()})
    place = {name: unit['files'][0] for unit in units for name in (unit['rid'], Path(unit['files'][0]).name)}

    def recording(text):
        found = re.search('[0-9a-f]{64}', text)
        return place[found.group() if found else text]

    kept = {recording(dropped): recording(group['keep']) for group in excluded['groups'] for dropped in group['drop']}
    if set(kept) != {place[rid] for rid, _ in excluded['exclude']}:
        raise ValueError('The groups in exclude.json do not match its list.')
    return kept


def without_dates(signature):
    return packed([[path, size, 0, 0] for path, size, *_ in json.loads(signature)])


def spans_in_figures(lists):
    result = {}
    for span in lists.get('pooled_spans.json', ()):
        marked, unsure = span['kind'], span['final'] == 'unsure'
        used = marked if marked in ('rest', 'tremor') else 'movement' if span['final'] == 'movement' else 'left out'
        entry = {'channel': span['channel'], 'start': span['start'], 'end': span['end'],
                 'marked': 'voluntary' if marked == 'sustained' else marked, 'used_as': used}
        if used == 'left out':
            entry['reason'] = span.get('why')
        elif used != 'rest' and span.get('active_runs') is not None:
            entry['active_seconds'] = span['active_runs']
            if span.get('quiet_lead') is not None:
                entry['quiet_until'] = span['quiet_lead']
        if used != 'left out' and unsure:
            entry['doubtful'] = True
        result.setdefault(span['recording_id'], []).append(entry)
    return result


def in_threads(function, items, cancelled, workers=4):
    with ThreadPoolExecutor(workers) as pool:
        waiting = deque()
        for item in items:
            check(cancelled)
            waiting.append(pool.submit(function, item))
            if len(waiting) > 2 * workers:
                yield waiting.popleft().result()
        while waiting:
            check(cancelled)
            yield waiting.popleft().result()


def known_sources(text, original_files):
    sources = json.loads(text)
    if not sources or any(path not in original_files for path in sources):
        raise ValueError('A saved sort references a recording absent from the manifest.')
    return sources


def is_current(signature, sources, original_files):
    from functions.spikes.sorting import same_source
    files = [[path, *(original_files[path][name] for name in ('size', 'mtime_ns', 'ctime_ns'))] for path in sources]
    return same_source(signature, packed(sorted(files)))


def feature_token(row):
    digest = hashlib.sha256(json.dumps(row[:-1], separators=(',', ':')).encode())
    digest.update(row[-1])
    return digest.hexdigest()


def compact_sort(columns, root, original_files, known, used):
    from functions.spikes import archive

    def compact(row):
        values = dict(zip(columns, row))
        sources = known_sources(values['source_files'], original_files)
        signature, events = values['source_signature'], values['events']
        token = feature_token([values[name] for name in TOKEN_COLUMNS])
        key = checksum([token, values['channel_key'], [original_files[path]['sha256'] for path in sources]])
        if key not in known:
            paths = [recording_file(root, path) for path in sources]
            known[key] = (archive.compact(events, paths, values['channel_key'], values['sampling_rate'],
                                               values['parameters']),
                          archive.selected_times(events, values['selected_cluster']))
        values['events'], times = used[key] = known[key]
        values['source_signature'] = without_dates(signature)
        about = {'token': token, 'current': is_current(signature, sources, original_files)}
        return list(values.values()), about, times

    return compact


def json_target(target):
    target = Path(target)
    if target.suffix.lower() == '.json':
        return target
    target = target.with_name(target.name + '.json')
    if target.exists():
        raise ValueError(f'{target.name} already exists. Choose it in the list to replace it, or use another name.')
    return target


def take_snapshot(database, snapshot, cancelled):
    with closing(readonly(database)) as original, closing(sqlite3.connect(snapshot)) as copy:
        original.backup(copy, pages=2048, progress=lambda *args: check(cancelled))


def export_manifest(layout, recordings, data_dir, version, build):
    return {'backup_format': BACKUP_FORMAT, 'created_at': datetime.now(timezone.utc).isoformat(),
            'app_version': version, 'app_build': str(build), 'tables': layout,
            'raw_files': {path: {'size': file['size'], 'sha256': file['sha256']} for path, file in recordings.items()},
            'metadata': {name: json.loads((data_dir / name).read_text()) for name in METADATA
                         if (data_dir / name).is_file()}}


def write_rows(output, connection, layout, root, recordings, cache, progress, cancelled):
    checksums, spikes, used = {}, {}, {}
    separator = ''
    for table, spec in layout.items():
        progress(f'Exporting {spec["count"]} saved rows: {table}…')
        digest = hashlib.sha256()
        columns = ','.join(f'"{name}"' for name in spec['columns'])
        rows = connection.execute(f'SELECT {columns} FROM "{table}" ORDER BY rowid') if spec['count'] else ()
        if table == 'spike_sorts':
            rows = in_threads(compact_sort(spec['columns'], root, recordings, cache.sorts, used), rows, cancelled)
        for row in rows:
            check(cancelled)
            extra = {}
            if table == 'spike_sorts':
                row, extra['sort'], times = row
                values = dict(zip(spec['columns'], row))
                spikes.setdefault(values['recording_id'], {})[values['channel_key']] = times
            row = normalize_row_span_types(table, spec['columns'], row)
            line = packed({'table': table, 'values': encode_row(row), **extra})
            if len(line) >= MAX_LINE:
                raise ValueError('A saved sort is too large to share.')
            digest.update((line + '\n').encode())
            output.write(separator + line)
            separator = '\n,'
        checksums[table] = digest.hexdigest()
    output.write(('\n' if separator else '') + '],\n')
    return checksums, spikes, used


def add_spike_times(entry, channels):
    channel = entry.get('spike_channel')
    others = dict(channels)
    times = others.pop(packed(channel), None) if channel else None
    if entry.get('detected_spikes') is None:
        times = None
    crop = (entry.get('crop') or {}).get('interval_seconds')
    entry['spike_times_seconds'] = times
    entry['firing_rate_hz'] = round(len(times) / (crop['end'] - crop['start']), 3) if times and crop else None
    if others:
        entry['other_sorted_channels'] = [{'channel_key': json.loads(key), 'spike_times_seconds': value}
                                          for key, value in others.items()]


def readable_recordings(snapshot, root, catalog, index):
    from functions.emg.spans import CropStore
    from functions.saving.ratings import RecordingFlags
    from functions.recordings import reader

    flags = RecordingFlags(root)
    flags.path = snapshot
    try:
        cache = reader.SourceCache(index or snapshot.with_name('reader.sqlite3'))
        return CropStore(flags).export_document(catalog, cache)['recordings']
    finally:
        flags.close()


def complete_entries(recordings, root, lists, spikes, notes, cancelled):
    used, kept = spans_in_figures(lists), repeats(lists)
    people = {unit['patient']: unit['canon'] for unit in lists.get('units.json', ())}
    for entry in recordings:
        check(cancelled)
        recording = entry['recording_id']
        add_spike_times(entry, spikes.get(recording, {}))
        entry.pop('emg_tremor_segments', None)
        entry['emg_spans_in_figures'] = used.get(recording, [])
        entry['neuron_notes'] = notes.get(recording, '')
        entry['recording_path'] = str(Path(entry['recording_path']).resolve().relative_to(root))
        entry['person_id'] = people.get(entry.get('patient'), entry.get('patient'))
        entry['repeat_of'] = kept.get(entry['recording_path'])


def export_review(target, database, root, catalog, *, version, build, data_dir, clinical=None, cache_dir=None,
                  progress=lambda message: None, cancelled=lambda: False):
    target, root, data_dir = json_target(target), Path(root).resolve(), Path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    cache = SaveCache(cache_dir / 'saved-sorts.sqlite3' if cache_dir else None)
    index = cache_dir / 'reader-cache.sqlite3' if cache_dir else None
    with tempfile.TemporaryDirectory(prefix='viz-export-') as scratch:
        snapshot, partial = Path(scratch) / 'snapshot.db', Path(scratch) / 'export.json'
        progress('Taking a copy of all saved markings and sorts…')
        take_snapshot(database, snapshot, cancelled)
        with closing(readonly(snapshot)) as connection:
            if connection.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('The saved annotation database did not pass its integrity check.')
            layout = database_layout(connection)
            raw_files = raw_manifest(root, catalog, connection, layout, cache, progress, cancelled)
            if 'spike_sort_history' in layout:
                layout['spike_sort_history']['count'] = 0
            lists = figure_lists(data_dir)
            sections = {'patients': clinical_patients(clinical), 'figure_lists': lists,
                        'manifest': export_manifest(layout, raw_files, data_dir, version, build)}
            checksums = {name: checksum(sections[name]) for name in ('manifest', 'patients', 'figure_lists')}
            with partial.open('w', encoding='utf-8', newline='\n') as output:
                output.write('{\n')
                for name, value in {'format': FORMAT, 'about': ABOUT, **sections}.items():
                    output.write(f'{packed(name)}:{packed(value)},\n')
                output.write('"review_rows":[\n')
                checksums['tables'], spikes, sorts = write_rows(output, connection, layout, root, raw_files, cache,
                                                                progress, cancelled)
                progress('Building the analysis summary and including neuron comments…')
                recordings = readable_recordings(snapshot, root, catalog, index)
                notes = {}
                if 'neuron_notes' in layout:
                    notes = dict(connection.execute('SELECT recording_id,note FROM neuron_notes'))
                complete_entries(recordings, root, lists, spikes, notes, cancelled)
                summary = packed(recordings)
                checksums['recordings'] = hashlib.sha256(summary.encode()).hexdigest()
                output.write(f'"review_checksums":{packed(checksums)},\n"recordings":{summary}\n}}\n')
                output.flush()
                os.fsync(output.fileno())
        check(cancelled)
        publish(partial, target)
    cache.store({name: (file['size'], file['mtime_ns'], file['sha256']) for name, file in raw_files.items()}, sorts)
    return {'path': str(target), 'clinical': bool(sections['patients']), 'recordings': len(recordings),
            'tables': {name: spec['count'] for name, spec in layout.items()}}


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON field: {key}')
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError('Invalid JSON number.')


def parse(text):
    return json.loads(text, object_pairs_hook=strict_object, parse_constant=reject_constant)


def read_line(file):
    line = file.readline(MAX_LINE + 1)
    if len(line) > MAX_LINE:
        raise ValueError('An export row exceeds the supported size.')
    if not line:
        raise ValueError('The review export is truncated.')
    return line.rstrip('\r\n')


def read_field(file, name, comma=True):
    line = read_line(file)
    prefix = packed(name) + ':'
    if not line.startswith(prefix) or (comma and not line.endswith(',')):
        raise ValueError(f'Expected {name}. Use the original complete export from Viz 3.6 or later.')
    return parse(line[len(prefix):-1] if comma else line[len(prefix):])


def verify_recordings(root, manifest, progress, cancelled):
    local = {}
    raw = manifest['raw_files']
    if not isinstance(raw, dict) or not raw:
        raise ValueError('The export has no recording manifest.')
    for i, (relative, expected) in enumerate(raw.items(), 1):
        check(cancelled)
        progress(f'Verifying collaborator recording {i} of {len(raw)}…')
        path = recording_file(root, relative)
        before = file_state(path)
        if before[0] != expected['size'] or file_hash(path, cancelled) != expected['sha256']:
            raise ValueError(f'Recording differs from the exported original: {relative}. No markings were activated.')
        if file_state(path) != before:
            raise ValueError(f'Recording changed during import: {relative}')
        local[relative] = [relative, *before]
    return local


def restore_sorts(connection, root, progress, cancelled):
    from functions.spikes import archive

    def restore(row):
        recording, channel, sources, sampling_rate, events = row
        paths = [recording_file(root, path) for path in json.loads(sources)]
        return archive.restore(events, paths, channel, sampling_rate), recording, channel

    saved = connection.execute('SELECT recording_id,channel_key,source_files,sampling_rate,events FROM spike_sorts')
    rows = [row for row in saved if archive.is_compact(row[-1])]
    for i, restored in enumerate(in_threads(restore, rows, cancelled), 1):
        progress(f'Cutting spike waveforms from the recordings: {i} of {len(rows)}…')
        connection.execute('UPDATE spike_sorts SET events=? WHERE recording_id=? AND channel_key=?', restored)


def move_features(connection, recording, channel, before, after):
    for method, results in connection.execute('''SELECT method,results FROM spike_features
            WHERE recording_id=? AND channel_key=? AND sort_token=?''', (recording, channel, before)).fetchall():
        decoded = json.loads(results)
        if decoded.get('sort_token') == before:
            decoded['sort_token'] = after
            results = json.dumps(decoded)
        connection.execute('''UPDATE spike_features SET sort_token=?,results=?
            WHERE recording_id=? AND channel_key=? AND sort_token=? AND method=?''',
                           (after, results, recording, channel, before, method))


def rebase_sorts(connection, original_files, local_files, sorts):
    for sort_key, exported in sorts.items():
        source_files, *signed = connection.execute(f'''SELECT source_files,{','.join(TOKEN_COLUMNS)} FROM spike_sorts
            WHERE recording_id=? AND channel_key=?''', sort_key).fetchone()
        signature = '[]'
        if exported['current']:
            signature = packed(sorted(local_files[path] for path in known_sources(source_files, original_files)))
            move_features(connection, *sort_key, exported['token'], feature_token([signature, *signed[1:]]))
        connection.execute('UPDATE spike_sorts SET source_signature=? WHERE recording_id=? AND channel_key=?',
                           (signature, *sort_key))


def validate_sources(connection, manifest):
    for table in SCHEMA:
        columns = table_columns(connection, table)
        if 'source_files' not in columns:
            continue
        for key, sources in connection.execute(f'SELECT recording_id,source_files FROM "{table}"'):
            paths = json.loads(sources)
            if not isinstance(paths, list) or not paths or any(p not in manifest['raw_files'] for p in paths):
                raise ValueError('An annotation references an unverified recording.')
            canonical = packed(sorted(set(paths)))
            if hashlib.sha256(canonical.encode()).hexdigest() != key:
                raise ValueError('A recording identity does not match its saved paths.')


def read_header(file):
    if read_line(file) != '{' or read_field(file, 'format') not in READABLE:
        raise ValueError('This file was not saved by Viz 3.14.0 or later.')
    read_field(file, 'about')
    sections = {name: read_field(file, name) for name in ('patients', 'figure_lists')}
    manifest = read_field(file, 'manifest')
    if manifest['backup_format'] != BACKUP_FORMAT:
        raise ValueError('Unsupported review backup version.')
    return sections, manifest


def check_layout(connection, layout):
    if not isinstance(layout, dict) or not layout:
        raise ValueError('The review contains no annotation tables.')
    allowed = {name: table_columns(connection, name) for name in (*SCHEMA, 'sqlite_sequence')}
    for name, spec in layout.items():
        if name not in allowed or sorted(spec['columns']) != sorted(allowed[name]):
            raise ValueError('Unsupported annotation table or columns.')
        if type(spec['count']) is not int or spec['count'] < 0:
            raise ValueError('Invalid annotation count.')


def read_rows(file, connection, layout, progress, cancelled):
    if read_line(file) != '"review_rows":[':
        raise ValueError('The full saved annotations are missing.')
    counts, sorts = dict.fromkeys(layout, 0), {}
    digests = {name: hashlib.sha256() for name in layout}
    first = True
    while (line := read_line(file)) != '],':
        check(cancelled)
        if not first:
            if not line.startswith(','):
                raise ValueError('Invalid review row separator.')
            line = line[1:]
        first = False
        item = parse(line)
        name, values = item['table'], item['values']
        if set(item) - {'sort'} != {'table', 'values'} or name not in layout:
            raise ValueError('Unknown annotation row.')
        spec = layout[name]
        if len(values) != len(spec['columns']):
            raise ValueError('Wrong number of annotation fields.')
        if name == 'sqlite_sequence' and counts[name] == 0:
            connection.execute('DELETE FROM sqlite_sequence')
        columns = ','.join(f'"{column}"' for column in spec['columns'])
        connection.execute(f'INSERT INTO "{name}" ({columns}) VALUES ({",".join("?" for _ in values)})',
                           normalize_row_span_types(name, spec['columns'], decode_row(values)))
        if 'sort' in item:
            named = dict(zip(spec['columns'], values))
            sorts[named['recording_id'], named['channel_key']] = item['sort']
        counts[name] += 1
        if counts[name] > spec['count']:
            raise ValueError('Too many saved annotation rows.')
        digests[name].update((packed(item) + '\n').encode())
        progress(f'Restoring {name}: {counts[name]} of {spec["count"]}…')
    return counts, {name: digest.hexdigest() for name, digest in digests.items()}, sorts


def read_export(file, connection, progress, cancelled):
    sections, manifest = read_header(file)
    layout = manifest['tables']
    check_layout(connection, layout)
    connection.execute('BEGIN')
    counts, digests, sorts = read_rows(file, connection, layout, progress, cancelled)
    checksums = read_field(file, 'review_checksums')
    summary = read_field(file, 'recordings', comma=False)
    if read_line(file) != '}' or file.read(1):
        raise ValueError('Unexpected data after the review export.')
    present = {**sections, 'manifest': manifest, 'recordings': summary}
    if (any(checksums[name] != checksum(value) for name, value in present.items())
            or checksums['tables'] != digests
            or counts != {name: spec['count'] for name, spec in layout.items()}):
        raise ValueError('The review file is incomplete or its checksums do not match.')
    return sections, manifest, counts, sorts, len(summary)


def save_side_files(folder, sections, manifest):
    metadata = manifest['metadata']
    if not set(metadata) <= set(METADATA):
        raise ValueError('Unsupported auxiliary metadata in the export.')
    for name, value in metadata.items():
        (folder / name).write_text(packed(value), encoding='utf-8')
    if sections.get('figure_lists'):
        (folder / IMPORTED_LISTS).write_text(packed(sections['figure_lists']), encoding='utf-8')


def import_review(source, root, folder, *, clinical=None, progress=lambda message: None, cancelled=lambda: False):
    source, root, folder = Path(source), Path(root).resolve(), Path(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.import-', dir=folder.parent) as scratch:
        scratch = Path(scratch) / 'Data'
        scratch.mkdir()
        with closing(trusted_database(scratch / 'recording_flags.db')) as connection:
            with source.open('r', encoding='utf-8') as file:
                sections, manifest, counts, sorts, recordings = read_export(file, connection, progress, cancelled)
            validate_sources(connection, manifest)
            local_files = verify_recordings(root, manifest, progress, cancelled)
            progress('Verifying saved sorts and reviews…')
            restore_sorts(connection, root, progress, cancelled)
            rebase_sorts(connection, manifest['raw_files'], local_files, sorts)
            connection.commit()
            if connection.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('The restored annotations did not pass their integrity check.')
        save_side_files(scratch, sections, manifest)
        check(cancelled)
        scratch.rename(folder)
    if clinical and sections.get('patients') and not Path(clinical).exists():
        patients = {name: {**record, 'database_id': name} for name, record in sections['patients'].items()}
        Path(clinical).write_text(packed({'version': 1, 'source': 'Imported with the markings', 'patients': patients}),
                                  encoding='utf-8')
    return {'folder': str(folder), 'recordings': recordings, 'tables': counts}
