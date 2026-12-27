"""Run with .venv/bin/python -m unittest discover -s Tests from the project."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'App'))
# Importing the existing stores requires these local settings. Tests patch their
# values again for each fixture and never use a real annotation workspace.
os.environ.setdefault('VIZ_SUPPORT', '/private/tmp/viz-sharing-unused')
os.environ.setdefault('VIZ_RECORDINGS', '/private/tmp/viz-sharing-unused-raw')
import library_paths
from recording_flags import RecordingFlags
from recording_spans import SpanStore
from neuron_notes import NeuronNotes
from spike_features import FeatureStore
from spike_sorting import SpikeSortStore
from review_sharing import (export_review, import_review, trusted_database, packed,
                            file_hash, database_layout, source_archive)


class ReviewSharingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='viz-sharing-test-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name).resolve()
        self.root = self.directory / 'original/raw_UCSF'
        self.other = self.directory / 'collaborator/raw_UCSF'
        self.support = self.directory / 'Viz markings'
        self.data = self.support / 'Workspace/00 Viz/Data'
        self.data.mkdir(parents=True)
        self.database = self.data / 'recording_flags.db'
        self.relative = 'UCSF_900/right_hemisphere/neuron_5.plx'
        for root in (self.root, self.other):
            path = root / self.relative
            path.parent.mkdir(parents=True)
            path.write_bytes(b'identical original recording bytes\x00\xff')
        self.path = self.root / self.relative
        # Copies on another Mac may have different file dates.
        os.utime(self.other / self.relative, ns=(100000000000, 100000000000))
        self.key = hashlib.sha256(packed([self.relative]).encode()).hexdigest()
        self.sources = packed([self.relative])
        self.channel = packed(['ContinuousChannel001', 1, 20000, 1, 1])
        self.comment = 'Neuron comment α 🧠\n\nLine two. "quotes" \\ NUL:\u0000'
        self.tremors = packed({packed(['EMG', 8, 1000, 1, 1]): [[0, 2], [8, 12]]})
        stat = self.path.stat()
        signature = packed([[self.relative, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]])
        import numpy as np
        payload = io.BytesIO()
        np.savez_compressed(payload, times=np.array([2., 3., 4.]), labels=np.array([0, 0, 0], dtype='int32'),
                            waveforms=np.zeros((3, 3)), features=np.zeros((3, 2)),
                            run_indices=np.zeros(3, dtype='int32'), sample_indices=np.array([40000, 60000, 80000]))
        self.events = payload.getvalue()
        self.parameters = packed({'filtering': False})
        connection = trusted_database(self.database)
        with connection:
            connection.execute('INSERT INTO recording_flags VALUES (?,?,?,?,?,?)',
                               (self.key, 'UCSF_900', 'neuron_5', self.sources, 0, 'saved'))
            connection.execute('INSERT INTO neuron_notes VALUES (?,?,?,?)', (self.key, self.sources, self.comment, 'saved'))
            connection.execute('INSERT INTO recording_spans VALUES (?,?,?,?,?)', (self.key, self.sources, 1., 10., 'saved'))
            connection.execute('INSERT INTO spike_sorts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                               (self.key, self.channel, self.sources, signature, 1., 10., 20000., 0,
                                self.parameters, self.events, 'sort-revision', 3))
            connection.execute('INSERT INTO spike_sort_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                               (7, self.key, self.channel, self.sources, signature, 1., 10., 20000., 0,
                                self.parameters, self.events, 'old-revision', 'apply'))
            connection.execute('INSERT INTO unit_acceptance VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                               (self.key, self.channel, 'sort-revision', 0, 'accepted', 0, 0,
                                'uncertain', 'cardiac evidence', 'review notes µ\nsecond line', 'reviewed'))
            connection.execute('''INSERT INTO crop_reviews
                (recording_id,source_files,patient,spike_channel,crop_start,crop_end,
                 detected_spikes,selected_cluster,selected_cluster_spikes,crop_basis,sort_updated_at,tremors,requested_spikes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                               (self.key, self.sources, 'UCSF_900', self.channel, 2., 4., 3, 0, 3,
                                'selected_cluster', 'sort-revision', self.tremors, 3))
            connection.execute('INSERT INTO recording_flag_history VALUES (?,?,?,?,?,?,?,?)',
                               (9, self.key, 'UCSF_900', 'neuron_5', 1, 0, 'changed', 'manual'))
            connection.execute('INSERT INTO recording_flag_migrations VALUES (?,?)', ('rejected_units_not_good_v1', 'applied'))
            connection.execute('INSERT INTO patient_good_ecog VALUES (?,?,?)', ('UCSF_900', packed([['name', 'continuouschannel004']]), 'saved'))
            connection.execute('INSERT INTO patient_channels VALUES (?,?,?)', ('UCSF_900', '[]', 'saved'))
            connection.execute('INSERT INTO patient_channel_modes VALUES (?,?)', ('UCSF_900', 0))
            connection.execute('INSERT INTO patient_channel_labels VALUES (?,?,?,?)', ('UCSF_900', '["name","continuouschannel004"]', 'ECoG', 'saved'))
            connection.execute('INSERT INTO recording_channel_labels VALUES (?,?,?,?,?)', (self.key, self.sources, self.channel, 'Spike', 'saved'))
            for name in ('channel_label_migrations', 'viz_test_migrations'):
                connection.execute(f'INSERT INTO {name} VALUES (?,?)', ('saved migration', 'applied'))
            # Keep a sequence beyond the current max to catch lost history counters.
            connection.execute("UPDATE sqlite_sequence SET seq=100 WHERE name='spike_sort_history'")
            token = hashlib.sha256(json.dumps((signature, 1., 10., 20000., 0, self.parameters), separators=(',', ':')).encode())
            token.update(self.events)
            self.token = token.hexdigest()
            connection.execute('INSERT INTO spike_features VALUES (?,?,?,?,?,?)',
                               (self.key, self.channel, self.token, 'test-method', packed({'sort_token': self.token, 'values': [1, 2]}), 'calculated'))
        connection.close()
        self.original_hash = file_hash(self.database)
        (self.data / 'library-files.json').write_text(packed({'files': {self.relative: {'acquisition_name': 'original'}}}))
        (self.data / 'patient-target-evidence.json').write_text(packed({'version': 1, 'patients': {}}))
        self.summary = {'format': 'viz-test-good-channels-v3', 'recordings': [
            {'recording_id': self.key, 'recording_path': str(self.path), 'good_recording': False,
             'good_ecog_channels': [{'channel': 'ContinuousChannel004'}]}]}
        self.patches = [patch.object(library_paths, 'SUPPORT', self.support),
                        patch.object(library_paths, 'WORKSPACE', self.support / 'Workspace/00 Viz'),
                        patch.object(library_paths, 'RECORDINGS', self.other)]
        for context in self.patches:
            context.start()
            self.addCleanup(context.stop)

    def export(self):
        with patch('crop_data.CropStore.export_document', return_value=json.loads(packed(self.summary))):
            return export_review(self.directory / 'good_channels.json', self.database, self.root,
                                 {'UCSF_900': [self.path]}, version='3.6.0', build='83', data_dir=self.data)

    def view(self, root):
        path = root / self.relative
        stat = path.stat()
        return SimpleNamespace(sources=[SimpleNamespace(path=path, size=stat.st_size,
                               mtime_ns=stat.st_mtime_ns, ctime_ns=stat.st_ctime_ns)], duration=12.)

    def assert_unchanged(self):
        self.assertEqual(self.original_hash, file_hash(self.database))
        self.assertFalse((self.support / 'active-review.txt').exists())

    def test_complete_round_trip_and_relocated_sort(self):
        result = self.export()
        with Path(result['path']).open() as file:
            document = json.load(file)
        self.assertEqual(document['recordings'][0]['neuron_notes'], self.comment)
        self.assertEqual(document['recordings'][0]['recording_path'], self.relative)
        text = Path(result['path']).read_text()
        self.assertNotIn(str(self.directory), text)
        stat = self.path.stat()   # file times can be the date of the surgery
        self.assertNotIn(str(stat.st_mtime_ns), text)
        self.assertNotIn(str(stat.st_ctime_ns), text)
        restored = import_review(result['path'], self.other, self.support)
        database = Path(restored['workspace']) / 'Data/recording_flags.db'
        with sqlite3.connect(self.database) as before, sqlite3.connect(database) as after:
            for table, spec in database_layout(before).items():
                old = before.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                new = after.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                if table == 'spike_sort_history':
                    self.assertEqual(new, [])   # older versions of the sorts stay with the sender
                elif table not in ('spike_sorts', 'spike_features'):
                    self.assertEqual(old, new, table)
            self.assertEqual(after.execute('SELECT events FROM spike_sorts').fetchone()[0], self.events)
            self.assertEqual(after.execute('SELECT tremors FROM crop_reviews').fetchone()[0], self.tremors)
            self.assertEqual(after.execute('SELECT good FROM recording_flags').fetchone()[0], 0)
            self.assertEqual(after.execute('SELECT decision,notes FROM unit_acceptance').fetchone(),
                             ('accepted', 'review notes µ\nsecond line'))
        flags = RecordingFlags(self.other)
        flags.path = database
        view = self.view(self.other)
        channel = SimpleNamespace(key=tuple(json.loads(self.channel)), fs=20000.)
        try:
            saved = SpikeSortStore(flags).load(view, channel, SpanStore(flags).load(view))
            self.assertEqual(saved.spike_times.tolist(), [2., 3., 4.])
            self.assertEqual(NeuronNotes(flags).load(view), self.comment)
            new_token = FeatureStore(flags).token(view, channel, SpanStore(flags).load(view))
            self.assertNotEqual(new_token, self.token)
            feature = flags.connect().execute('SELECT sort_token,results FROM spike_features').fetchone()
            self.assertEqual(feature[0], new_token)
            self.assertEqual(json.loads(feature[1])['sort_token'], new_token)
        finally:
            flags.close()
        library_paths.select_workspace(restored['workspace'])
        self.assertEqual(library_paths.database_path(self.other), database)
        library_paths.select_workspace(library_paths.WORKSPACE)
        self.assertEqual(library_paths.database_path(self.other), self.database)
        self.assertEqual(self.original_hash, file_hash(self.database))

    def test_sustained_spans_export_and_import_as_voluntary_movement(self):
        channel = packed(['EMG', 8, 1000, 1, 1])
        saved = {channel: [[0, 2, 'rest'], [2, 5, 'sustained'], [5, 8, 'voluntary'], [8, 12, 'tremor']]}
        current = {channel: [[0, 2, 'rest'], [2, 8, 'voluntary'], [8, 12, 'tremor']]}
        with sqlite3.connect(self.database) as connection:
            connection.execute('UPDATE crop_reviews SET tremors=?', (packed(saved),))
        def restored_spans(export):
            database = Path(import_review(export['path'], self.other, self.support)['workspace']) / 'Data/recording_flags.db'
            with sqlite3.connect(database) as after:
                return json.loads(after.execute('SELECT tremors FROM crop_reviews').fetchone()[0])
        result = self.export()
        self.assertNotIn('sustained', Path(result['path']).read_text())
        self.assertEqual(restored_spans(result), current)
        # Exports from 3.7.0 can still contain sustained spans. The imported copy has voluntary movement instead.
        with patch('review_sharing.normalize_row_span_types', side_effect=lambda table, columns, values: values):
            older = self.export()
        self.assertIn('sustained', Path(older['path']).read_text())
        self.assertEqual(restored_spans(older), current)

    def test_a_new_export_replaces_the_older_file_and_a_failed_one_does_not(self):
        first = Path(self.export()['path'])
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE neuron_notes SET note='newer comment'")
        self.assertEqual(Path(self.export()['path']), first)
        self.assertIn('newer comment', first.read_text())
        original = first.read_bytes()
        with patch('review_sharing.spans_in_figures', side_effect=ValueError('stopped')), self.assertRaises(ValueError):
            self.export()
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual([p.name for p in self.directory.iterdir() if 'good_channels' in p.name], [first.name])

    def test_clinical_data_and_figure_lists_travel_in_the_same_file(self):
        clinical, results = self.directory / 'clinical-data.json', self.directory / 'results'
        results.mkdir()
        clinical.write_text(packed({'version': 1, 'source': 'x', 'patients': {'UCSF_900': {'database_id': 'UCSF_999', 'sex': 'F'}}}))
        span = {'recording_id': self.key, 'channel': 'EMG', 'start': 0., 'end': 5., 'why': None}
        spans = [{**span, 'kind': 'sustained', 'final': 'movement', 'active_runs': [[1., 4.]], 'rest_ref': float('nan')},
                 {**span, 'kind': 'voluntary', 'final': 'unsure', 'why': 'brief burst (1 s)'},
                 {**span, 'kind': 'rest', 'final': 'unsure'}, {**span, 'kind': 'tremor', 'final': 'tremor'}]
        (results / 'pooled_spans.json').write_text(json.dumps(spans))
        unit = {'rid': self.key, 'patient': 'UCSF_900', 'canon': 'UCSF_900', 'person': 'UCSF_999', 'files': [self.relative]}
        other = {**unit, 'rid': 'f' * 64, 'files': ['UCSF_900/right_hemisphere/neuron_4.plx']}
        (results / 'units.json').write_text(json.dumps([unit, other]))
        (results / 'exclude.json').write_text(json.dumps({'exclude': [[self.key, 0]], 'groups': [
            {'keep': 'neuron_4.plx', 'drop': [str([self.key, 0])]}]}))
        with patch('crop_data.CropStore.export_document', return_value=json.loads(packed(self.summary))):
            result = export_review(self.directory / 'all.json', self.database, self.root, {'UCSF_900': [self.path]},
                                   version='3.14.0', build='98', data_dir=self.data, clinical=clinical, results=results)
        text = Path(result['path']).read_text()
        document = json.loads(text)
        self.assertEqual(document['patients'], {'UCSF_900': {'sex': 'F'}})
        self.assertNotIn('UCSF_999', text)
        self.assertIsNone(document['figure_lists']['pooled_spans.json'][0]['rest_ref'])
        self.assertEqual(document['figure_lists']['units.json'][0]['person'], 'UCSF_900')
        self.assertEqual(document['recordings'][0]['repeat_of'], other['files'][0])
        used = document['recordings'][0]['emg_spans_in_figures']
        self.assertEqual([(s['marked'], s['used_as'], s.get('doubtful', False)) for s in used],
                         [('voluntary', 'movement', False), ('voluntary', 'left out', False), ('rest', 'rest', True), ('tremor', 'tremor', False)])
        self.assertEqual(used[0]['active_seconds'], [[1., 4.]])
        received = self.directory / 'collaborator/clinical-data.json'
        import_review(result['path'], self.other, self.support, clinical=received)
        self.assertEqual(json.loads(received.read_text())['patients']['UCSF_900'], {'sex': 'F', 'database_id': 'UCSF_900'})
        received.write_text('their own file')
        import_review(result['path'], self.other, self.support, clinical=received)
        self.assertEqual(received.read_text(), 'their own file')

    def test_figure_lists_survive_export_of_an_imported_copy(self):
        results = self.directory / 'results'
        results.mkdir()
        (results / 'contacts.json').write_text(packed({'UCSF_900|right': {'kind': 'bipolar'}}))
        def export(name, root, data_dir, results=None):
            summary = json.loads(packed(self.summary))
            summary['recordings'][0]['recording_path'] = str(root / self.relative)
            with patch('crop_data.CropStore.export_document', return_value=summary):
                result = export_review(self.directory / name, data_dir / 'recording_flags.db', root, {'UCSF_900': [root / self.relative]},
                                       version='3.14.0', build='98', data_dir=data_dir, results=results)
            return result['path'], json.loads(Path(result['path']).read_text())
        path, first = export('first.json', self.root, self.data, results)
        copy = Path(import_review(path, self.other, self.support)['workspace']) / 'Data'
        self.assertEqual(export('second.json', self.other, copy)[1]['figure_lists'], first['figure_lists'])

    def test_a_damaged_sort_and_a_second_sorted_channel_are_exported(self):
        second = packed(['ContinuousChannel002', 2, 20000, 1, 1])
        with sqlite3.connect(self.database) as connection:
            row = list(connection.execute('SELECT * FROM spike_sorts').fetchone())
            row[1] = second
            connection.execute(f'INSERT INTO spike_sorts VALUES ({",".join("?" * len(row))})', row)
            connection.execute('UPDATE spike_sorts SET events=? WHERE channel_key=?', (b'damaged', self.channel))
        self.summary['recordings'][0].update(spike_channel=json.loads(self.channel), detected_spikes=3)
        result = self.export()
        entry = json.loads(Path(result['path']).read_text())['recordings'][0]
        self.assertIsNone(entry['spike_times_seconds'])
        self.assertEqual(entry['other_sorted_channels'], [{'channel_key': json.loads(second), 'spike_times_seconds': [2., 3., 4.]}])
        database = Path(import_review(result['path'], self.other, self.support)['workspace']) / 'Data/recording_flags.db'
        with sqlite3.connect(database) as after:
            self.assertEqual(after.execute('SELECT events FROM spike_sorts WHERE channel_key=?', (self.channel,)).fetchone()[0], b'damaged')

    def test_spikes_of_a_sort_that_no_longer_fits_are_not_listed(self):
        self.summary['recordings'][0].update(spike_channel=json.loads(self.channel), detected_spikes=3)
        self.assertEqual(json.loads(Path(self.export()['path']).read_text())['recordings'][0]['spike_times_seconds'], [2., 3., 4.])
        self.summary['recordings'][0]['detected_spikes'] = None
        self.assertIsNone(json.loads(Path(self.export()['path']).read_text())['recordings'][0]['spike_times_seconds'])

    def test_a_name_without_json_does_not_replace_another_file(self):
        (self.directory / 'units.v2.json').write_text('kept')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            export_review(self.directory / 'units.v2', self.database, self.root, {}, version='3.14.0', build='98', data_dir=self.data)
        self.assertEqual((self.directory / 'units.v2.json').read_text(), 'kept')

    def test_the_folder_that_holds_markings_is_found(self):
        from recording_locator import find_export, find_support
        project = self.directory / 'Project'
        app, old = project / 'App folder', project / '001_data/Viz markings'
        app.mkdir(parents=True)
        self.assertEqual(find_support(app), app / 'Viz markings')
        self.assertEqual(find_export(app, app / 'Viz markings').parent, app / 'Viz markings/Exports')
        for folder in (old, app / 'Viz markings'):
            folder.mkdir(parents=True)
        self.assertEqual(find_export(app, old).parent, project / '001_data')
        (old / 'Workspace/00 Viz/Data').mkdir(parents=True)
        (old / 'Workspace/00 Viz/Data/recording_flags.db').write_bytes(b'')
        self.assertEqual(find_support(app), old)
        (app / 'Viz markings/Review copies/one/Data').mkdir(parents=True)
        (app / 'Viz markings/Review copies/one/Data/recording_flags.db').write_bytes(b'')
        self.assertEqual(find_support(app), app / 'Viz markings')

    def test_waveforms_are_cut_from_the_recording_again(self):
        import numpy as np
        import sort_archive
        rng = np.random.default_rng(1)
        pieces = [{'x': np.arange(4000) / 20000., 'y': rng.normal(size=4000)}, {'x': 1 + np.arange(4000) / 20000., 'y': rng.normal(size=4000)}]
        runs, at = np.repeat([0, 1], 50).astype('int32'), np.tile(np.arange(50) * 70 + 30, 2)
        times = np.array([pieces[r]['x'][i] for r, i in zip(runs, at)])
        waves = np.array([pieces[r]['y'][i - 10:i + 21] for r, i in zip(runs, at)])
        def packed_sort(waveforms):
            payload = io.BytesIO()
            np.savez_compressed(payload, times=times, labels=(at % 3).astype('int32'), waveforms=waveforms,
                                features=sort_archive.features(waves), run_indices=runs, sample_indices=at)
            return payload.getvalue()
        channel = SimpleNamespace(key=tuple(json.loads(self.channel)))
        with patch('alpha_reader.recordings', return_value=([SimpleNamespace(channels=[channel])], [])), \
                patch('alpha_reader.read_channel', return_value=pieces):
            small = sort_archive.compact(packed_sort(waves), [self.path], self.channel, 20000., self.parameters)
            self.assertTrue(sort_archive.is_compact(small))
            before, after = sort_archive.load(packed_sort(waves)), sort_archive.load(
                sort_archive.restore(small, [self.path], self.channel, 20000.))
            for name in before:
                self.assertEqual(before[name].dtype, after[name].dtype, name)
                np.testing.assert_array_equal(before[name], after[name], name)
            changed = waves.copy()
            changed[7, 3] += 1e-9   # not what the recording holds, so the sort travels whole
            whole = packed_sort(changed)
            self.assertEqual(sort_archive.compact(whole, [self.path], self.channel, 20000., self.parameters), whole)

    def test_bad_raw_data_and_truncation_do_not_activate_or_keep_partial_imports(self):
        result = self.export()
        (self.other / self.relative).write_bytes(b'different bytes')
        with self.assertRaisesRegex(ValueError, 'differs'):
            import_review(result['path'], self.other, self.support)
        self.assertEqual(list((self.support / 'Review copies').iterdir()), [])
        target = self.directory / 'truncated.json'
        target.write_bytes(Path(result['path']).read_bytes()[:-30])
        with self.assertRaises((ValueError, json.JSONDecodeError)):
            import_review(target, self.root, self.support)
        self.assert_unchanged()

    def test_cancellation_and_unknown_data_preserve_originals(self):
        with self.assertRaises(InterruptedError):
            export_review(self.directory / 'cancelled.json', self.database, self.root,
                          {'UCSF_900': [self.path]}, version='3.6.0', build='83', data_dir=self.data,
                          cancelled=lambda: True)
        self.assertFalse((self.directory / 'cancelled.json').exists())
        self.assert_unchanged()
        with sqlite3.connect(self.database) as connection:
            connection.execute('CREATE TABLE future_annotations(value TEXT)')
        with self.assertRaisesRegex(ValueError, 'Unrecognized'):
            self.export()
        self.assertFalse((self.directory / 'good_channels.json').exists())

    def test_checksum_corruption_and_path_traversal_are_rejected(self):
        result = self.export()
        original = Path(result['path']).read_text()
        tampered = self.directory / 'tampered.json'
        tampered.write_text(original.replace('Neuron comment', 'Changed comment'))
        with self.assertRaisesRegex(ValueError, 'checksums'):
            import_review(tampered, self.root, self.support)
        from review_sharing import relative_path
        for path in ('../recording.plx', '/recording.plx', 'a/../../recording.plx', 'a\\recording.plx'):
            with self.assertRaises(ValueError):
                relative_path(path)
        self.assert_unchanged()

    def test_stale_sort_does_not_become_current_after_import(self):
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE spike_sorts SET source_signature='[]'")
        result = self.export()
        restored = import_review(result['path'], self.other, self.support)
        flags = RecordingFlags(self.other)
        flags.path = Path(restored['workspace']) / 'Data/recording_flags.db'
        try:
            view = self.view(self.other)
            self.assertIsNone(SpikeSortStore(flags).load(view, SimpleNamespace(
                key=tuple(json.loads(self.channel)), fs=20000.), SpanStore(flags).load(view)))
        finally:
            flags.close()

    def test_source_archive_contains_only_source_and_build_instructions(self):
        import zipfile
        with zipfile.ZipFile(io.BytesIO(source_archive())) as archive:
            names = archive.namelist()
            self.assertIn('Source code/App/review_sharing.py', names)
            self.assertIn('Source code/build.sh', names)
            self.assertFalse(any(n.endswith(('.db', '.plx', '.map', '.mpx', '.pyc')) for n in names))
            self.assertFalse(any('/.venv/' in n or '/build/' in n or '/.git/' in n for n in names))


if __name__ == '__main__':
    unittest.main()
