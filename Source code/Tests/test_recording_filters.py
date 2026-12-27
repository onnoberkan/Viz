"""Exercise the movement view against saved markings and the real sidebar."""

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('VIZ_SUPPORT', '/private/tmp/viz-filter-unused')
os.environ.setdefault('VIZ_RECORDINGS', '/private/tmp/viz-filter-unused-raw')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'App'))

from PySide6.QtWidgets import QApplication
import library_paths
from alpha_viewer import Viewer
from crop_data import CropReview, CropStore, SPAN_TYPES, clipped_intervals, normalize_span_types
from clinical_data import summary
from crop_ui import EmgPanel
from recording_flags import RecordingFlags
from recording_spans import RecordingSpan
from review_sharing import trusted_database


class RecordingFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='viz-movement-filter-')
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.root = self.folder / 'raw_UCSF'
        self.root.mkdir()
        self.workspace = self.folder / 'support/Workspace/00 Viz'
        for name, value in (('RECORDINGS', self.root), ('SUPPORT', self.folder / 'support'),
                            ('WORKSPACE', self.workspace)):
            context = patch.object(library_paths, name, value)
            context.start()
            self.addCleanup(context.stop)
        self.flags = RecordingFlags(self.root)
        self.flags.path.parent.mkdir(parents=True)
        self.connection = trusted_database(self.flags.path)
        self.flags.connection = self.connection
        self.catalog = {'UCSF_001': [], 'UCSF_002': []}
        self.keys = {}
        # Good, explicitly not-good, and never rated recordings must all appear.
        for number, (patient, suffix, good, tremors) in enumerate((
            ('UCSF_001', '.map', 1, {'EMG1': [[1, 2]]}),
            ('UCSF_001', '.mpx', 0, {'EMG1': [], 'EMG2': [[100, 110]]}),
            ('UCSF_002', '.plx', None, {'EMG1': [[3, 4]]}),
            ('UCSF_002', '.plx', 1, {}),
            ('UCSF_002', '.map', 0, {'EMG1': []}),
        ), 1):
            path = self.root / patient / 'left_hemisphere' / f'neuron_{number}{suffix}'
            self.catalog[patient].append(path)
            key, sources = self.flags.paths_identity([path])
            self.keys[number] = key
            if good is not None:
                self.connection.execute('INSERT INTO recording_flags VALUES (?,?,?,?,?,?)',
                                        (key, patient, path.stem, sources, good, 'saved'))
            self.connection.execute('''INSERT INTO crop_reviews
                (recording_id,source_files,patient,tremors,crop_start,crop_end,crop_basis)
                VALUES (?,?,?,?,?,?,?)''', (key, sources, patient, json.dumps(tremors), 1, 5, 'span'))
        self.connection.commit()
        with patch('alpha_viewer.QTimer.singleShot'):
            self.viewer = Viewer(self.root)
        self.viewer.flags = self.flags
        self.viewer.list_patients(self.catalog)
        self.addCleanup(self.viewer.close)

    def visible_keys(self):
        return {self.flags.paths_identity([path])[0]
                for patient in self.catalog for path in self.viewer.patient_files(patient)}

    def test_movement_includes_both_quality_states_and_unrated_with_file_filters(self):
        self.viewer.only_good.setChecked(True)
        self.assertEqual(self.visible_keys(), {self.keys[1], self.keys[4]})
        self.viewer.show_movement.setChecked(True)
        self.assertFalse(self.viewer.only_good.isChecked())
        self.assertFalse(self.viewer.only_bad.isChecked())
        self.assertEqual(self.visible_keys(), {self.keys[1], self.keys[2], self.keys[3]})
        self.assertEqual(self.viewer.tree.topLevelItemCount(), 2)
        self.viewer.type_boxes['.plx'].setChecked(False)
        self.assertEqual(self.visible_keys(), {self.keys[1], self.keys[2]})
        self.assertEqual(self.viewer.tree.topLevelItemCount(), 1)
        self.viewer.type_boxes['.plx'].setChecked(True)
        self.viewer.only_bad.setChecked(True)
        self.assertFalse(self.viewer.show_movement.isChecked())
        self.assertEqual(self.visible_keys(), {self.keys[2], self.keys[3], self.keys[5]})
        self.viewer.only_bad.setChecked(False)
        self.assertEqual(len(self.visible_keys()), 5)

    def test_refresh_follows_tremor_edits_and_filtering_never_rewrites_marks(self):
        before = self.connection.total_changes
        self.viewer.show_movement.setChecked(True)
        self.viewer.show_movement.setChecked(False)
        self.viewer.show_movement.setChecked(True)
        self.assertEqual(self.connection.total_changes, before)
        self.connection.execute("UPDATE crop_reviews SET tremors='{}' WHERE recording_id=?", (self.keys[2],))
        self.connection.commit()
        self.viewer.list_patients(self.catalog)
        self.assertEqual(self.visible_keys(), {self.keys[1], self.keys[3]})
        self.connection.execute("UPDATE crop_reviews SET tremors='{}'")
        self.connection.commit()
        self.viewer.list_patients(self.catalog)
        self.assertEqual(self.viewer.tree.topLevelItemCount(), 0)
        self.assertIn('No movement recordings', self.viewer.note.text())


    def test_rest_is_not_movement(self):
        marks = {'EMG1': [[1, 2, 'rest']], 'EMG2': [[0, 5, 'rest']]}
        self.connection.execute('UPDATE crop_reviews SET tremors=?', (json.dumps(marks),))
        self.assertEqual(self.flags.movement_recordings(), {})
        marks['EMG2'].append([5, 6, 'voluntary'])
        self.connection.execute('UPDATE crop_reviews SET tremors=? WHERE recording_id=?', (json.dumps(marks), self.keys[5]))
        self.assertEqual(set(self.flags.movement_recordings()), {self.keys[5]})

    def test_typed_spans_stay_typed_and_never_overlap(self):
        review = CropReview(tremors={})
        dialog = SimpleNamespace(review=review, view=SimpleNamespace(duration=100.), message=Mock(), save=lambda: True, locked=True, kind='voluntary',
                                 selected=None, history=[], select_span=lambda _: None, match_range=lambda *_: None,
                                 store=SimpleNamespace(effective_crop=lambda *_: RecordingSpan(0., 100.)))
        channel = SimpleNamespace(name='EMG 1', key=('EMG 1', 1, 1000., 1., 0))
        key = json.dumps(list(channel.key), ensure_ascii=False, separators=(',', ':'))
        with patch('crop_ui.channel_identity', return_value=key):
            review.tremors[key] = start = [[0., 30., 'rest'], [30., 100., 'tremor']]
            panel = EmgPanel(dialog, channel)
            for locked in (True, False):
                dialog.locked = locked
                panel.refresh()
                self.assertEqual(panel.box.editing, not locked)
                # The outer edges stay put; the shared one moves only while unlocked.
                self.assertEqual([sorted(line.movable for line in r.lines) for r in panel.regions], [[False, not locked]] * 2)
            panel.drag(40., 50., False)
            self.assertEqual(review.tremors[key], start)
            panel.drag(60., 40., True)
            self.assertEqual(review.tremors[key], [[0., 30., 'rest'], [30., 40., 'tremor'],
                                                   [40., 60., 'voluntary'], [60., 100., 'tremor']])
            panel.refresh()
            panel.mark(55., 70., 'voluntary')
            self.assertEqual(review.tremors[key][2:], [[40., 70., 'voluntary'], [70., 100., 'tremor']])
            panel.mark(80., 90., 'erase')
            self.assertEqual(review.tremors[key][3:], [[70., 80., 'tremor'], [90., 100., 'tremor']])
            panel.refresh()
            next(r for r in panel.regions if r.kind == 'rest').setRegion((0., 20.))
            self.assertEqual(review.tremors[key][:2], [[0., 20., 'rest'], [20., 40., 'tremor']])
            panel.refresh()
            # A movement span of the chosen type moves when dragged, and its neighbors close up behind it.
            panel.drag(50., 45., True)
            self.assertEqual(review.tremors[key][1:4], [[20., 35., 'tremor'], [35., 65., 'voluntary'], [65., 80., 'tremor']])
            panel.refresh()
            panel.drag(50., 25., True)
            self.assertEqual(review.tremors[key][:3], [[0., 10., 'rest'], [10., 40., 'voluntary'], [40., 80., 'tremor']])
            self.assertEqual(len(dialog.history), 6)
            while dialog.history:
                dialog.history[-1][0].restore(dialog.history.pop()[1])
            self.assertEqual(review.tremors[key], start)
            # Rest is under everything: a removed span goes back to it, and only Erase leaves a gap.
            review.tremors[key] = [[0., 100., 'rest']]
            panel = EmgPanel(dialog, channel)
            for start, end, kind in ((40., 50., 'voluntary'), (50., 60., 'tremor')):
                panel.mark(start, end, kind)
                panel.refresh()
            panel.remove(next(r for r in panel.regions if r.kind == 'voluntary'))
            self.assertEqual(review.tremors[key], [[0., 50., 'rest'], [50., 60., 'tremor'], [60., 100., 'rest']])
            panel.refresh()
            panel.remove(next(r for r in panel.regions if r.kind == 'tremor'))
            self.assertEqual(review.tremors[key], [[0., 100., 'rest']])
            panel.mark(40., 50., 'erase')
            self.assertEqual(review.tremors[key], [[0., 40., 'rest'], [50., 100., 'rest']])
            review.tremors[key] = []
            panel = EmgPanel(dialog, channel)
            panel.mark(40., 50., 'tremor')
            self.assertEqual(review.tremors[key], [[0., 40., 'rest'], [40., 50., 'tremor'], [50., 100., 'rest']])
            review.tremors[key] = [[1., 2.]]
            panel = EmgPanel(dialog, channel)
            panel.save_regions()
            self.assertEqual(review.tremors[key], [[1., 2.]])
        self.assertEqual(clipped_intervals([[0, 4, 'rest'], [4, 9, 'tremor'], [1, 5]], RecordingSpan(2., 6.)),
                         [[2., 4., 'rest'], [4., 6., 'tremor'], [2., 5.]])

    def test_sustained_spans_become_voluntary_movement(self):
        self.assertEqual(list(SPAN_TYPES), ['rest', 'tremor', 'voluntary'])
        self.assertEqual(set(EmgPanel.COLORS), {'rest', 'tremor', 'voluntary', 'unclear', 'erase'})
        self.assertNotIn('unclear', SPAN_TYPES)  # shown by Auto, never saved
        saved = [[0, 30, 'rest'], [30, 40, 'sustained'], [40, 60, 'voluntary'], [60, 100, 'sustained']]
        self.assertEqual(normalize_span_types(saved), [[0, 30, 'rest'], [30, 100, 'voluntary']])
        self.assertEqual(saved[1], [30, 40, 'sustained'])
        # Spans touch within 1 ms. Gaps, other types and untyped spans stay separate.
        self.assertEqual(normalize_span_types([[0, 1, 'tremor'], [1.001, 2, 'tremor'], [2, 3, 'sustained'],
                                               [3.5, 4, 'sustained'], [4, 5, 'rest'], [6, 7], [7, 8]]),
                         [[0, 2, 'tremor'], [2, 3, 'voluntary'], [3.5, 4, 'voluntary'], [4, 5, 'rest'], [6, 7], [7, 8]])
        self.assertEqual(normalize_span_types([]), [])
        # The database read and the export both convert; saving refuses the retired type.
        first, second = (json.dumps([name, number, 1000., 1., 0]) for number, name in ((1, 'EMG1'), (2, 'EMG2')))
        marks = {first: saved, second: [[0, 100, 'sustained']]}
        self.connection.execute("UPDATE crop_reviews SET tremors=?,crop_start=NULL,crop_end=NULL,crop_basis='whole_recording' "
                                'WHERE recording_id=?', (json.dumps(marks), self.keys[1]))
        self.connection.commit()
        path = self.catalog['UCSF_001'][0]
        view = SimpleNamespace(sources=[SimpleNamespace(path=path)], duration=100., label=path.name)
        store = CropStore(self.flags)
        review = store.load(view)
        self.assertEqual(review.tremors, {first: [[0, 30, 'rest'], [30, 100, 'voluntary']], second: [[0, 100, 'voluntary']]})
        document = store.export_document({'UCSF_001': [path]}, range_overrides={self.keys[1]})
        entry = next(entry for entry in document['recordings'] if entry['recording_id'] == self.keys[1])
        self.assertEqual([[(span['start'], span['end'], span['type']) for span in channel['spans']] for channel in entry['emg_spans']],
                         [[(0, 30, 'rest'), (30, 100, 'voluntary')], [(0, 100, 'voluntary')]])
        self.assertEqual([segment['intervals_seconds'] for segment in entry['emg_tremor_segments']], [[[30, 100]], [[0, 100]]])
        self.assertNotIn('sustained', json.dumps(document))
        store.save(view, 'UCSF_001', review)
        self.assertNotIn('sustained', self.connection.execute('SELECT tremors FROM crop_reviews WHERE recording_id=?',
                                                              (self.keys[1],)).fetchone()[0])
        review.tremors[first] = saved
        with self.assertRaisesRegex(ValueError, 'Unknown EMG span type'):
            store.save(view, 'UCSF_001', review)

    def test_clinical_summary(self):
        record = dict(database_id='P1', diagnosis='PD', target=None, sex='F', age_at_surgery=60, disease_duration=None, scale='MDS-UPDRS',
                      exam='3 months before surgery', notes=None,
                      updrs3_off=dict(total=40, tremor=0, rigidity=10, bradykinesia=20, axial=10))
        rows = dict(summary(record))
        self.assertEqual((rows['Target'], rows['Sex'], rows['Disease duration']), ('Not recorded', 'Female', 'Not recorded'))
        self.assertEqual((rows['MDS-UPDRS-III OFF total'], rows['Tremor'], rows['Exam']), ('40', '0', '3 months before surgery'))
        record.update(scale=None, updrs3_off=dict.fromkeys(record['updrs3_off']))
        rows = dict(summary(record))
        self.assertEqual(rows['UPDRS-III OFF total'], 'Not recorded')
        self.assertNotIn('Tremor', rows)


if __name__ == '__main__':
    unittest.main()
