"""Overlay and Spectrum in EMG spans: what they draw, what they keep, and that no marking or recording changes."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('VIZ_SUPPORT', '/private/tmp/viz-tests-unused')
os.environ.setdefault('VIZ_RECORDINGS', '/private/tmp/viz-tests-unused-raw')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'App'))
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
import library_paths
from alpha_viewer import Viewer
from crop_data import CropReview, CropStore
from crop_ui import CropDialog
from emg_processing import process_emg
from recording_flags import RecordingFlags
from recording_spans import RecordingSpan, SpanStore
from review_sharing import trusted_database


def signal(channel, start, end, *_):
    """A 70 Hz tone around 1200, with a 5 Hz wave that grows at 5 s."""
    x = start + np.arange(int(np.ceil((end - start) * channel.fs))) / channel.fs
    x = x[x < end]
    return [dict(x=x, y=1200 + 80 * channel.key[1] * np.sin(2 * np.pi * 70 * x) + np.where(x < 5, 1., 3.) * np.sin(2 * np.pi * 5 * x))]


class EmgOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='viz-overlay-')
        self.addCleanup(folder.cleanup)
        root = Path(folder.name) / 'raw_UCSF'
        root.mkdir()
        workspace = Path(folder.name) / 'support/Workspace/00 Viz'
        for name, value in (('RECORDINGS', root), ('SUPPORT', workspace.parent.parent), ('WORKSPACE', workspace)):
            self.patch(patch.object(library_paths, name, value))
        self.flags = RecordingFlags(root)
        self.flags.path.parent.mkdir(parents=True)
        self.flags.connection = trusted_database(self.flags.path)
        self.channels = [SimpleNamespace(name=f'EMG {n}', key=(f'EMG {n}', n, 1000., 1., 1.), fs=1000.) for n in (1, 2)]
        self.views = []
        for name in ('one.map', 'two.plx'):
            path = root / 'UCSF_900/left_hemisphere' / name
            view = SimpleNamespace(label=name, duration=20., channels=self.channels,
                                   sources=[SimpleNamespace(path=path, size=0, mtime_ns=1, ctime_ns=1)])
            CropStore(self.flags).save(view, 'UCSF_900', CropReview(crop_basis='span',
                tremors={json.dumps(list(self.channels[0].key), separators=(',', ':')): [[1., 4., 'tremor']]}))
            self.views.append(view)
        self.reads = []

        def read(channel, start, end, *rest):
            self.reads.append((start, end))
            return signal(channel, start, end)
        for name, function in (('channel_options', lambda view, *_: view.channels), ('resolve_channels', lambda channels, *_: channels),
                               ('read_channel', read)):
            self.patch(patch(f'alpha_reader.{name}', side_effect=function))
        self.patch(patch('alpha_viewer.QTimer.singleShot'))
        self.viewer = Viewer(root)
        self.addCleanup(self.viewer.close)
        self.viewer.flags, self.viewer.patient, self.jobs = self.flags, 'UCSF_900', []

        def submit(key, work, done, pool=None):
            self.viewer.revisions[key] = self.viewer.revisions.get(key, 0) + 1
            self.jobs.append((key, self.viewer.revisions[key], work, done))
        self.patch(patch.object(self.viewer, 'submit', side_effect=submit))
        self.patch(patch.object(self.viewer, 'show_crop_recording', return_value=True))
        self.dialog = self.open()
        self.choice = self.viewer.emg_overlay
        self.choice['band'] = (1., 200.)

    def patch(self, context):
        context.start()
        self.addCleanup(context.stop)

    def open(self):
        dialog = CropDialog(self.viewer, self.views)
        self.viewer.crop_dialog = dialog
        self.finish('crop_emg')
        return dialog

    def finish(self, key):
        """Run the newest job of this kind, as the background threads would."""
        job = next(job for job in reversed(self.jobs) if job[0] == key and job[1] == self.viewer.revisions[key])
        self.jobs.remove(job)
        job[3](job[2]())

    def overlay(self, **choice):
        self.choice.update(choice)
        self.dialog.modes['filtered'][2].click()
        self.dialog.show_overlay()
        self.finish('emg_overlay')
        return list(self.dialog.emg_panels.values())

    def show(self, **on):
        for name, value in on.items():
            self.dialog.overlay_bar.checks[name].setChecked(value)

    def saved(self):
        return self.flags.connect().execute('SELECT * FROM crop_reviews ORDER BY recording_id').fetchall()

    def test_stages_cover_every_channel_and_leave_recording_view_and_marks_alone(self):
        before = self.saved()
        panels = list(self.dialog.emg_panels.values())
        raw = [panel.raw[0]['y'].copy() for panel in panels]
        panels[0].plot.setXRange(3, 7, padding=0)
        self.overlay()
        for number, panel in enumerate(panels, 1):
            self.assertEqual([curve.stage for curve in panel.overlays], ['bandpass', 'envelope', 'rms'])
            np.testing.assert_array_equal(panel.raw[0]['y'], raw[number - 1])
            np.testing.assert_allclose(panel.curves[0].getOriginalDataset()[1], raw[number - 1] - raw[number - 1].mean())
            np.testing.assert_allclose(panel.box.viewRange()[0], [3, 7])
            x, y = panel.overlays[2].getOriginalDataset()
            self.assertAlmostEqual(float(y[(x > 6) & (x < 14)].mean()), 80 * number, delta=1)
        self.dialog.modes['filtered'][0].click()
        for panel, values in zip(panels, raw):
            self.assertEqual(panel.overlays, [])
            np.testing.assert_array_equal(panel.curves[0].getOriginalDataset()[1], values)
        self.assertEqual(self.saved(), before)

    def test_choosing_traces_needs_no_calculation_and_stays_for_the_next_recording(self):
        panels = self.overlay()
        self.show(raw=False, bandpass=False, envelope=False)
        self.assertEqual(self.jobs, [])
        self.assertTrue(all(not panel.curves and [curve.stage for curve in panel.overlays] == ['rms'] for panel in panels))
        self.dialog.recordings.setCurrentRow(1)
        self.finish('crop_emg')
        self.finish('emg_overlay')
        self.assertTrue(all([curve.stage for curve in panel.overlays] == ['rms'] for panel in self.dialog.emg_panels.values()))
        again = CropDialog(self.viewer, self.views)
        self.assertFalse(again.overlay_bar.checks['raw'].isChecked())
        self.assertTrue(again.overlaying())
        again.reject()

    def test_unusable_settings_keep_the_raw_trace_and_say_why(self):
        panels = self.overlay(band=(1., 500.))
        self.assertTrue(all(panel.curves and not panel.overlays and 'below 500 Hz' in panel.load_status.text() for panel in panels))
        self.choice['band'] = (200., 100.)
        self.dialog.show_overlay()
        self.assertEqual(self.jobs, [])
        self.assertIn('low cutoff < high cutoff', self.dialog.message.text())
        self.assertTrue(all(panel.curves and not panel.overlays for panel in panels))

    def test_a_result_for_older_settings_is_dropped(self):
        self.dialog.modes['filtered'][2].click()
        old = self.jobs.pop()
        result = old[2]()
        self.choice['band'] = (20., 200.)
        self.dialog.show_overlay()
        old[3](result)
        self.assertTrue(all(panel.stages is None for panel in self.dialog.emg_panels.values()))
        self.finish('emg_overlay')
        self.assertTrue(all(panel.stages[0] == (20., 200., 100., None) and panel.overlays for panel in self.dialog.emg_panels.values()))

    def test_power_uses_the_whole_recording_and_follows_the_time_axis(self):
        SpanStore(self.flags).save(self.views[0], RecordingSpan(1, 4))
        self.dialog.select_recording(0)
        self.finish('crop_emg')
        self.show(power=True)
        self.reads.clear()
        panel = self.overlay()[0]
        self.assertEqual(self.reads, [(0., 20.)] * 2)
        full, _ = process_emg(signal(self.channels[0], 0, 20), 1000., 1., 200., 100., include_power=True)
        inside = (full[0]['x'] >= 1) & (full[0]['x'] < 4)
        np.testing.assert_allclose(panel.power.curves[0].getOriginalDataset()[1], full[0]['power'][inside])
        panel.plot.setXRange(1.5, 3.5, padding=0)
        np.testing.assert_allclose(panel.power.box.viewRange()[0], [1.5, 3.5])
        self.assertTrue(panel.plot.getAxis('right').isVisible() and self.dialog.neuron.plot.getAxis('right').isVisible())
        self.assertEqual(panel.box.geometry().width(), self.dialog.emg_panels[list(self.dialog.emg_panels)[1]].box.geometry().width())
        self.show(power=False)
        self.assertEqual(self.jobs, [])
        self.assertFalse(panel.plot.getAxis('right').isVisible() or panel.power.box.isVisible() or self.dialog.neuron.plot.getAxis('right').isVisible())

    def test_power_leaves_out_the_first_and_last_half_second_and_bad_limits_only_hide_power(self):
        self.show(power=True)
        panel = self.overlay(power=(3., 8.))[0]
        x, y = panel.power.curves[0].getOriginalDataset()
        self.assertTrue(x[0] >= .5 and x[-1] <= 19.5 and np.isfinite(y).all())
        self.choice['power'] = (20., 8.)
        self.dialog.show_overlay()
        self.assertIn('0 ≤ low < high', self.dialog.message.text())
        self.assertEqual(len(panel.overlays), 3)
        self.assertFalse(panel.power.box.isVisible())
        self.overlay(power=(1., 600.))
        self.assertEqual(len(panel.overlays), 3)
        self.assertIn('at most 500 Hz', panel.load_status.text())
        self.overlay(power=(1., 10.))
        self.assertTrue(panel.power.curves and panel.power.box.isVisible() and not self.dialog.message.text())

    def pick(self, start, end, panel=0):
        list(self.dialog.emg_panels.values())[panel].drag(start, end, True)

    def test_spectra_add_up_across_recordings_and_patients_and_keep_marks(self):
        before = self.saved()
        self.dialog.spectrum_button.click()
        panel, spectra = list(self.dialog.emg_panels.values())[0], self.viewer.emg_spectra
        panel.drag(1., 4., False)
        self.assertIsNotNone(panel.picked)
        self.pick(1., 4.)
        self.assertIsNone(panel.picked)
        self.pick(8., 5., 1)
        self.dialog.recordings.setCurrentRow(1)
        self.finish('crop_emg')
        self.choice['band'] = (20., 200.)
        self.pick(2., 6.)
        for _ in range(3):
            self.finish('emg_psd')
        self.assertEqual([entry['settings'] for entry in spectra.entries.values()], [(1., 200., 100.)] * 2 + [(20., 200., 100.)])
        self.assertEqual([(entry['start'], entry['end']) for entry in spectra.entries.values()], [(1., 4.), (5., 8.), (2., 6.)])
        self.assertIn('one', spectra.entries[1]['label'])
        self.assertIn('two', spectra.entries[3]['label'])
        self.assertEqual(len(spectra.plot.listDataItems()), 6)
        self.dialog.release_spectra()
        self.dialog.reject()
        self.dialog = self.open()
        self.assertIs(self.viewer.emg_spectra, spectra)
        self.assertGreaterEqual(self.dialog.emg_split.indexOf(spectra), 0)
        self.assertEqual(len(spectra.entries), 3)
        self.assertEqual(self.saved(), before)

    def test_unlocking_gives_the_drag_back_to_the_spans(self):
        self.dialog.spectrum_button.click()
        panels = list(self.dialog.emg_panels.values())
        self.assertTrue(all(panel.box.selecting and not panel.box.editing for panel in panels))
        self.dialog.set_locked(False)
        self.assertTrue(all(panel.box.editing and not panel.box.selecting for panel in panels))
        self.pick(10., 12.)
        self.assertEqual(self.viewer.emg_spectra.entries, {})
        self.assertIn([10., 12., 'voluntary'], CropStore(self.flags).load(self.views[0]).tremors[panels[0].key])

    def test_removed_and_closed_spectra_do_not_come_back(self):
        self.dialog.spectrum_button.click()
        spectra = self.viewer.emg_spectra
        self.pick(1., 4.)
        self.pick(5., 8.)
        waiting = next(job for job in self.jobs if job[0] == 'emg_psd')
        result = waiting[2]()
        active = spectra.active
        self.dialog.spectrum_button.click()
        self.assertTrue(active['cancelled'] and not spectra.entries and not spectra.queue and spectra.list.count() == 0 and spectra.isHidden())
        waiting[3](result)
        self.assertEqual((spectra.entries, spectra.plot.listDataItems()), ({}, []))
        self.jobs.remove(waiting)
        self.dialog.spectrum_button.click()
        self.pick(8., 11.)
        self.pick(2., 6.)
        self.finish('emg_psd')
        self.finish('emg_psd')
        self.assertEqual(list(spectra.entries), [3, 4])
        spectra.stage_checks['raw'].setChecked(False)
        self.assertEqual(len(spectra.plot.listDataItems()), 2)
        spectra.db.setChecked(False)
        np.testing.assert_array_equal(spectra.plot.listDataItems()[0].getOriginalDataset()[1], spectra.entries[3]['result']['powers']['bandpass'])
        spectra.entries[3]['item'].setCheckState(Qt.Unchecked)
        self.assertEqual(len(spectra.plot.listDataItems()), 1)
        spectra.remove_entries({4})
        self.assertEqual((list(spectra.entries), spectra.plot.listDataItems()), ([3], []))

    def test_a_filter_that_does_not_fit_keeps_the_raw_spectrum(self):
        self.choice['band'] = (1., 500.)
        self.dialog.spectrum_button.click()
        self.pick(1., 5.)
        self.finish('emg_psd')
        entry = self.viewer.emg_spectra.entries[1]
        self.assertEqual(set(entry['result']['powers']), {'raw'})
        self.assertIn('below 500 Hz', self.viewer.emg_spectra.details.text())


if __name__ == '__main__':
    unittest.main()
