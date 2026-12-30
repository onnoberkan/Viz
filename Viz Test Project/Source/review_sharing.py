"""Stream complete review exports without loading spike-sort archives into memory.

The JSON contains ordinary analysis records and a typed SQLite row backup with current category labels.
Only application-owned schema is used on import; supplied SQL is never executed.
"""

import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import sys
import tempfile
import uuid
import zipfile

from review_schema import SCHEMA

FORMAT = 'viz-test-good-channels-v5'
BACKUP_FORMAT = 'viz-test-review-rows-v2'
LEGACY_FORMAT = 'viz-test-good-channels-v4'
LEGACY_BACKUP_FORMAT = 'viz-test-review-rows-v1'
METADATA = ('library-files.json', 'patient-target-evidence.json')
MAX_LINE = 64 * 1024 * 1024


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
        return (Path(sys._MEIPASS) / 'project_source/Viz-Test-Source.zip').read_bytes()
    project = Path(project or Path(__file__).resolve().parent.parent)
    files = list((project / 'Source').glob('*.py'))
    files += [project / name for name in ('README.md', 'requirements-build.txt', 'rebuild-viz-test.sh')]
    tests = project / 'Tests'
    if tests.is_dir():
        files += list(tests.glob('test_*.py'))
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            relative = Path('Viz Test Project') / path.relative_to(project)
            info = zipfile.ZipInfo(relative.as_posix(), (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if path.suffix == '.sh' else 0o100644) << 16
            archive.writestr(info, path.read_bytes())
    return output.getvalue()


def publish_unique(temporary, target):
    """Publish atomically without ever replacing an existing export."""
    target = Path(target)
    for candidate in (target, target.with_name(f'{target.stem}-{stamp()}-{uuid.uuid4().hex[:8]}{target.suffix}')):
        try:
            os.link(temporary, candidate)
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError('Choose another export filename.')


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


def export_annotation_row(table, columns, row):
    """New shares use the current EMG label while keeping original files and rows untouched."""
    if table=='crop_reviews' and 'tremors' in columns:
        from crop_data import canonical_tremors
        index=columns.index('tremors');original=json.loads(row[index]);merged=canonical_tremors(original)
        if original!=merged:
            row=list(row);row[index]=json.dumps(merged,ensure_ascii=False)
    return row


SORT_ROW = '''SELECT recording_id,channel_key,source_files,source_signature,
    span_start,span_end,sampling_rate,selected_cluster,parameters,events FROM spike_sorts
    WHERE recording_id=? AND channel_key=?'''


def rekey_saved_features(connection, row, new_signature, new_events):
    """Keep calculated features tied to the same sort after a storage-only change."""
    if not table_columns(connection, 'spike_features'):
        return

    def token(signature, events):
        digest = hashlib.sha256(json.dumps((signature, *row[4:9]), separators=(',', ':')).encode())
        digest.update(events)
        return digest.hexdigest()

    key, channel, _, old_signature = row[:4]
    before, after = token(old_signature, row[9]), token(new_signature, new_events)
    if before == after:
        return
    for method, results in connection.execute('''SELECT method,results FROM spike_features
            WHERE recording_id=? AND channel_key=? AND sort_token=?''', (key, channel, before)).fetchall():
        decoded = json.loads(results)
        if decoded.get('sort_token') == before:
            decoded['sort_token'] = after
            results = json.dumps(decoded)
        # A previous import can already have cached that same sort under the destination token.
        connection.execute('''UPDATE OR REPLACE spike_features SET sort_token=?,results=?
            WHERE recording_id=? AND channel_key=? AND sort_token=? AND method=?''',
                           (after, results, key, channel, before, method))


def compact_snapshot_sorts(connection, progress, cancelled):
    from recording_spans import RecordingSpan
    from spike_sorting import compact_sort_events

    if not table_columns(connection, 'spike_sorts'):
        return
    keys = connection.execute('SELECT recording_id,channel_key FROM spike_sorts').fetchall()
    for index, key in enumerate(keys, 1):
        check(cancelled)
        if index == 1 or index % 100 == 0 or index == len(keys):
            progress(f'Packing current spike sort {index} of {len(keys)}…')
        row = connection.execute(SORT_ROW, key).fetchone()
        try:
            compact = compact_sort_events(row[9], row[6], RecordingSpan(*row[4:6]), row[7], json.loads(row[8]))
        except ValueError as error:
            raise ValueError(f'Cannot compact the saved sort for {json.loads(row[2])[0]}: {error}') from error
        if compact != row[9]:
            rekey_saved_features(connection, row, row[3], compact)
            connection.execute('UPDATE spike_sorts SET events=? WHERE recording_id=? AND channel_key=?',
                               (compact, *key))


def export_review(target, database, root, catalog, *, version, build, data_dir,
                  range_overrides=(), version_metadata=None, progress=lambda message: None, cancelled=lambda: False):
    """Export a consistent copy of current sorts and annotations in compact form."""
    from crop_data import CropStore
    from recording_flags import RecordingFlags
    import alpha_reader as reader

    target, root, data_dir = Path(target), Path(root).resolve(), Path(data_dir)
    if target.suffix.lower() != '.json':
        target = target.with_suffix('.json')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.viz-export-', dir=target.parent) as scratch:
        snapshot = Path(scratch) / 'snapshot.db'
        progress('Taking a copy of all saved markings and sorts…')
        with closing(readonly(database)) as original, closing(sqlite3.connect(snapshot)) as copy:
            original.backup(copy, pages=2048, progress=lambda *args: check(cancelled))
        with closing(sqlite3.connect(snapshot)) as connection, connection:
            if connection.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('The saved annotation database did not pass its integrity check.')
            layout = database_layout(connection)
            if layout.pop('spike_sort_history', None) is not None and 'sqlite_sequence' in layout:
                cursor = connection.execute("DELETE FROM sqlite_sequence WHERE name='spike_sort_history'")
                layout['sqlite_sequence']['count'] -= cursor.rowcount
            compact_snapshot_sorts(connection, progress, cancelled)
        with closing(readonly(snapshot)) as connection:
            recordings = raw_manifest(root, catalog, connection, layout, progress, cancelled)
            code = source_archive()
            code_sha = hashlib.sha256(code).hexdigest()
            companion = f'Viz-Test-Source-{version}-build-{build}-{code_sha[:10]}.zip'
            metadata = {name: json.loads((data_dir / name).read_text()) for name in METADATA
                        if (data_dir / name).is_file()}
            manifest = {'backup_format': BACKUP_FORMAT, 'created_at': datetime.now(timezone.utc).isoformat(),
                        'app_version': version, 'app_build': str(build), 'tables': layout,
                        'raw_files': recordings, 'metadata': metadata,
                        'source_archive': {'filename': companion, 'sha256': code_sha,
                                           'zip_base64': base64.b64encode(code).decode('ascii')},
                        'range_overrides': sorted(range_overrides)}
            if version_metadata is not None:
                manifest['version'] = version_metadata
            checksums = {'manifest': hashlib.sha256(packed(manifest).encode()).hexdigest(), 'tables': {}}
            partial = Path(scratch) / 'export.json'
            with partial.open('w', encoding='utf-8', newline='\n') as output:
                output.write('{\n"format":' + packed(FORMAT) + ',\n"manifest":' + packed(manifest) + ',\n"review_rows":[\n')
                first = True
                for table, spec in layout.items():
                    progress(f'Exporting {spec["count"]} saved rows: {table}…')
                    digest = hashlib.sha256()
                    columns = ','.join(f'"{name}"' for name in spec['columns'])
                    for row in connection.execute(f'SELECT {columns} FROM "{table}" ORDER BY rowid'):
                        check(cancelled)
                        line = packed({'table': table, 'values': encode_row(export_annotation_row(table,spec['columns'],row))})
                        digest.update((line + '\n').encode())
                        output.write(('' if first else '\n,') + line)
                        first = False
                    checksums['tables'][table] = digest.hexdigest()
                output.write(('\n' if not first else '') + '],\n')
                # Summary helpers may carry forward legacy choices. They operate
                # only on the disposable snapshot, after its annotation rows were archived.
                progress('Building the analysis summary and including neuron comments…')
                flags = RecordingFlags(root)
                flags.path = snapshot
                try:
                    document = CropStore(flags).export_document(catalog, reader.SourceCache(
                        Path(scratch) / 'reader.sqlite3'), range_overrides=range_overrides)
                    notes = dict(connection.execute('SELECT recording_id,note FROM neuron_notes')) if 'neuron_notes' in layout else {}
                    for entry in document['recordings']:
                        check(cancelled)
                        entry['neuron_notes'] = notes.get(entry['recording_id'], '')
                        entry['recording_relative_path'] = str(Path(entry['recording_path']).resolve().relative_to(root))
                    summary = packed(document['recordings'])
                    checksums['recordings'] = hashlib.sha256(summary.encode()).hexdigest()
                    output.write('"review_checksums":' + packed(checksums) + ',\n')
                    output.write('"recordings":' + summary + '\n}\n')
                    output.flush()
                    os.fsync(output.fileno())
                finally:
                    flags.close()
            check(cancelled)
            code_path = Path(scratch) / 'source.zip'
            code_path.write_bytes(code)
            source_path = publish_unique(code_path, target.parent / companion)
            final = publish_unique(partial, target)
            return {'path': str(final), 'source': str(source_path),
                    'recordings': len(document['recordings']),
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
        raise ValueError(f'Expected {name}. Use the original complete export from Viz Test 3.6 or later.')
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


def rebase_sorts(connection, original_files, local_files):
    """Adapt timestamps only after hashing identical raw bytes; keep stale sorts stale."""
    from spike_sorting import same_source

    report = []
    keys = connection.execute('SELECT recording_id,channel_key FROM spike_sorts').fetchall()
    for sort_key in keys:
        row = connection.execute(SORT_ROW, sort_key).fetchone()
        key, channel, sources, old = row[:4]
        sources = json.loads(sources)
        if not sources or any(path not in original_files for path in sources):
            raise ValueError('A saved sort references a recording absent from the manifest.')
        exported = packed(sorted([path, original_files[path]['size'], original_files[path]['mtime_ns'],
                                  original_files[path]['ctime_ns']] for path in sources))
        compatible = same_source(old, exported)
        local_signature = packed(sorted(local_files[path] for path in sources))
        new = local_signature if compatible else ('[]' if same_source(old, local_signature) else old)
        if new == old:
            continue
        if compatible:
            rekey_saved_features(connection, row, new, row[9])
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


def import_review(source, root, support, *, progress=lambda message: None, cancelled=lambda: False):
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
                if read_line(file) != '{':
                    raise ValueError('Choose an original portable Viz markings export.')
                file_format = read_field(file, 'format')
                formats = {FORMAT: BACKUP_FORMAT, LEGACY_FORMAT: LEGACY_BACKUP_FORMAT}
                if file_format not in formats:
                    raise ValueError('Choose a Viz portable markings export (v4 or v5). Summary-only JSON cannot restore markings.')
                manifest = read_field(file, 'manifest')
                if manifest['backup_format'] != formats[file_format]:
                    raise ValueError('Unsupported review backup version.')
                compact = file_format == FORMAT
                layout = manifest['tables']
                allowed = {name: table_columns(connection, name) for name in (*SCHEMA, 'sqlite_sequence')}
                if not isinstance(layout, dict) or not layout:
                    raise ValueError('The review contains no annotation tables.')
                if compact and 'spike_sort_history' in layout:
                    raise ValueError('A compact review must not contain previous spike sorts.')
                for name, spec in layout.items():
                    if name not in allowed or set(spec['columns']) != set(allowed[name]) or len(spec['columns']) != len(allowed[name]):
                        raise ValueError('Unsupported annotation table or columns.')
                    if type(spec['count']) is not int or spec['count'] < 0:
                        raise ValueError('Invalid annotation count.')
                if read_line(file) != '"review_rows":[':
                    raise ValueError('The full saved annotations are missing.')
                counts = dict.fromkeys(layout, 0)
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
                    if set(item) != {'table', 'values'} or name not in layout:
                        raise ValueError('Unknown annotation row.')
                    spec = layout[name]
                    if len(values) != len(spec['columns']):
                        raise ValueError('Wrong number of annotation fields.')
                    columns = ','.join(f'"{column}"' for column in spec['columns'])
                    if name == 'sqlite_sequence' and counts[name] == 0:
                        connection.execute('DELETE FROM sqlite_sequence')
                    restored_row = decode_row(values)
                    if compact and name == 'spike_sorts':
                        from recording_spans import RecordingSpan
                        from spike_sorting import compact_sort_events

                        sort = dict(zip(spec['columns'], restored_row))
                        compact_sort_events(sort['events'], sort['sampling_rate'],
                                            RecordingSpan(sort['span_start'], sort['span_end']),
                                            sort['selected_cluster'], json.loads(sort['parameters']),
                                            require_compact=True)
                    connection.execute(f'INSERT INTO "{name}" ({columns}) VALUES ({",".join("?" for _ in values)})',
                                       restored_row)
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
                        or checksums['tables'] != {name: digest.hexdigest() for name, digest in digests.items()}
                        or counts != {name: spec['count'] for name, spec in layout.items()}):
                    raise ValueError('The review file is incomplete or its checksums do not match.')
                validate_sources(connection, manifest)
                local = verify_recordings(root, manifest, progress, cancelled)
                progress('Verifying saved sorts and reviews…')
                report = rebase_sorts(connection, manifest['raw_files'], local)
                connection.commit()
                if connection.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                    raise ValueError('The restored annotations did not pass their integrity check.')
                metadata = manifest['metadata']
                if not set(metadata) <= set(METADATA):
                    raise ValueError('Unsupported auxiliary metadata in the export.')
                for name, value in metadata.items():
                    (data / name).write_text(packed(value), encoding='utf-8')
                code = manifest['source_archive']
                content = base64.b64decode(code['zip_base64'], validate=True)
                if hashlib.sha256(content).hexdigest() != code['sha256']:
                    raise ValueError('The source archive checksum does not match.')
                # Save for building, never extract or run code during import.
                (scratch / 'Viz-Test-Source.zip').write_bytes(content)
                (scratch / 'import-report.json').write_text(packed({
                    'source_export': str(source.resolve()), 'created_at': manifest['created_at'],
                    'app_version': manifest['app_version'], 'app_build': manifest['app_build'],
                    'version_id': manifest.get('version', {}).get('id'),
                    'original_checksums': checksums, 'tables': counts, 'sort_signature_changes': report}), encoding='utf-8')
            check(cancelled)
        finally:
            connection.close()
        # TemporaryDirectory removes only this task's unfinished import. The
        # completed review copy and all pre-existing workspaces stay untouched.
        shutil.move(str(scratch), str(final))
    return {'workspace': str(final), 'recordings': len(summary), 'tables': counts}
