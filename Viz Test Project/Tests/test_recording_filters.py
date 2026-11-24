"""Exercise the movement view against saved markings and the real sidebar."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('VIZ_TEST_SUPPORT', '/private/tmp/viz-filter-unused')
os.environ.setdefault('VIZ_TEST_RECORDINGS', '/private/tmp/viz-filter-unused-raw')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Source'))

from PySide6.QtWidgets import QApplication
import library_paths
from alpha_viewer import Viewer
from recording_flags import RecordingFlags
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
        for name, value in (('TEST_RECORDINGS', self.root), ('TEST_SUPPORT', self.folder / 'support'),
                            ('TEST_WORKSPACE', self.workspace)):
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


if __name__ == '__main__':
    unittest.main()
