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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Source'))
# Importing the existing stores requires these local settings. Tests patch their
# values again for each fixture and never use a real annotation workspace.
os.environ.setdefault('VIZ_TEST_SUPPORT', '/private/tmp/viz-sharing-unused')
os.environ.setdefault('VIZ_TEST_RECORDINGS', '/private/tmp/viz-sharing-unused-raw')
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
        self.support = self.directory / 'Viz Test Support'
        self.data = self.support / 'Workspace/00 Viz/Data'
        self.data.mkdir(parents=True)
        self.database = self.data / 'recording_flags.db'
        self.relative = 'UCSF_160/right_hemisphere/neuron_5.plx'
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
        self.parameters = packed({'filtering': False,'runs':[{'start_seconds':0.,'sample_count':240000}]})
        connection = trusted_database(self.database)
        with connection:
            connection.execute('INSERT INTO recording_flags VALUES (?,?,?,?,?,?)',
                               (self.key, 'UCSF_160', 'neuron_5', self.sources, 0, 'saved'))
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
                               (self.key, self.sources, 'UCSF_160', self.channel, 2., 4., 3, 0, 3,
                                'selected_cluster', 'sort-revision', self.tremors, 3))
            connection.execute('INSERT INTO recording_flag_history VALUES (?,?,?,?,?,?,?,?)',
                               (9, self.key, 'UCSF_160', 'neuron_5', 1, 0, 'changed', 'manual'))
            connection.execute('INSERT INTO recording_flag_migrations VALUES (?,?)', ('rejected_units_not_good_v1', 'applied'))
            connection.execute('INSERT INTO patient_good_ecog VALUES (?,?,?)', ('UCSF_160', packed([['name', 'continuouschannel004']]), 'saved'))
            connection.execute('INSERT INTO patient_channels VALUES (?,?,?)', ('UCSF_160', '[]', 'saved'))
            connection.execute('INSERT INTO patient_channel_modes VALUES (?,?)', ('UCSF_160', 0))
            connection.execute('INSERT INTO patient_channel_labels VALUES (?,?,?,?)', ('UCSF_160', '["name","continuouschannel004"]', 'ECoG', 'saved'))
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
        self.patches = [patch.object(library_paths, 'TEST_SUPPORT', self.support),
                        patch.object(library_paths, 'TEST_WORKSPACE', self.support / 'Workspace/00 Viz'),
                        patch.object(library_paths, 'TEST_RECORDINGS', self.other)]
        for context in self.patches:
            context.start()
            self.addCleanup(context.stop)

    def export(self, version='3.6.0', build='83', version_metadata=None):
        with patch('crop_data.CropStore.export_document', return_value=json.loads(packed(self.summary))):
            return export_review(self.directory / 'good_channels.json', self.database, self.root,
                                 {'UCSF_160': [self.path]}, version=version, build=build, data_dir=self.data,
                                 version_metadata=version_metadata)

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
        self.assertEqual(document['recordings'][0]['recording_relative_path'], self.relative)
        restored = import_review(result['path'], self.other, self.support)
        database = Path(restored['workspace']) / 'Data/recording_flags.db'
        with sqlite3.connect(self.database) as before, sqlite3.connect(database) as after:
            self.assertEqual(document['format'], 'viz-test-good-channels-v5')
            self.assertNotIn('spike_sort_history', document['manifest']['tables'])
            self.assertEqual(after.execute('SELECT count(*) FROM spike_sort_history').fetchone()[0], 0)
            for table in database_layout(before):
                if table not in ('spike_sorts', 'spike_features', 'spike_sort_history', 'sqlite_sequence'):
                    old = before.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                    new = after.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                    self.assertEqual(old, new, table)
            import numpy as np
            with np.load(io.BytesIO(after.execute('SELECT events FROM spike_sorts').fetchone()[0])) as events:
                self.assertEqual(set(events.files), {'labels','run_indices','sample_indices'})
                np.testing.assert_array_equal(events['sample_indices'], [40000,60000,80000])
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
            samples = np.arange(240000)
            voltages = np.sin(samples / 20)
            pieces = [{'x': samples / channel.fs, 'y': voltages}]
            preview = SpikeSortStore(flags).load(view, channel, SpanStore(flags).load(view), preview=pieces)
            np.testing.assert_array_equal(preview.labels, saved.labels)
            np.testing.assert_array_equal(preview.waveforms[0], voltages[39990:40021])
            self.assertEqual(preview.features.shape, (3, 2))
            self.assertTrue(np.isfinite(preview.features).all())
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
        library_paths.select_workspace(library_paths.TEST_WORKSPACE)
        self.assertEqual(library_paths.database_path(self.other), self.database)
        self.assertEqual(self.original_hash, file_hash(self.database))

    def test_old_and_new_exports_are_both_kept(self):
        first = self.export()
        original = Path(first['path']).read_bytes()
        second = self.export()
        self.assertNotEqual(first['path'], second['path'])
        self.assertEqual(Path(first['path']).read_bytes(), original)
        self.assert_unchanged()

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
                          {'UCSF_160': [self.path]}, version='3.6.0', build='83', data_dir=self.data,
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

    def set_legacy_movements(self):
        self.emg_key=packed(['EMG',8,1000,1,1])
        self.legacy_intervals=[[0,1,'rest'],[1,2,'voluntary'],[2,4,'sustained'],[8,12,'sustained']]
        self.legacy_marks=packed({self.emg_key:self.legacy_intervals})
        with sqlite3.connect(self.database) as connection:
            connection.execute('UPDATE crop_reviews SET tremors=?',(self.legacy_marks,))
        self.original_hash=file_hash(self.database)

    def test_legacy_categories_load_as_voluntary_without_rewriting_database(self):
        from crop_data import CropStore,SPAN_TYPES,clipped_intervals
        from recording_spans import RecordingSpan
        self.set_legacy_movements();flags=RecordingFlags(self.root);flags.path=self.database
        try:
            review=CropStore(flags).load(self.view(self.root))
            expected=[[0,1,'rest'],[1,2,'voluntary'],[2,4,'voluntary'],[8,12,'voluntary']]
            self.assertEqual(review.tremors[self.emg_key],expected)
            self.assertEqual(set(SPAN_TYPES),{'rest','tremor','voluntary'})
            self.assertEqual(clipped_intervals(self.legacy_intervals,RecordingSpan(1,10)),
                             [[1.,2.,'voluntary'],[2.,4.,'voluntary'],[8.,10.,'voluntary']])
            self.assertEqual(self.legacy_intervals[2],[2,4,'sustained'])
            self.assertEqual(file_hash(self.database),self.original_hash)
            # Production export builds its summary on a disposable database snapshot.
            import shutil
            snapshot=self.directory/'summary-copy.db';shutil.copyfile(self.database,snapshot)
            summary_flags=RecordingFlags(self.root);summary_flags.path=snapshot
            self.addCleanup(summary_flags.close)
            # Summary export reads rows directly rather than using CropStore.load.
            summary_view=self.view(self.root);summary_view.sources[0].definitions={}
            with patch('crop_data.reader.recordings',return_value=([summary_view],[])), \
                 patch('crop_data.reader.channel_options',return_value=[]), \
                 patch('crop_data.reader.index_file',return_value=SimpleNamespace(definitions={})):
                document=CropStore(summary_flags).export_document({'UCSF_160':[self.path]})
            spans=document['recordings'][0]['emg_spans'][0]['spans']
            self.assertEqual(spans,[{'start':1.,'end':2.,'type':'voluntary'},
                                    {'start':2.,'end':4.,'type':'voluntary'},
                                    {'start':8.,'end':10.,'type':'voluntary'}])
        finally:flags.close()
        self.assert_unchanged()

    def test_new_export_merges_backup_labels_and_preserves_input_rows(self):
        self.set_legacy_movements();result=self.export(version='3.7.9',build='94')
        document=json.loads(Path(result['path']).read_text())
        columns=document['manifest']['tables']['crop_reviews']['columns']
        row=next(r['values'] for r in document['review_rows'] if r['table']=='crop_reviews')
        expected=[[0,1,'rest'],[1,2,'voluntary'],[2,4,'voluntary'],[8,12,'voluntary']]
        self.assertEqual(json.loads(row[columns.index('tremors')])[self.emg_key],expected)
        restored=import_review(result['path'],self.other,self.support)
        with sqlite3.connect(Path(restored['workspace'])/'Data/recording_flags.db') as connection:
            marks=json.loads(connection.execute('SELECT tremors FROM crop_reviews').fetchone()[0])
            self.assertEqual(marks[self.emg_key],expected)
            self.assertEqual(connection.execute('SELECT note FROM neuron_notes').fetchone()[0],self.comment)
            self.assertEqual(connection.execute('SELECT reviewed_at FROM unit_acceptance').fetchone()[0],'reviewed')
        self.assert_unchanged()

    def test_older_separate_category_json_imports_as_one_category_without_file_edits(self):
        from crop_data import CropStore
        self.set_legacy_movements()
        self.summary['recordings'][0]['emg_spans']=[{'channel':'EMG','channel_key':json.loads(self.emg_key),
            'spans':[{'start':a,'end':b,'type':kind} for a,b,kind in self.legacy_intervals]}]
        # Write a v4 fixture with the prior full event arrays, history, and EMG labels.
        share = json.loads(Path(self.export()['path']).read_text())
        share['format'] = 'viz-test-good-channels-v4'
        manifest = share['manifest']
        manifest['backup_format'] = 'viz-test-review-rows-v1'
        with sqlite3.connect(self.database) as db:
            layout = database_layout(db)
            manifest['tables'] = layout
            from review_sharing import encode_row
            rows = []
            for table in layout:
                rows.extend({'table':table,'values':encode_row(row)}
                            for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid'))
        share['review_checksums']['manifest'] = hashlib.sha256(packed(manifest).encode()).hexdigest()
        share['review_checksums']['tables'] = {
            table:hashlib.sha256(''.join(packed(row)+'\n' for row in rows if row['table']==table).encode()).hexdigest()
            for table in layout}
        old_path = self.directory / 'legacy-v4.json'
        old_path.write_text('{\n"format":'+packed(share['format'])+',\n"manifest":'+packed(manifest)
                            +',\n"review_rows":[\n'+'\n,'.join(map(packed,rows))+'\n],\n"review_checksums":'
                            +packed(share['review_checksums'])+',\n"recordings":'+packed(share['recordings'])+'\n}\n')
        old_hash=file_hash(old_path)
        restored=import_review(old_path,self.other,self.support)
        flags=RecordingFlags(self.other);flags.path=Path(restored['workspace'])/'Data/recording_flags.db'
        try:
            db = flags.connect()
            self.assertEqual(db.execute('SELECT events FROM spike_sorts').fetchone()[0], self.events)
            self.assertEqual(db.execute('SELECT id FROM spike_sort_history').fetchone()[0], 7)
            self.assertEqual(db.execute("SELECT seq FROM sqlite_sequence WHERE name='spike_sort_history'").fetchone()[0], 100)
            review=CropStore(flags).load(self.view(self.other))
            self.assertEqual([row[2] for row in review.tremors[self.emg_key]],['rest','voluntary','voluntary','voluntary'])
            self.assertEqual([row[:2] for row in review.tremors[self.emg_key]],[[0,1],[1,2],[2,4],[8,12]])
            self.assertEqual(NeuronNotes(flags).load(self.view(self.other)),self.comment)
        finally:flags.close()
        newer=self.export(version='3.7.9',build='94')
        self.assertNotEqual(newer['path'],str(old_path))
        self.assertEqual(file_hash(old_path),old_hash)
        self.assert_unchanged()

    def test_version_history_tracks_annotations_and_spike_changes_across_collaborators(self):
        from review_versions import add_version, compare_versions, list_versions, new_version, read_snapshot
        from review_versions_ui import HistoryDialog, changed_events, settings, workspace_parent
        from PySide6.QtWidgets import QApplication
        import numpy as np

        first = new_version('Reviewer One', None)
        older = Path(self.export(version_metadata=first)['path'])
        destination = self.directory / 'Good Channels Versions'
        copied = add_version(older, destination, progress=lambda _: None, cancelled=lambda: False)
        self.assertEqual(copied.read_bytes(), older.read_bytes())
        self.assertEqual(add_version(older, destination, progress=lambda _: None, cancelled=lambda: False), copied)
        self.assert_unchanged()
        moved = import_review(older, self.other, self.support)
        restored_database = Path(moved['workspace']) / 'Data/recording_flags.db'
        self.assertEqual(workspace_parent(restored_database, self.other), first['id'])
        second = new_version('Reviewer Two', first['id'])
        payload = io.BytesIO()
        np.savez_compressed(payload, labels=np.array([0, 1, 0], dtype=np.int32),
                            run_indices=np.zeros(3, dtype=np.int32), sample_indices=np.array([40000, 60000, 80000]))
        with sqlite3.connect(self.database) as db:
            db.execute('UPDATE spike_sorts SET events=?, selected_spike_count=2', (payload.getvalue(),))
            db.execute('UPDATE neuron_notes SET note=?', ('New notes from Reviewer Two',))
            db.execute('UPDATE crop_reviews SET tremors=?',
                       (packed({packed(['EMG', 8, 1000, 1, 1]): [[0, 2], [8, 11.5, 'voluntary']]}),))
            db.execute("UPDATE recording_flags SET updated_at='only timestamp changed'")
        newer = Path(self.export(version_metadata=second)['path'])
        new_copy = add_version(newer, destination, progress=lambda _: None, cancelled=lambda: False)
        self.assertEqual([v.author for v in list_versions(destination)], ['Reviewer Two', 'Reviewer One'])
        earlier, later = read_snapshot(copied), read_snapshot(new_copy)
        changes = compare_versions(earlier, later)
        self.assertEqual({change.category for change in changes}, {'EMG spans', 'Neuron notes', 'Spike sort'})
        emg = next(change for change in changes if change.category == 'EMG spans')
        self.assertIn('8–12 s', emg.before.value[-1])
        self.assertIn('8–11.5 s', emg.after.value[-1])
        sort = next(change for change in changes if change.category == 'Spike sort')
        left, right = changed_events(sort)
        self.assertIn('run 1, sample 60000   cluster 1', left)
        self.assertIn('run 1, sample 60000   cluster 2', right)
        self.assertEqual(compare_versions(earlier, read_snapshot(older)), [])

        app = QApplication.instance() or QApplication([])
        preferences = settings()
        preferences.setValue('folder', str(destination))
        preferences.sync()
        dialog = HistoryDialog(None, selected=new_copy)
        self.assertEqual(dialog.before.currentData(), first['id'])
        self.assertEqual(dialog.after.currentData(), second['id'])
        # Exercise the real Compare button and the matched Before/After panels.
        dialog.compare_button.click()
        self.assertEqual(len(dialog.changes), 3)
        dialog.search.setText('Neuron notes')
        self.assertIn(self.comment, dialog.panes[0].toPlainText())
        self.assertIn('New notes from Reviewer Two', dialog.panes[1].toPlainText())
        self.assertTrue(dialog.panes[1].extraSelections())
        self.assertFalse((self.support / 'active-review.txt').exists())
        dialog.close()

    def test_visual_comparison_preserves_each_version_on_matching_raw_data(self):
        import numpy as np
        from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
        from PySide6.QtWidgets import QApplication, QWidget
        import alpha_reader as reader
        from review_preview import prepare_pair
        from review_preview_ui import PreviewDialog
        from review_versions_ui import compare_paths, HistoryDialog
        from spectrum_ui import SpectrumDialog
        from spike_sort_ui import SortDialog

        older = Path(self.export()['path'])
        spike = reader.Channel('ContinuousChannel001', 20000, identity=tuple(json.loads(self.channel)))
        emg = reader.Channel('EMG', 1000, identity=('EMG', 8, 1000, 1, 1))
        ecog = reader.Channel('ContinuousChannel004', 1000, identity=('ContinuousChannel004', 4, 1000, 1, 1))
        payload = io.BytesIO()
        np.savez_compressed(payload, labels=np.array([0, 1, 1], dtype='int32'),
                            run_indices=np.zeros(3, dtype='int32'), sample_indices=np.array([40000, 60000, 80000]))
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE recording_flags SET good=1")
            db.execute("UPDATE crop_reviews SET tremors=?", (packed({packed(emg.key): [[1, 2, 'rest']]}),))
            db.execute("UPDATE patient_channel_labels SET label='Other'")
            db.execute("UPDATE spike_sorts SET events=?, selected_cluster=1, selected_spike_count=2", (payload.getvalue(),))
            db.execute("UPDATE unit_acceptance SET selected_cluster=1, decision='rejected', notes='second review'")
        newer = Path(self.export()['path'])
        database_hash = file_hash(self.database)
        raw = self.other / self.relative
        stat = raw.stat()
        raw_hash = file_hash(raw)
        source = SimpleNamespace(path=raw, size=stat.st_size, mtime_ns=stat.st_mtime_ns, ctime_ns=stat.st_ctime_ns)
        channels = [spike, emg, ecog]
        view = reader.Trajectory(raw.name, [source], channels, 12.)

        def read_channel(channel, start, end, *_):
            samples = np.arange(round(start * channel.fs), round(end * channel.fs))
            return [{'x': samples / channel.fs, 'y': samples % 101}]

        callbacks = dict(progress=lambda _: None, cancelled=lambda: False)
        left, right, changes = compare_paths(older, newer, **callbacks)
        by_category = {change.category: change for change in changes}
        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        parent.root, parent.view = self.other, view
        history = HistoryDialog(parent)
        history.previews = (left.preview, right.preview)
        dialogs = []
        def dispose_windows():
            for dialog in dialogs:
                dialog.reject()
            QThreadPool.globalInstance().waitForDone()
            parent.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.addCleanup(dispose_windows)

        def preview(category):
            change = by_category[category]
            history.changes = [change]
            history.show_tree()
            self.assertTrue(history.preview_button.isEnabled())
            pair = prepare_pair(self.other, history.previews, change, (), **callbacks)
            dialog = PreviewDialog(history, self.other, (left.version, right.version), change, pair)
            dialogs.append(dialog)
            return dialog

        with (patch.object(reader, 'recordings', return_value=([view], [])),
              patch.object(reader, 'channel_options', return_value=channels),
              patch.object(reader, 'resolve_channels', side_effect=lambda items, *args, **kwargs: items),
              patch.object(reader, 'read_channel', side_effect=read_channel),
              patch('channel_quality.qualities', return_value={})):
            for category in ('Recording quality', 'EMG spans'):
                dialog = preview(category)
                before, after = [pane.crop for pane in dialog.crop_panes]
                self.assertFalse(before.good_recording.isChecked())
                self.assertTrue(after.good_recording.isChecked())
                self.assertFalse(after.good_recording.isEnabled())
                self.assertTrue(after.lock_button.isHidden())
                intervals = [next(iter(pane.emg_panels.values())).regions for pane in (before, after)]
                self.assertEqual([len(regions) for regions in intervals], [2, 1])
                self.assertEqual(intervals[1][0].saved, (1, 2))
                self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
                app.processEvents()
                dialog.reject()

            dialog = preview('Channel label')
            spectra = [dialog.split.widget(i).findChild(SpectrumDialog) for i in range(2)]
            self.assertEqual([p.saved_roles[ecog.key] for p in spectra], ['ECoG', 'Other'])
            self.assertEqual([p.checked_keys() for p in spectra], [{ecog.key}, {ecog.key}])
            self.assertTrue(all(p.label_button.isHidden() for p in spectra))
            dialog.reject()

            dialog = preview('Spike sort')
            sorts = [dialog.split.widget(i).findChild(SortDialog) for i in range(2)]
            self.assertEqual([p.result.selected for p in sorts], [0, 1])
            np.testing.assert_array_equal(sorts[1].result.labels, [0, 1, 1])
            np.testing.assert_array_equal(sorts[1].result.times, [2., 3., 4.])
            self.assertEqual(sorts[1].review_notes.toPlainText(), 'second review')
            self.assertTrue(all(p.accept_button.isHidden() and p.review_notes.isReadOnly() for p in sorts))
            dialog.reject()

        self.assertEqual(file_hash(self.database), database_hash)
        self.assertEqual(file_hash(raw), raw_hash)
        self.assertFalse((self.support / 'active-review.txt').exists())

    def test_export_button_saves_versions_to_configured_folder_with_linked_parent(self):
        from PySide6.QtWidgets import QApplication, QWidget
        from sharing_ui import export_markings
        from review_versions import list_versions
        from review_versions_ui import settings

        app = QApplication.instance() or QApplication([])
        prefs = settings()
        folder = self.directory / 'Shared versions'
        prefs.setValue('folder', str(folder))
        prefs.setValue('author', 'Reviewer One')
        prefs.sync()
        parent = QWidget()
        flags = RecordingFlags(self.root)
        flags.path = self.database
        self.addCleanup(flags.close)
        viewer = SimpleNamespace(flags=flags, catalog_loaded=True, sort_dialog=None, feature_dialog=None,
                                 save_neuron_note=lambda: True, root=self.root, catalog={'UCSF_160': [self.path]})
        with patch('sharing_ui.QMessageBox.information'), \
             patch('sharing_ui.QMessageBox.warning', side_effect=lambda *args: self.fail(str(args[-1]))), \
             patch('crop_data.CropStore.export_document', side_effect=lambda *_, **__:json.loads(packed(self.summary))):
            export_markings(viewer, parent)
            export_markings(viewer, parent)
        later, earlier = list_versions(folder)
        self.assertEqual(later.parent_id, earlier.id)
        self.assertEqual(later.author, 'Reviewer One')
        self.assertNotEqual(later.path.name, earlier.path.name)
        self.assertTrue(later.path.is_file() and earlier.path.is_file())

    def test_source_archive_contains_only_source_and_build_instructions(self):
        import zipfile
        with zipfile.ZipFile(io.BytesIO(source_archive())) as archive:
            names = archive.namelist()
            self.assertIn('Viz Test Project/Source/review_sharing.py', names)
            self.assertIn('Viz Test Project/rebuild-viz-test.sh', names)
            self.assertFalse(any(n.endswith(('.db', '.plx', '.map', '.mpx', '.pyc')) for n in names))
            self.assertFalse(any('/.venv/' in n or '/build/' in n or '/.git/' in n for n in names))


if __name__ == '__main__':
    unittest.main()
