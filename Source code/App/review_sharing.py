"""Stream complete review exports without loading spike-sort archives into memory.

One JSON holds the clinical data, a readable record of every recording, the lists behind the figures, and the rows
that Viz needs to reopen the markings. Waveforms are left out and cut from the recordings again on import.
Only application-owned schema is used on import; supplied SQL is never executed.
"""

import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import sys
import tempfile
import uuid
import zipfile

from review_schema import SCHEMA

FORMAT = 'viz-intraop-v5'
OLD_FORMAT = 'viz-test-good-channels-v4'   # Viz 3.6.0 to 3.13.3: every waveform and older sort
BACKUP_FORMAT = 'viz-test-review-rows-v1'
METADATA = ('library-files.json', 'patient-target-evidence.json')
MAX_LINE = 256 * 1024 * 1024


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def stamp():
    return datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')


def check(cancelled):
    if cancelled():
        raise InterruptedError('Sharing cancelled. Existing markings have been kept.')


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
    with sqlite3.connect(':memory:') as reference:
        for sql in SCHEMA.values():
            reference.execute(sql)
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


def raw_manifest(root, catalog, connection, layout, progress, cancelled):
    paths = {str(Path(p).resolve().relative_to(root)) for files in catalog.values() for p in files}
    for table, spec in layout.items():
        if 'source_files' in spec['columns']:
            for sources, in connection.execute(f'SELECT DISTINCT source_files FROM "{table}"'):
                paths.update(json.loads(sources))
    records = {}
    for i, relative in enumerate(sorted(paths)):
        check(cancelled)
        progress(f'Checking original recording {i + 1} of {len(paths)}…')
        path = recording_file(root, relative)
        before = path.stat()
        sha = file_hash(path, cancelled)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError(f'Recording changed while being checked: {relative}')
        records[relative] = {'size': after.st_size, 'mtime_ns': after.st_mtime_ns,
                             'ctime_ns': after.st_ctime_ns, 'sha256': sha}
    return records


def source_archive(project=None):
    """Return only the reproducible project source, never support data or recordings."""
    if project is None and getattr(sys, 'frozen', False):
        return (Path(sys._MEIPASS) / 'project_source/Viz-Source.zip').read_bytes()
    project = Path(project or Path(__file__).resolve().parent.parent)
    files = [*(project / 'App').glob('*.py'), *(project / 'App').glob('*.c')]
    files += [project / name for name in ('README.md', 'requirements.txt', 'build.sh')]
    tests = project / 'Tests'
    if tests.is_dir():
        files += list(tests.glob('test_*.py'))
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            relative = Path('Source code') / path.relative_to(project)
            info = zipfile.ZipInfo(relative.as_posix(), (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if path.suffix == '.sh' else 0o100644) << 16
            archive.writestr(info, path.read_bytes())
    return output.getvalue()


def publish(finished, target):
    """Put a finished export in place. An older file with this name is replaced only once the new one is complete."""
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
    """Give a crop_reviews row's EMG spans only current types. Other rows, and rows already current, are returned as they are."""
    if table != 'crop_reviews' or 'tremors' not in columns:
        return values
    from crop_data import normalize_span_types
    index = list(columns).index('tremors')
    try:
        saved = json.loads(values[index])
        current = {channel: normalize_span_types(intervals) for channel, intervals in saved.items()}
    except (ValueError, TypeError, AttributeError):
        # Malformed markings are kept unchanged; Crop Data reports them when the recording opens.
        return values
    if current == saved:
        return values
    values = list(values)
    values[index] = json.dumps(current, ensure_ascii=False)
    return values


ABOUT = {
    'contents': 'Markings, spike sorts, notes, clinical data and figure lists for the intraoperative recordings. The recordings '
                'themselves are not included. Times are in seconds from the start of the recording file. The dates of the '
                'recordings are left out. The dates in review_rows are the dates of the review.',
    'patients': 'Clinical data by study ID. No names, birth dates or calendar dates.',
    'recordings': 'One entry per recording file, in the folder layout of raw_UCSF. person_id is the first study ID of the same person, '
                  'for people with two IDs. good_recording is the quality flag, neuron_notes the comment, single_unit_review the '
                  'decision on the neuron. In that review, false for distinct_waveforms or clear_3_ms_refractory means not confirmed, which '
                  'includes not assessed. repeat_of names the recording that holds the same neuron; the figures leave out the entry '
                  'that has it. spike_times_seconds are the spikes of the selected cluster. firing_rate_hz is their number divided by '
                  'the length of crop. good_ecog_channels are the usable ECoG channels.',
    'emg_spans': 'The EMG spans marked in Viz, cut to the span used for sorting. review_rows has them uncut.',
    'emg_spans_in_figures': 'How the figures use each span, after an automatic check: used_as is rest, tremor, movement or left out. '
                            'Of a movement or tremor span with active_seconds, only those stretches count. quiet_until is the end of '
                            'a quiet start of the span. doubtful means that the check disagreed with a rest or tremor label, which '
                            'the figures keep. Movement: at least one channel has movement and none has tremor or a span left out '
                            'because it looks like tremor. Tremor: at least one channel has tremor. Rest in the main analysis: more than '
                            '0.5 s from any movement, tremor or left-out span on any channel, not counting quiet starts. Recordings '
                            'without EMG spans count as rest throughout.',
    'figure_lists': 'The files in 001_data/results that the figure scripts read, under their file names. person in units.json is the '
                    'first study ID of the person.',
    'manifest': 'For Viz: size and SHA-256 of every recording, original file names, how each target was found, the source code of '
                'Viz, and the layout of review_rows.',
    'review_rows': 'For Viz: the rows of its database. Spike sorts hold the position and cluster of each detected spike. Viz cuts '
                   'the waveforms from the recordings when it opens the file. Clusters count from 0 here and from 1 in recordings. '
                   'Older versions of the sorts are not included.',
    'how_to_open': 'In Viz 3.14.0 or later, choose File, then Import markings. In Python, use json.load.'}
IMPORTED_LISTS = 'figure-lists.json'
FIGURE_LISTS = ('pooled_spans.json', 'units.json', 'exclude.json', 'contacts.json', 'rec_index.json')


def finite(value):
    """JSON has no NaN."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [finite(item) for item in value]
    return value


def clinical_patients(path):
    """Clinical data without the patient number used in the hospital spreadsheets."""
    if not path or not Path(path).is_file():
        return {}
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('version') != 1:
        raise ValueError('The clinical data file has an unknown version.')
    return {name: {key: value for key, value in record.items() if key != 'database_id'}
            for name, record in data['patients'].items()}


def figure_lists(folder, data_dir):
    """The lists in the project, or else those that came with an imported copy."""
    lists = {name: finite(json.loads((Path(folder) / name).read_text(encoding='utf-8')))
             for name in FIGURE_LISTS if folder and (Path(folder) / name).is_file()}
    if not lists and (data_dir / IMPORTED_LISTS).is_file():
        return json.loads((data_dir / IMPORTED_LISTS).read_text(encoding='utf-8'))
    # person is the number in the hospital spreadsheets. canon names the same people by study ID.
    people = {(unit['person'], unit['canon']) for unit in lists.get('units.json', ())}
    if len({person for person, _ in people}) != len(people) or len({canon for _, canon in people}) != len(people):
        raise ValueError('units.json names a person in two ways.')
    for unit in lists.get('units.json', ()):
        unit['person'] = unit['canon']
    return lists


def repeats(lists):
    """The recording that is kept, for each recording that holds the same neuron again."""
    units, excluded = lists.get('units.json', ()), lists.get('exclude.json', {'exclude': (), 'groups': ()})
    place = {name: unit['files'][0] for unit in units for name in (unit['rid'], Path(unit['files'][0]).name)}

    def recording(text):   # two groups give recording IDs, the others file names
        found = re.search('[0-9a-f]{64}', text)
        return place[found.group() if found else text]
    kept = {recording(dropped): recording(group['keep']) for group in excluded['groups'] for dropped in group['drop']}
    if set(kept) != {place[rid] for rid, _ in excluded['exclude']}:
        raise ValueError('The groups in exclude.json do not match its list.')
    return kept


def without_dates(signature):
    """The files and sizes of a source signature. File times can be the date of the surgery."""
    return packed([[path, size, 0, 0] for path, size, *_ in json.loads(signature)])


def spans_in_figures(lists):
    """How the figures use each EMG span, by recording. The rules are those of labels_v2 in the figure scripts."""
    result = {}
    for span in lists.get('pooled_spans.json', ()):
        marked, unsure = span['kind'], span['final'] == 'unsure'
        used = marked if marked in ('rest', 'tremor') else 'movement' if span['final'] == 'movement' else 'left out'
        entry = {'channel': span['channel'], 'start': span['start'], 'end': span['end'],
                 'marked': 'voluntary' if marked == 'sustained' else marked, 'used_as': used}
        if used == 'left out':
            entry['reason'] = span.get('why')
        elif used != 'rest' and span.get('active_runs') is not None:
            entry['active_seconds'] = span['active_runs']   # only these stretches count as movement or tremor
            if span.get('quiet_lead') is not None:
                entry['quiet_until'] = span['quiet_lead']
        if used != 'left out' and unsure:
            entry['doubtful'] = True
        result.setdefault(span['recording_id'], []).append(entry)
    return result


def in_threads(function, items, cancelled, workers=4):
    """Results in order. Only a few items are in memory at a time."""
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


def is_current(signature, sources, original_files):
    """Whether a sort was made on the recordings as they are."""
    from spike_sorting import same_source
    if not sources or any(path not in original_files for path in sources):
        raise ValueError('A saved sort references a recording absent from the manifest.')
    return same_source(signature, packed(sorted([path, original_files[path]['size'], original_files[path]['mtime_ns'],
                                                 original_files[path]['ctime_ns']] for path in sources)))


def feature_token(row):
    """Matches FeatureStore.token exactly, including its ensure_ascii default."""
    digest = hashlib.sha256(json.dumps(row[:-1], separators=(',', ':')).encode())
    digest.update(row[-1])
    return digest.hexdigest()


def compact_sort(columns, root, original_files):
    """A function that gives a spike_sorts row without its waveforms and file times, what the import needs to know about
    them, and the selected spike times."""
    import sort_archive
    place = {name: i for i, name in enumerate(columns)}
    signed = [place[name] for name in ('source_signature', 'span_start', 'span_end', 'sampling_rate', 'selected_cluster',
                                       'parameters', 'events')]

    def work(row):
        row = list(row)
        sources, signature = json.loads(row[place['source_files']]), row[place['source_signature']]
        about = {'token': feature_token([row[i] for i in signed]), 'current': is_current(signature, sources, original_files)}
        row[place['source_signature']] = without_dates(signature)
        events = row[place['events']]
        paths = [recording_file(root, path) for path in sources]
        row[place['events']] = sort_archive.compact(events, paths, row[place['channel_key']], row[place['sampling_rate']],
                                                    row[place['parameters']])
        return row, about, sort_archive.selected_times(events, row[place['selected_cluster']])
    return work


def export_review(target, database, root, catalog, *, version, build, data_dir, clinical=None, results=None,
                  range_overrides=(), progress=lambda message: None, cancelled=lambda: False):
    """Take a consistent snapshot, then write everything into one JSON."""
    from crop_data import CropStore
    from recording_flags import RecordingFlags
    import alpha_reader as reader

    target, root, data_dir = Path(target), Path(root).resolve(), Path(data_dir)
    if target.suffix.lower() != '.json':
        target = target.with_name(target.name + '.json')
        if target.exists():   # the save dialog asked about the name without .json
            raise ValueError(f'{target.name} already exists. Choose it in the list to replace it, or use another name.')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='viz-export-') as scratch:   # not beside the target, which Box may sync
        snapshot = Path(scratch) / 'snapshot.db'
        progress('Taking a copy of all saved markings and sorts…')
        with closing(readonly(database)) as original, closing(sqlite3.connect(snapshot)) as copy:
            original.backup(copy, pages=2048, progress=lambda *args: check(cancelled))
        with closing(readonly(snapshot)) as connection:
            if connection.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('The saved annotation database did not pass its integrity check.')
            layout = database_layout(connection)
            recordings = raw_manifest(root, catalog, connection, layout, progress, cancelled)
            if 'spike_sort_history' in layout:
                layout['spike_sort_history']['count'] = 0   # older versions of the sorts stay in this Viz
            patients, lists = clinical_patients(clinical), figure_lists(results, data_dir)
            code = source_archive()
            code_sha = hashlib.sha256(code).hexdigest()
            metadata = {name: json.loads((data_dir / name).read_text()) for name in METADATA
                        if (data_dir / name).is_file()}
            manifest = {'backup_format': BACKUP_FORMAT, 'created_at': datetime.now(timezone.utc).isoformat(),
                        'app_version': version, 'app_build': str(build), 'tables': layout,
                        'raw_files': {path: {'size': file['size'], 'sha256': file['sha256']} for path, file in recordings.items()},
                        'metadata': metadata,
                        'source_archive': {'filename': 'Viz-Source.zip', 'sha256': code_sha,
                                           'zip_base64': base64.b64encode(code).decode('ascii')},
                        'range_overrides': sorted(range_overrides)}
            checksums = {name: hashlib.sha256(packed(value).encode()).hexdigest() for name, value in
                         (('manifest', manifest), ('patients', patients), ('figure_lists', lists))}
            checksums['tables'], spikes = {}, {}
            partial = Path(scratch) / 'export.json'
            with partial.open('w', encoding='utf-8', newline='\n') as output:
                output.write('{\n"format":' + packed(FORMAT) + ',\n"about":' + packed(ABOUT) +
                             ',\n"patients":' + packed(patients) + ',\n"figure_lists":' + packed(lists) +
                             ',\n"manifest":' + packed(manifest) + ',\n"review_rows":[\n')
                first = True
                for table, spec in layout.items():
                    progress(f'Exporting {spec["count"]} saved rows: {table}…')
                    digest = hashlib.sha256()
                    columns = ','.join(f'"{name}"' for name in spec['columns'])
                    rows = connection.execute(f'SELECT {columns} FROM "{table}" ORDER BY rowid') if spec['count'] else ()
                    if table == 'spike_sorts':
                        rows = in_threads(compact_sort(spec['columns'], root, recordings), rows, cancelled)
                    for row in rows:
                        check(cancelled)
                        extra = {}
                        if table == 'spike_sorts':
                            row, extra['sort'], times = row
                            named = dict(zip(spec['columns'], row))
                            spikes[named['recording_id'], named['channel_key']] = times
                        row = normalize_row_span_types(table, spec['columns'], row)
                        line = packed({'table': table, 'values': encode_row(row), **extra})
                        if len(line) >= MAX_LINE:
                            raise ValueError('A saved sort is too large to share.')
                        digest.update((line + '\n').encode())
                        output.write(('' if first else '\n,') + line)
                        first = False
                    checksums['tables'][table] = digest.hexdigest()
                output.write(('\n' if not first else '') + '],\n')
                # Summary helpers may carry forward legacy choices. They operate
                # only on the disposable snapshot, after its exact rows were archived.
                progress('Building the analysis summary and including neuron comments…')
                flags = RecordingFlags(root)
                flags.path = snapshot
                try:
                    document = CropStore(flags).export_document(catalog, reader.SourceCache(
                        Path(scratch) / 'reader.sqlite3'), range_overrides=range_overrides)
                    notes = dict(connection.execute('SELECT recording_id,note FROM neuron_notes')) if 'neuron_notes' in layout else {}
                    used, kept = spans_in_figures(lists), repeats(lists)
                    people = {unit['patient']: unit['canon'] for unit in lists.get('units.json', ())}
                    for entry in document['recordings']:
                        check(cancelled)
                        channel = entry.get('spike_channel')
                        sorted_channels = {key: spikes[recording, key] for recording, key in spikes if recording == entry['recording_id']}
                        times = sorted_channels.pop(packed(channel), None) if channel else None
                        if entry.get('detected_spikes') is None:
                            times = None   # the sort does not fit the present span or channel; review_rows keeps it
                        crop = (entry.get('crop') or {}).get('interval_seconds')
                        entry['spike_times_seconds'] = times
                        entry['firing_rate_hz'] = round(len(times) / (crop['end'] - crop['start']), 3) if times and crop else None
                        if sorted_channels:
                            entry['other_sorted_channels'] = [{'channel_key': json.loads(key), 'spike_times_seconds': value}
                                                              for key, value in sorted_channels.items()]
                        entry.pop('emg_tremor_segments', None)   # emg_spans holds the same intervals with their types
                        entry['emg_spans_in_figures'] = used.get(entry['recording_id'], [])
                        entry['neuron_notes'] = notes.get(entry['recording_id'], '')
                        entry['recording_path'] = str(Path(entry['recording_path']).resolve().relative_to(root))
                        entry['person_id'] = people.get(entry.get('patient'), entry.get('patient'))
                        entry['repeat_of'] = kept.get(entry['recording_path'])
                    summary = packed(document['recordings'])
                    checksums['recordings'] = hashlib.sha256(summary.encode()).hexdigest()
                    output.write('"review_checksums":' + packed(checksums) + ',\n')
                    output.write('"recordings":' + summary + '\n}\n')
                    output.flush()
                    os.fsync(output.fileno())
                finally:
                    flags.close()
            check(cancelled)
            publish(partial, target)
            return {'path': str(target), 'clinical': bool(patients), 'recordings': len(document['recordings']),
                    'tables': {name: spec['count'] for name, spec in layout.items()}}


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON field: {key}')
        result[key] = value
    return result


def parse(text):
    return json.loads(text, object_pairs_hook=strict_object,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Invalid JSON number.')))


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
    for i, (relative, expected) in enumerate(raw.items()):
        check(cancelled)
        progress(f'Verifying collaborator recording {i + 1} of {len(raw)}…')
        path = recording_file(root, relative)
        before = path.stat()
        if before.st_size != expected['size'] or file_hash(path, cancelled) != expected['sha256']:
            raise ValueError(f'Recording differs from the exported original: {relative}. No markings were activated.')
        after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError(f'Recording changed during import: {relative}')
        local[relative] = [relative, after.st_size, after.st_mtime_ns, after.st_ctime_ns]
    return local


def restore_sorts(connection, root, progress, cancelled):
    """Cut the waveforms of compact sorts from the recordings, which have been verified by now."""
    import sort_archive
    def work(row):
        paths = [recording_file(root, path) for path in json.loads(row[2])]
        return row[0], row[1], sort_archive.restore(row[4], paths, row[1], row[3])
    rows = [row for row in connection.execute(
        'SELECT recording_id,channel_key,source_files,sampling_rate,events FROM spike_sorts') if sort_archive.is_compact(row[4])]
    for i, (recording, channel, events) in enumerate(in_threads(work, rows, cancelled), 1):
        progress(f'Cutting spike waveforms from the recordings: {i} of {len(rows)}…')
        connection.execute('UPDATE spike_sorts SET events=? WHERE recording_id=? AND channel_key=?', (events, recording, channel))


def rebase_sorts(connection, original_files, local_files, sorts):
    """Adapt timestamps only after hashing identical raw bytes; keep stale sorts stale.

    sorts says for each sort of a new export whether it was current, and gives its feature token. Older exports have the
    file times instead."""
    from spike_sorting import same_source

    report = []
    def token(row, signature):
        return feature_token([signature, *row[4:]])
    keys = connection.execute('SELECT recording_id,channel_key FROM spike_sorts').fetchall()
    for sort_key in keys:
        row = connection.execute('''SELECT recording_id,channel_key,source_files,source_signature,
            span_start,span_end,sampling_rate,selected_cluster,parameters,events FROM spike_sorts
            WHERE recording_id=? AND channel_key=?''', sort_key).fetchone()
        key, channel, sources, old = row[:4]
        sources = json.loads(sources)
        if not sources or any(path not in original_files for path in sources):
            raise ValueError('A saved sort references a recording absent from the manifest.')
        exported = sorts.get(sort_key)
        compatible = exported['current'] if exported else is_current(old, sources, original_files)
        local_signature = packed(sorted(local_files[path] for path in sources))
        new = local_signature if compatible else ('[]' if exported or same_source(old, local_signature) else old)
        if new == old:
            continue
        if compatible:
            before, after = exported['token'] if exported else token(row, old), token(row, new)
            for method, results in connection.execute('''SELECT method,results FROM spike_features
                    WHERE recording_id=? AND channel_key=? AND sort_token=?''', (key, channel, before)).fetchall():
                decoded = json.loads(results)
                if decoded.get('sort_token') == before:
                    decoded['sort_token'] = after
                    results = json.dumps(decoded)
                connection.execute('''UPDATE spike_features SET sort_token=?,results=?
                    WHERE recording_id=? AND channel_key=? AND sort_token=? AND method=?''',
                                   (after, results, key, channel, before, method))
        connection.execute('UPDATE spike_sorts SET source_signature=? WHERE recording_id=? AND channel_key=?',
                           (new, key, channel))
        report.append({'recording_id': key, 'channel_key': channel, 'original_signature': old,
                       'local_signature': new, 'originally_compatible': compatible})
    return report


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


def import_review(source, root, support, *, clinical=None, progress=lambda message: None, cancelled=lambda: False):
    """Create a new review copy. Activation is a separate, reversible UI action."""
    source, root, support = Path(source), Path(root).resolve(), Path(support)
    copies = support / 'Review copies'
    copies.mkdir(parents=True, exist_ok=True)
    final = copies / f'{stamp()}-{uuid.uuid4().hex[:8]}'
    with tempfile.TemporaryDirectory(prefix='.import-', dir=copies) as scratch:
        scratch = Path(scratch)
        data = scratch / 'Data'
        data.mkdir()
        database = data / 'recording_flags.db'
        connection = trusted_database(database)
        try:
            with source.open('r', encoding='utf-8') as file:
                saved_format = read_field(file, 'format') if read_line(file) == '{' else None
                if saved_format not in (FORMAT, OLD_FORMAT):
                    raise ValueError('This file is not a complete Viz export. Export it again from Viz.')
                sections = {}
                if saved_format == FORMAT:
                    read_field(file, 'about')
                    sections = {name: read_field(file, name) for name in ('patients', 'figure_lists')}
                manifest = read_field(file, 'manifest')
                if manifest['backup_format'] != BACKUP_FORMAT:
                    raise ValueError('Unsupported review backup version.')
                layout = manifest['tables']
                allowed = {name: table_columns(connection, name) for name in (*SCHEMA, 'sqlite_sequence')}
                if not isinstance(layout, dict) or not layout:
                    raise ValueError('The review contains no annotation tables.')
                for name, spec in layout.items():
                    if name not in allowed or set(spec['columns']) != set(allowed[name]) or len(spec['columns']) != len(allowed[name]):
                        raise ValueError('Unsupported annotation table or columns.')
                    if type(spec['count']) is not int or spec['count'] < 0:
                        raise ValueError('Invalid annotation count.')
                if read_line(file) != '"review_rows":[':
                    raise ValueError('The full saved annotations are missing.')
                counts, sorts = dict.fromkeys(layout, 0), {}
                digests = {name: hashlib.sha256() for name in layout}
                connection.execute('BEGIN')
                connection.execute('DELETE FROM sqlite_sequence')
                first = True
                while (line := read_line(file)) != '],':
                    check(cancelled)
                    # Export separates rows with a comma at the start of the next
                    # line. Keeping each row on one line bounds importer memory.
                    if not first:
                        if not line.startswith(','):
                            raise ValueError('Invalid review row separator.')
                        line = line[1:]
                    item = parse(line)
                    name, values = item['table'], item['values']
                    if set(item) - {'sort'} != {'table', 'values'} or name not in layout:
                        raise ValueError('Unknown annotation row.')
                    spec = layout[name]
                    if len(values) != len(spec['columns']):
                        raise ValueError('Wrong number of annotation fields.')
                    columns = ','.join(f'"{column}"' for column in spec['columns'])
                    if name == 'sqlite_sequence' and counts[name] == 0:
                        connection.execute('DELETE FROM sqlite_sequence')
                    # The checksum below covers the row as exported; only the restored copy gets current span types.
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
                    first = False
                checksums = read_field(file, 'review_checksums')
                summary = read_field(file, 'recordings', comma=False)
                if read_line(file) != '}' or file.read(1):
                    raise ValueError('Unexpected data after the review export.')
                if (checksums['manifest'] != hashlib.sha256(packed(manifest).encode()).hexdigest()
                        or checksums['recordings'] != hashlib.sha256(packed(summary).encode()).hexdigest()
                        or any(checksums[name] != hashlib.sha256(packed(value).encode()).hexdigest()
                               for name, value in sections.items())
                        or checksums['tables'] != {name: digest.hexdigest() for name, digest in digests.items()}
                        or counts != {name: spec['count'] for name, spec in layout.items()}):
                    raise ValueError('The review file is incomplete or its checksums do not match.')
                validate_sources(connection, manifest)
                local = verify_recordings(root, manifest, progress, cancelled)
                progress('Verifying saved sorts and reviews…')
                restore_sorts(connection, root, progress, cancelled)
                report = rebase_sorts(connection, manifest['raw_files'], local, sorts)
                connection.commit()
                if connection.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                    raise ValueError('The restored annotations did not pass their integrity check.')
                metadata = manifest['metadata']
                if not set(metadata) <= set(METADATA):
                    raise ValueError('Unsupported auxiliary metadata in the export.')
                for name, value in metadata.items():
                    (data / name).write_text(packed(value), encoding='utf-8')
                if sections.get('figure_lists'):
                    (data / IMPORTED_LISTS).write_text(packed(sections['figure_lists']), encoding='utf-8')
                code = manifest['source_archive']
                content = base64.b64decode(code['zip_base64'], validate=True)
                if hashlib.sha256(content).hexdigest() != code['sha256']:
                    raise ValueError('The source archive checksum does not match.')
                # Save for building, never extract or run code during import.
                (scratch / 'Viz-Source.zip').write_bytes(content)
                (scratch / 'import-report.json').write_text(packed({
                    'source_export': str(source.resolve()), 'created_at': manifest['created_at'],
                    'app_version': manifest['app_version'], 'app_build': manifest['app_build'],
                    'original_checksums': checksums, 'tables': counts, 'sort_signature_changes': report}), encoding='utf-8')
            check(cancelled)
        finally:
            connection.close()
        # TemporaryDirectory removes only this task's unfinished import. The
        # completed review copy and all pre-existing workspaces stay untouched.
        shutil.move(str(scratch), str(final))
        if clinical and sections.get('patients') and not Path(clinical).exists():
            Path(clinical).write_text(packed({'version': 1, 'source': 'Imported with the markings', 'patients': {
                name: {**record, 'database_id': name} for name, record in sections['patients'].items()}}), encoding='utf-8')
    return {'workspace': str(final), 'recordings': len(summary), 'tables': counts}
