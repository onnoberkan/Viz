"""Crop navigation keeps one visible window and excludes MPX without changing its marks."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
os.environ.setdefault('VIZ_TEST_SUPPORT','/private/tmp/viz-navigation-unused')
os.environ.setdefault('VIZ_TEST_RECORDINGS','/private/tmp/viz-navigation-unused-raw')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Source'))
import numpy as np
from PySide6.QtCore import QObject,QEvent,Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication,QMessageBox
import library_paths
from alpha_viewer import Viewer
from crop_data import CropReview,CropStore
from neuron_notes import NeuronNotes
from recording_flags import RecordingFlags
from recording_spans import RecordingSpan, SpanStore
from review_sharing import trusted_database


class WindowEvents(QObject):
    def __init__(self):
        super().__init__();self.disruptions=[]
    def eventFilter(self,obj,event):
        if event.type() in (QEvent.Hide,QEvent.Close):self.disruptions.append(event.type())
        return False


class CropNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix='viz-crop-navigation-');self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)/'raw_UCSF';self.root.mkdir()
        workspace=Path(folder.name)/'support/Workspace/00 Viz'
        for name,value in (('TEST_RECORDINGS',self.root),('TEST_SUPPORT',workspace.parent.parent),('TEST_WORKSPACE',workspace)):
            context=patch.object(library_paths,name,value);context.start();self.addCleanup(context.stop)
        self.flags=RecordingFlags(self.root);self.flags.path.parent.mkdir(parents=True)
        self.flags.connection=trusted_database(self.flags.path)
        self.channel=SimpleNamespace(name='EMG 1',key=('EMG 1',1,1000.,1.,1.),fs=1000.)
        self.emg_key=json.dumps(list(self.channel.key),separators=(',',':'))
        self.catalog={};self.by_path={}
        for patient,filenames in (('UCSF_001',('one.map','skip.MPX','two.plx')),
                                  ('UCSF_002',('mpx-only.mpx',)),('UCSF_003',('last.PLX','skip.mpx')),
                                  ('UCSF_004',('hidden.map',))):
            self.catalog[patient]=[]
            for filename in filenames:
                path=self.root/patient/'left_hemisphere'/filename
                self.catalog[patient].append(path)
                view=SimpleNamespace(label=filename,sources=[SimpleNamespace(path=path,size=0,mtime_ns=1,ctime_ns=1)],duration=20.,channels=[self.channel])
                self.by_path[path]=view
                CropStore(self.flags).save(view,patient,CropReview(tremors={self.emg_key:[[1.,4.,'tremor']]}))
        self.mpx_before={self.flags.identity(view)[0]:CropStore(self.flags).load(view).tremors
                         for path,view in self.by_path.items() if path.suffix.lower()=='.mpx'}
        self.indexed=[]
        def index(paths,cache=None):
            self.indexed.extend(paths);return [self.by_path[path] for path in paths],[]
        for name,fn in (('alpha_viewer.reader.recordings',index),('crop_ui.reader.channel_options',lambda view,*_:view.channels),
                        ('crop_ui.reader.resolve_channels',lambda channels,*_:channels),
                        ('crop_ui.reader.read_channel',lambda channel,start,end,*_:[{'x':np.linspace(start,end,20),'y':np.zeros(20)}])):
            context=patch(name,side_effect=fn);context.start();self.addCleanup(context.stop)
        self.warnings=[];context=patch.object(QMessageBox,'warning',side_effect=lambda *args:self.warnings.append(args[1:]));context.start();self.addCleanup(context.stop)
        with patch('alpha_viewer.QTimer.singleShot'):self.viewer=Viewer(self.root)
        self.viewer.flags=self.flags;self.jobs=[]
        def schedule(key,fn,callback,pool=None):
            revision=self.viewer.revisions.get(key,0)+1;self.viewer.revisions[key]=revision;self.viewer.callbacks[key]=callback
            self.jobs.append((key,revision,fn,callback))
        context=patch.object(self.viewer,'submit',side_effect=schedule);context.start();self.addCleanup(context.stop)
        # Main waveform loading is separate; retain real clearing and note saving while testing the real navigation controllers.
        def select(view):
            if not self.viewer.clear():return
            self.viewer.view=view;self.viewer.load_neuron_note();self.viewer.ready=True
        context=patch.object(self.viewer,'select_view',side_effect=select);context.start();self.addCleanup(context.stop)
        original_filter=self.viewer.filter
        def filtered():
            original_filter()
            for index in range(self.viewer.tree.topLevelItemCount()):
                item=self.viewer.tree.topLevelItem(index)
                if item.data(0,Qt.UserRole)==('patient','UCSF_004'):item.setHidden(True)
        context=patch.object(self.viewer,'filter',side_effect=filtered);context.start();self.addCleanup(context.stop)
        self.viewer.list_patients(self.catalog)
        self.viewer.open_patient('UCSF_001');self.complete('library')
        self.viewer.open_crop_data();self.dialog=self.viewer.crop_dialog;self.complete('crop_emg')
        self.app.processEvents()
        self.events=WindowEvents();self.dialog.installEventFilter(self.events);self.finished=QSignalSpy(self.dialog.finished)
        self.geometry=self.dialog.geometry();self.indexed=[]
        self.addCleanup(self.viewer.close)

    def complete(self,key):
        job=next(job for job in reversed(self.jobs) if job[0]==key and job[1]==self.viewer.revisions.get(key))
        self.jobs.remove(job);kind,revision,fn,_=job
        self.viewer.done(kind,revision,fn(),None)

    def assert_stable(self):
        self.app.processEvents()
        self.assertIs(self.viewer.crop_dialog,self.dialog)
        self.assertTrue(self.dialog.isVisible());self.assertEqual(self.dialog.geometry(),self.geometry)
        self.assertEqual(self.finished.count(),0);self.assertEqual(self.events.disruptions,[])
        self.assertEqual(self.warnings,[])
        self.assertFalse(any(path.suffix.lower()=='.mpx' for path in self.indexed))

    def test_not_good_label_is_red_and_follows_both_rating_controls(self):
        d=self.dialog;self.assertFalse(d.good_saved)
        self.assertFalse(d.recording_status.isHidden())
        self.assertIn('Not a good recording',d.recording_status.text())
        self.assertIn('#C62828',d.recording_status.styleSheet())
        d.good_recording.setChecked(True)
        self.assertTrue(self.flags.is_good(d.view));self.assertTrue(d.recording_status.isHidden())
        self.assertTrue(self.viewer.good_recording.isChecked())
        self.viewer.toggle_rating_lock();self.viewer.good_recording.setChecked(False)
        self.assertFalse(d.recording_status.isHidden());self.assertFalse(d.good_recording.isChecked())
        self.viewer.toggle_rating_lock();self.viewer.good_recording.setChecked(True)
        self.assertTrue(d.recording_status.isHidden());self.assertTrue(d.good_recording.isChecked())
        d.next_recording();self.complete('crop_emg')
        self.assertFalse(d.recording_status.isHidden())
        d.select_recording(0);self.complete('crop_emg')
        self.assertTrue(d.recording_status.isHidden());self.assert_stable()

    def test_short_span_clears_good_and_updates_open_windows(self):
        from recording_spans import RecordingSpan
        d=self.dialog;d.good_recording.setChecked(True)
        original=CropStore(self.flags).load(d.view).tremors
        editor=self.viewer.span_editor;editor.bind(self.flags,d.view)
        editor.toggle_lock();editor.span=RecordingSpan(2.,11.999);editor.save()
        self.assertFalse(self.flags.is_good(d.view));self.assertFalse(self.viewer.good_recording.isChecked())
        self.assertFalse(d.good_recording.isChecked());self.assertFalse(d.recording_status.isHidden())
        self.assertTrue(d.good_filter_changed)
        self.assertEqual(CropStore(self.flags).load(d.view).tremors,original)
        d.good_recording.setChecked(True)
        self.assertFalse(d.good_recording.isChecked());self.assertFalse(self.viewer.good_recording.isChecked())
        self.assertIn('below 10.0 s',d.message.text())
        self.viewer.toggle_rating_lock();self.viewer.good_recording.setChecked(True)
        self.assertFalse(self.viewer.good_recording.isChecked());self.assertFalse(d.recording_status.isHidden())
        editor.span=RecordingSpan(2.,12.);editor.save()
        d.good_recording.setChecked(True)
        self.assertTrue(self.flags.is_good(d.view));self.assertTrue(d.recording_status.isHidden())
        self.assert_stable()

    def test_legacy_sustained_spans_share_voluntary_display_and_palette(self):
        intervals=[[1.,3.,'voluntary'],[5.,8.,'sustained']]
        with self.flags.connect() as connection:
            connection.execute('UPDATE crop_reviews SET tremors=? WHERE recording_id=?',
                (json.dumps({self.emg_key:intervals}),self.flags.identity(self.dialog.view)[0]))
        changes=self.flags.connect().total_changes
        self.dialog.select_recording(0);self.complete('crop_emg')
        panel=next(iter(self.dialog.emg_panels.values()))
        self.assertNotIn('sustained',self.dialog.kinds)
        self.assertEqual([r.kind for r in panel.regions],['voluntary','voluntary'])
        self.assertEqual([list(r.getRegion()) for r in panel.regions],[[1.,3.],[5.,8.]])
        self.assertIn('Voluntary movement 5 s',panel.title.text())
        self.assertNotIn('Sustained',panel.title.text())
        self.assertEqual(self.flags.connect().total_changes,changes)
        self.assertEqual(json.loads(self.flags.connect().execute('SELECT tremors FROM crop_reviews WHERE recording_id=?',
            (self.flags.identity(self.dialog.view)[0],)).fetchone()[0])[self.emg_key],intervals)

    def test_next_recording_keeps_window_and_marks_across_patients(self):
        self.assertEqual([view.label for view in self.dialog.views],['one.map','two.plx'])
        panel=next(iter(self.dialog.emg_panels.values()))
        self.dialog.set_locked(False);panel.mark(6.,8.,'voluntary')
        original=self.dialog.view;saved=CropStore(self.flags).load(original).tremors
        self.viewer.notes_edit.setPlainText('A note saved during navigation')
        self.dialog.next_recording_button.click()
        old_callback=next(job[3] for job in reversed(self.jobs) if job[0]=='crop_emg')
        self.complete('crop_emg')
        self.assertEqual(self.dialog.view.label,'two.plx');self.assertTrue(self.dialog.locked)
        self.assertEqual(NeuronNotes(self.flags).load(original),'A note saved during navigation')
        self.assertEqual(CropStore(self.flags).load(original).tremors,saved)
        self.assert_stable()
        old_revision=self.viewer.revisions['crop_emg']
        self.dialog.next_recording_button.click()
        self.assertEqual(self.dialog.pending_patient,'UCSF_003')
        self.viewer.done('crop_emg',old_revision,None,'Cancelled previous recording')
        self.assertIn('Loading UCSF_003',self.dialog.message.text())
        self.assertFalse(self.dialog.next_recording_button.isEnabled());self.assertFalse(self.dialog.next_patient_button.isEnabled())
        queued=len(self.jobs);self.dialog.next_recording();self.dialog.next_patient();self.assertEqual(len(self.jobs),queued)
        self.assert_stable()
        self.complete('library');self.complete('crop_emg');old_callback([([],None)])
        self.assertEqual(self.dialog.patient,'UCSF_003');self.assertEqual(self.dialog.view.label,'last.PLX')
        self.assertNotIn('Loading UCSF_003',self.dialog.message.text())
        self.assertFalse(self.dialog.next_recording_button.isEnabled());self.assertFalse(self.dialog.next_patient_button.isEnabled())
        self.assert_stable()
        for identity,marks in self.mpx_before.items():
            value=self.flags.connect().execute('SELECT tremors FROM crop_reviews WHERE recording_id=?',(identity,)).fetchone()[0]
            self.assertEqual(json.loads(value),marks)

    def test_next_recording_skips_short_span_and_admits_exactly_ten_seconds(self):
        dialog = self.dialog
        skipped = dialog.views[1]
        later = next(view for view in self.by_path.values() if view.label == 'last.PLX')
        # The skipped recording is long overall and remains available in the list.
        SpanStore(self.flags).save(skipped, RecordingSpan(2., 11.999))
        SpanStore(self.flags).save(later, RecordingSpan(3., 13.))
        dialog.next_recording_button.click()
        self.complete('library')
        self.complete('crop_emg')
        self.assertIs(self.viewer.view, later)
        self.assertIs(dialog.view, later)
        self.assert_stable()

    def test_next_patient_skips_short_recordings_and_entire_patients(self):
        dialog = self.dialog
        short = next(view for view in self.by_path.values() if view.label == 'last.PLX')
        short.duration = 9.999  # No saved span, so the full duration determines eligibility.
        later_path = next(path for path in self.by_path if path.name == 'hidden.map')
        target = self.by_path[later_path]
        self.catalog['UCSF_005'] = [later_path]
        self.viewer.list_patients(self.catalog)
        self.viewer.open_patient('UCSF_001')
        self.complete('library')
        self.complete('crop_emg')
        current = dialog.view
        dialog.next_patient_button.click()
        self.complete('library')
        self.assertEqual(dialog.pending_patient, 'UCSF_005')
        self.assertIs(dialog.view, current)
        self.assertIs(self.viewer.view, current)
        self.complete('library')
        self.complete('crop_emg')
        self.assertEqual(dialog.patient, 'UCSF_005')
        self.assertIs(dialog.view, target)
        self.assert_stable()

    def test_next_patient_chooses_first_long_recording_and_keeps_manual_access(self):
        first = next(path for path in self.by_path if path.name == 'last.PLX')
        skipped = self.by_path[first]
        eligible_path = first.with_name('next.plx')
        eligible = SimpleNamespace(**vars(skipped))
        eligible.label = eligible_path.name
        eligible.sources = [SimpleNamespace(path=eligible_path, size=0, mtime_ns=1, ctime_ns=1)]
        self.by_path[eligible_path] = eligible
        self.catalog['UCSF_003'].append(eligible_path)
        SpanStore(self.flags).save(skipped, RecordingSpan(2., 10.))
        with patch.object(self.viewer, 'select_view', wraps=self.viewer.select_view) as select:
            self.dialog.next_patient_button.click()
            self.complete('library')
            self.complete('crop_emg')
            select.assert_called_once_with(eligible)
        self.assertEqual(self.dialog.recordings.currentRow(), 1)
        self.dialog.recordings.setCurrentRow(0)
        self.complete('crop_emg')
        self.assertIs(self.dialog.view, skipped)
        self.assert_stable()

    def test_no_later_eligible_recording_keeps_current_recording(self):
        dialog = self.dialog
        original = dialog.view
        marks = CropStore(self.flags).load(original).tremors
        spans = SpanStore(self.flags)
        spans.save(dialog.views[1], RecordingSpan(0., 9.))
        last = next(view for view in self.by_path.values() if view.label == 'last.PLX')
        spans.save(last, RecordingSpan(0., 9.))
        dialog.next_recording_button.click()
        self.complete('library')
        self.complete('crop_emg')
        self.assertIsNone(dialog.pending_patient)
        self.assertIs(dialog.view, original)
        self.assertIs(self.viewer.view, original)
        self.assertIn('No later recording', dialog.message.text())
        self.assertEqual(CropStore(self.flags).load(original).tremors, marks)
        self.assert_stable()

    def test_next_patient_reuses_dialog_and_skips_mpx_only_patient(self):
        self.dialog.next_patient_button.click();self.assert_stable()
        self.complete('library');self.complete('crop_emg')
        self.assertEqual(self.dialog.patient,'UCSF_003');self.assert_stable()

    def test_save_failure_retains_current_recording_and_window(self):
        original=self.dialog.view
        with patch.object(self.dialog,'save',return_value=False):
            self.dialog.next_recording_button.click()
            self.assertIs(self.dialog.view,original);self.assertEqual(self.dialog.recordings.currentRow(),0)
            self.dialog.next_patient_button.click();self.assertEqual(self.viewer.patient,'UCSF_001')
        with patch.object(self.viewer,'save_neuron_note',return_value=False):
            self.dialog.next_patient_button.click()
            self.assertIsNone(self.dialog.pending_patient);self.assertEqual(self.viewer.patient,'UCSF_001')
        self.assert_stable()

    def test_manually_opened_mpx_only_patient_leaves_window_open(self):
        self.viewer.open_patient('UCSF_002');self.complete('library')
        self.assertEqual(self.dialog.views,[]);self.assertIsNone(self.dialog.view)
        self.assertIn('MPX recordings are skipped',self.dialog.crop_status.text())
        self.assertFalse(self.dialog.lock_button.isEnabled());self.assert_stable()
        self.dialog.next_recording_button.click();self.complete('library');self.complete('crop_emg')
        self.assertEqual(self.dialog.patient,'UCSF_003');self.assert_stable()

    def test_patient_load_failure_restores_open_review(self):
        original=self.dialog.view
        self.dialog.next_patient_button.click()
        revision=self.viewer.revisions['library']
        self.viewer.done('library',revision,None,'Recording headers unavailable')
        self.assertIsNone(self.dialog.pending_patient);self.assertEqual(self.viewer.patient,'UCSF_001')
        self.assertIs(self.dialog.view,original);self.assertIs(self.viewer.view,original)
        self.assertTrue(self.dialog.next_recording_button.isEnabled())
        self.assertIn('Recording headers unavailable',self.dialog.message.text());self.assert_stable()

    @staticmethod
    def native_signal(channel,start,end,*_):
        x=start+np.arange(int(np.ceil((end-start)*channel.fs)))/channel.fs
        x=x[x<end]
        return [dict(x=x,y=1200+80*channel.key[1]*np.sin(2*np.pi*70*x))]

    def finish_processing(self):
        self.dialog.emg_filter_timer.stop()
        self.dialog.load_emg(preserve_range=self.dialog.traces_ready)
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):self.complete('crop_emg')

    def test_emg_pipeline_overlays_all_channels_preserves_raw_zoom_and_annotations(self):
        second=SimpleNamespace(name='EMG 2',key=('EMG 2',2,1000.,1.,1.),fs=1000.)
        self.dialog.channels.append(second);self.dialog.show_emg()
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):self.complete('crop_emg')
        panels=list(self.dialog.emg_panels.values());self.assertEqual(len(panels),2)
        panels[0].plot.setXRange(3,7,padding=0)
        changes=self.flags.connect().total_changes
        before=CropStore(self.flags).load(self.dialog.view).tremors
        original=[panel.curves[0].getOriginalDataset()[1].copy() for panel in panels]
        self.dialog.emg_high.setValue(200);self.dialog.emg_filter.setChecked(True)
        self.assertTrue(all(panel.curves for panel in panels))
        self.finish_processing()
        for index,panel in enumerate(panels):
            self.assertEqual(len(panel.processed_curves),4)
            np.testing.assert_array_equal(panel.raw_pieces[0]['y'],original[index])
            np.testing.assert_allclose(panel.curves[0].getOriginalDataset()[1],original[index]-original[index].mean())
            np.testing.assert_allclose(panel.plot.getViewBox().viewRange()[0],[3,7])
            x,y=panel.processed_curves[2].getData();core=(x>3)&(x<17)
            self.assertAlmostEqual(float(y[core].mean()),80*(index+1),delta=1.)
        overlays=[panel.processed_curves[2].getOriginalDataset()[1].copy() for panel in panels]
        self.dialog.emg_center_raw.setChecked(False)
        for index,panel in enumerate(panels):
            np.testing.assert_array_equal(panel.curves[0].getOriginalDataset()[1],original[index])
            np.testing.assert_array_equal(panel.processed_curves[2].getOriginalDataset()[1],overlays[index])
        self.dialog.emg_center_raw.setChecked(True)
        self.dialog.emg_rms_window.setValue(250);self.finish_processing()
        self.dialog.emg_filter.setChecked(False);self.finish_processing()
        for index,panel in enumerate(panels):
            self.assertEqual(panel.processed_curves,[])
            np.testing.assert_array_equal(panel.curves[0].getOriginalDataset()[1],original[index])
            np.testing.assert_allclose(panel.plot.getViewBox().viewRange()[0],[3,7])
        self.assertEqual(CropStore(self.flags).load(self.dialog.view).tremors,before)
        self.assertEqual(self.flags.connect().total_changes,changes)

    def test_independent_trace_visibility_is_immediate_and_preserves_data(self):
        second=SimpleNamespace(name='EMG 2',key=('EMG 2',2,1000.,1.,1.),fs=1000.)
        self.dialog.channels.append(second);self.dialog.show_emg()
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):self.complete('crop_emg')
        self.dialog.emg_high.setValue(200);self.dialog.emg_filter.setChecked(True);self.finish_processing()
        panels=list(self.dialog.emg_panels.values());self.assertEqual(len(panels),2)
        panels[0].plot.setXRange(3,7,padding=0)
        curves=[curve for panel in panels for curve in (*panel.curves,*panel.processed_curves)]
        original=[curve.getOriginalDataset()[1].copy() for curve in curves]
        jobs=list(self.jobs);revision=self.dialog.emg_revision;changes=self.flags.connect().total_changes
        marks=CropStore(self.flags).load(self.dialog.view).tremors
        for mask in range(1<<len(self.dialog.emg_trace_checks)):
            expected={name:bool(mask & (1<<i)) for i,name in enumerate(self.dialog.emg_trace_checks)}
            for name,check in self.dialog.emg_trace_checks.items():check.setChecked(expected[name])
            for panel in panels:
                self.assertTrue(all(curve.isVisible()==expected['raw'] for curve in panel.curves))
                self.assertTrue(all(curve.isVisible()==expected[curve.emg_trace_kind] for curve in panel.processed_curves))
                np.testing.assert_allclose(panel.plot.getViewBox().viewRange()[0],[3,7])
            self.assertEqual(self.dialog.emg_center_raw.isEnabled(),expected['raw'])
        self.assertEqual(self.jobs,jobs);self.assertEqual(self.dialog.emg_revision,revision)
        self.assertFalse(self.dialog.emg_filter_timer.isActive())
        for curve,values in zip(curves,original):np.testing.assert_array_equal(curve.getOriginalDataset()[1],values)
        self.assertEqual(CropStore(self.flags).load(self.dialog.view).tremors,marks)
        self.assertEqual(self.flags.connect().total_changes,changes)

    def test_visibility_choices_survive_loading_filter_changes_and_navigation(self):
        choices=self.dialog.emg_trace_checks
        choices['raw'].setChecked(False)
        panel=next(iter(self.dialog.emg_panels.values()))
        self.assertFalse(panel.curves[0].isVisible())
        self.assertTrue(choices['raw'].isEnabled());self.assertFalse(choices['rms'].isEnabled())
        self.dialog.emg_high.setValue(200);self.dialog.emg_filter.setChecked(True)
        self.dialog.emg_filter_timer.stop();self.dialog.load_emg(preserve_range=True)
        # A choice made while processing is pending applies when the new curves arrive.
        choices['bandpass'].setChecked(False);choices['envelope'].setChecked(False)
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):self.complete('crop_emg')
        def assert_rms_only():
            for panel in self.dialog.emg_panels.values():
                self.assertTrue(panel.processed_curves)
                self.assertFalse(any(curve.isVisible() for curve in panel.curves))
                self.assertTrue(all(curve.isVisible()==(curve.emg_trace_kind=='rms') for curve in panel.processed_curves))
        assert_rms_only()
        self.dialog.emg_filter.setChecked(False);self.finish_processing()
        self.assertFalse(next(iter(self.dialog.emg_panels.values())).curves[0].isVisible())
        self.dialog.emg_filter.setChecked(True);self.finish_processing();assert_rms_only()
        self.dialog.emg_rms_window.setValue(200);self.finish_processing();assert_rms_only()
        self.dialog.next_recording_button.click()
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):self.complete('crop_emg')
        assert_rms_only();self.assert_stable()
        self.dialog.next_patient_button.click();self.complete('library')
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):self.complete('crop_emg')
        assert_rms_only();self.assert_stable()

    def test_nyquist_and_invalid_band_leave_raw_signal_visible(self):
        self.dialog.emg_filter.setChecked(True);self.finish_processing()
        panel=next(iter(self.dialog.emg_panels.values()))
        self.assertTrue(panel.curves);self.assertEqual(panel.processed_curves,[])
        self.assertIn('below 500 Hz',panel.load_status.text())
        self.dialog.emg_low.setValue(200);self.dialog.emg_high.setValue(100);self.finish_processing()
        self.assertTrue(panel.curves);self.assertEqual(panel.processed_curves,[])
        self.assertIn('low cutoff < high cutoff',self.dialog.emg_filter_status.text())

    def test_filter_settings_survive_navigation_but_old_processing_is_discarded(self):
        self.dialog.emg_high.setValue(200);self.dialog.emg_filter.setChecked(True);self.finish_processing()
        self.dialog.emg_low.setValue(10);self.dialog.emg_filter_timer.stop();self.dialog.load_emg(preserve_range=True)
        old=next(job for job in reversed(self.jobs) if job[0]=='crop_emg')
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):result=old[2]()
        self.dialog.emg_low.setValue(20);old[3](result)
        self.assertTrue(all(not panel.processed_curves for panel in self.dialog.emg_panels.values()))
        self.finish_processing();self.dialog.next_recording_button.click()
        with patch('crop_ui.reader.read_channel',side_effect=self.native_signal):self.complete('crop_emg')
        self.assertTrue(self.dialog.emg_filter.isChecked());self.assertEqual(self.dialog.emg_low.value(),20)
        self.assertTrue(all(panel.processed_curves for panel in self.dialog.emg_panels.values()))
        self.assert_stable()

    def test_filter_toggle_during_initial_loading_keeps_neuron_unfiltered(self):
        spike=SimpleNamespace(name='SPK 1',key=('SPK 1',9,20000.,1.,1.),fs=20000.)
        self.dialog.neuron.set_channel(spike,None,'needs review');self.dialog.traces_ready=False
        self.dialog.emg_high.setValue(200);self.dialog.emg_filter.setChecked(True);self.finish_processing()
        self.assertTrue(self.dialog.neuron.curves)
        x,y=self.dialog.neuron.curves[0].getOriginalDataset()
        np.testing.assert_allclose(y,1200+80*9*np.sin(2*np.pi*70*x))
        self.assertFalse(hasattr(self.dialog.neuron,'processed_curves'))
        self.assertTrue(all(panel.processed_curves for panel in self.dialog.emg_panels.values()))

    def drag_height(self,panel,delta):
        from PySide6.QtCore import QPointF,QPoint
        from PySide6.QtGui import QMouseEvent
        grip=panel.height_grip;start=grip.mapToGlobal(grip.rect().center());end=start+QPoint(0,delta)
        for kind,pos,button,buttons in ((QEvent.MouseButtonPress,start,Qt.LeftButton,Qt.LeftButton),
                (QEvent.MouseMove,end,Qt.NoButton,Qt.LeftButton),(QEvent.MouseButtonRelease,end,Qt.LeftButton,Qt.NoButton)):
            self.app.sendEvent(grip,QMouseEvent(kind,QPointF(grip.mapFromGlobal(pos)),QPointF(pos),button,buttons,Qt.NoModifier))
            self.app.processEvents()

    def test_emg_height_drag_is_independent_and_keeps_power_time_and_annotations(self):
        second=SimpleNamespace(name='EMG 2',key=('EMG 2',2,1000.,1.,1.),fs=1000.)
        self.dialog.channels.append(second);self.dialog.show_emg();self.complete('crop_emg')
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True);self.finish_power()
        self.app.processEvents();panels=list(d.emg_panels.values());first,second=panels
        self.assertEqual([p.plot.height() for p in panels],[220,220])
        first.plot.setXRange(3,7,padding=0)
        raw=first.curves[0].getOriginalDataset()[1].copy();power=first.power_curves[0].getOriginalDataset()[1].copy()
        jobs=list(self.jobs);revision=d.emg_revision;changes=self.flags.connect().total_changes
        marks=CropStore(self.flags).load(d.view).tremors
        self.drag_height(first,110)
        self.assertEqual(first.plot.height(),330);self.assertEqual(second.plot.height(),220)
        self.assertEqual(d.neuron.plot.height(),104);self.assertTrue(d.locked)
        self.assertGreater(d.emg_scroll.verticalScrollBar().maximum(),0)
        np.testing.assert_allclose(first.plot.getViewBox().viewRange()[0],[3,7])
        np.testing.assert_allclose(first.power_view.viewRange()[0],[3,7])
        self.assertEqual(first.power_view.geometry(),first.box.sceneBoundingRect())
        np.testing.assert_array_equal(first.curves[0].getOriginalDataset()[1],raw)
        np.testing.assert_array_equal(first.power_curves[0].getOriginalDataset()[1],power)
        d.set_locked(False);self.drag_height(second,55)
        self.assertEqual(second.plot.height(),275);self.assertEqual(first.plot.height(),330)
        self.assertEqual(self.jobs,jobs);self.assertEqual(d.emg_revision,revision)
        self.assertEqual(self.flags.connect().total_changes,changes)
        self.assertEqual(CropStore(self.flags).load(d.view).tremors,marks)
        self.assert_stable()

    def test_emg_height_follows_channel_navigation_and_double_click_resets(self):
        from PySide6.QtTest import QTest
        d=self.dialog;panel=next(iter(d.emg_panels.values()));self.drag_height(panel,125)
        self.assertEqual(panel.plot.height(),345)
        d.next_recording_button.click();self.complete('crop_emg');self.app.processEvents()
        panel=next(iter(d.emg_panels.values()));self.assertEqual(panel.plot.height(),345)
        d.next_patient_button.click();self.complete('library');self.complete('crop_emg');self.app.processEvents()
        panel=next(iter(d.emg_panels.values()));self.assertEqual(panel.plot.height(),345)
        QTest.mouseDClick(panel.height_grip,Qt.LeftButton);self.app.processEvents()
        self.assertEqual(panel.plot.height(),220);self.assertNotIn(panel.channel.name,d.emg_plot_heights)
        panel.set_plot_height(1);self.assertEqual(panel.plot.height(),100)
        panel.set_plot_height(10000);self.assertEqual(panel.plot.height(),1200)
        panel.set_plot_height(None);self.assertEqual(panel.plot.height(),220)
        self.assert_stable()

    @staticmethod
    def modulated_emg(channel,start,end,*_):
        x=start+np.arange(int(np.ceil((end-start)*channel.fs)))/channel.fs;x=x[x<end]
        depth=np.where(x<5,1.,3.)
        return [dict(x=x,y=1200+depth*np.sin(2*np.pi*5*x)+10*np.sin(2*np.pi*70*x))]

    def finish_power(self):
        self.dialog.emg_filter_timer.stop();self.dialog.load_emg(preserve_range=self.dialog.traces_ready)
        with patch('crop_ui.reader.read_channel',side_effect=self.modulated_emg) as read:
            self.complete('crop_emg')
        return read

    def test_power_keeps_absolute_values_after_crop_and_keeps_marks(self):
        from recording_spans import SpanStore,RecordingSpan
        from emg_processing import process_emg
        d=self.dialog;SpanStore(self.flags).save(d.view,RecordingSpan(1,4));d.select_recording(0);self.complete('crop_emg')
        marks=CropStore(self.flags).load(d.view).tremors;changes=self.flags.connect().total_changes
        d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True)
        d.neuron.plot.setXRange(1.5,3.5,padding=0)
        read=self.finish_power();self.app.processEvents()
        self.assertTrue(d.emg_power_ready);self.assertTrue(d.emg_power.isEnabled())
        self.assertEqual(read.call_args.args[1:3],(0.,20.))
        full,_=process_emg(self.modulated_emg(self.channel,0,20),self.channel.fs,1,200,100,include_power=True)
        panel=next(iter(d.emg_panels.values()));self.assertEqual(len(panel.power_curves),1)
        x,power=panel.power_curves[0].getOriginalDataset();mask=(full[0]['x']>=1)&(full[0]['x']<4)
        np.testing.assert_allclose(power,full[0]['power'][mask],equal_nan=True)
        self.assertGreater(np.nanmedian(power),0.)
        self.assertEqual(panel.plot.getAxis('right').labelText,'Power')
        self.assertEqual(panel.plot.getAxis('right').labelUnits,'native units²')
        self.assertTrue(panel.power_view.isVisible());self.assertTrue(panel.plot.getAxis('right').isVisible())
        np.testing.assert_allclose(panel.power_view.viewRange()[0],[1.5,3.5])
        self.assertEqual(panel.power_baseline.value(),0)
        jobs=list(self.jobs);revision=d.emg_revision;original=power.copy()
        d.emg_power.setChecked(False)
        self.assertFalse(panel.power_view.isVisible());self.assertFalse(panel.plot.getAxis('right').isVisible())
        d.emg_power.setChecked(True)
        self.assertTrue(panel.power_view.isVisible());self.assertEqual(d.emg_revision,revision)
        self.assertEqual(self.jobs,jobs);self.assertFalse(d.emg_filter_timer.isActive())
        np.testing.assert_array_equal(panel.power_curves[0].getOriginalDataset()[1],original)
        self.assertEqual(CropStore(self.flags).load(d.view).tremors,marks)
        self.assertEqual(self.flags.connect().total_changes,changes)

    def test_power_range_updates_absolute_values_and_discards_old_cache_while_hidden(self):
        from emg_processing import process_emg
        d=self.dialog;self.assertEqual((d.emg_power_low.value(),d.emg_power_high.value()),(1,10))
        self.assertFalse(d.emg_power_low.isEnabled())
        d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True);self.finish_power()
        panel=next(iter(d.emg_panels.values()));panel.plot.setXRange(3,7,padding=0)
        marks=CropStore(self.flags).load(d.view).tremors;changes=self.flags.connect().total_changes
        d.emg_power_low.setValue(3);d.emg_power_high.setValue(8);self.finish_power()
        full,_=process_emg(self.modulated_emg(self.channel,0,20),self.channel.fs,1,200,100,include_power=True,power_band=(3,8))
        np.testing.assert_allclose(panel.power_curves[0].getOriginalDataset()[1],full[0]['power'],equal_nan=True)
        self.assertIn('3–8 Hz',panel.plot.getAxis('right').toolTip())
        np.testing.assert_allclose(panel.power_view.viewRange()[0],[3,7])
        np.testing.assert_allclose(panel.plot.getViewBox().viewRange()[0],[3,7])
        self.assertEqual((d.emg_low.value(),d.emg_high.value()),(1,200))
        d.emg_power_low.setValue(4);d.emg_filter_timer.stop();d.load_emg(preserve_range=True)
        old=next(job for job in reversed(self.jobs) if job[0]=='crop_emg')
        with patch('crop_ui.reader.read_channel',side_effect=self.modulated_emg):result=old[2]()
        d.emg_power.setChecked(False);jobs=list(self.jobs)
        d.emg_power_high.setValue(9) # An edit while hidden must invalidate even a pending cache.
        self.assertEqual(self.jobs,jobs);old[3](result);self.assertFalse(d.emg_power_ready)
        d.emg_power.setChecked(True);self.assertTrue(d.emg_filter_timer.isActive());self.finish_power()
        self.assertTrue(d.emg_power_ready);self.assertIn('4–9 Hz',panel.plot.getAxis('right').toolTip())
        self.assertEqual(CropStore(self.flags).load(d.view).tremors,marks)
        self.assertEqual(self.flags.connect().total_changes,changes)

    def test_upper_envelope_is_between_rms_and_power_and_never_changes_their_values(self):
        from emg_processing import process_emg,trim_processed
        d=self.dialog;check=d.emg_trace_checks['upper_envelope']
        layout=d.emg_filter_legend.layout()
        self.assertEqual(layout.indexOf(check),layout.indexOf(d.emg_trace_checks['rms'])+1)
        self.assertEqual(layout.indexOf(d.emg_power),layout.indexOf(check)+1)
        self.assertFalse(check.isChecked());self.assertFalse(check.isEnabled())
        d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True);self.finish_power()
        panel=next(iter(d.emg_panels.values()))
        curves={c.emg_trace_kind:c for c in panel.processed_curves}
        self.assertFalse(curves['upper_envelope'].isVisible())
        baseline,_=process_emg(self.modulated_emg(self.channel,0,20),self.channel.fs,1,200,100,include_power=True)
        for name in ('rms','envelope'):
            np.testing.assert_array_equal(curves[name].getOriginalDataset()[1],baseline[0][name])
        np.testing.assert_array_equal(panel.power_curves[0].getOriginalDataset()[1],baseline[0]['power'])
        original=[c.getOriginalDataset()[1].copy() for c in (*panel.processed_curves,*panel.power_curves)]
        jobs=list(self.jobs);revision=d.emg_revision;changes=self.flags.connect().total_changes
        marks=CropStore(self.flags).load(d.view).tremors
        for state in (True,False,True):
            check.setChecked(state);self.assertEqual(curves['upper_envelope'].isVisible(),state)
        self.assertEqual(jobs,self.jobs);self.assertEqual(revision,d.emg_revision)
        self.assertFalse(d.emg_filter_timer.isActive())
        for curve,values in zip((*panel.processed_curves,*panel.power_curves),original):
            np.testing.assert_array_equal(curve.getOriginalDataset()[1],values)
        self.assertEqual(self.flags.connect().total_changes,changes)
        self.assertEqual(CropStore(self.flags).load(d.view).tremors,marks)
        d.next_recording_button.click();self.complete('crop_emg')
        self.assertTrue(check.isChecked());self.finish_power()
        upper=[c for p in d.emg_panels.values() for c in p.processed_curves if c.emg_trace_kind=='upper_envelope']
        self.assertTrue(upper);self.assertTrue(all(c.isVisible() for c in upper))

    def test_absolute_power_quadruples_when_emg_amplitude_doubles(self):
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True)
        self.finish_power();panel=next(iter(d.emg_panels.values()))
        original=panel.power_curves[0].getOriginalDataset()[1].copy()
        source=self.modulated_emg
        def doubled(*args):
            return [{**piece,'y':1200+2*(piece['y']-1200)} for piece in source(*args)]
        with patch.object(self,'modulated_emg',side_effect=doubled):self.finish_power()
        np.testing.assert_allclose(panel.power_curves[0].getOriginalDataset()[1],4*original,rtol=1e-8,atol=1e-9,equal_nan=True)

    def test_zero_emg_shows_zero_power_instead_of_an_unavailable_reference(self):
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True)
        def flat(channel,start,end,*_):
            x=start+np.arange(int(np.ceil((end-start)*channel.fs)))/channel.fs;x=x[x<end]
            return [dict(x=x,y=np.full(len(x),1200.))]
        with patch.object(self,'modulated_emg',side_effect=flat):self.finish_power()
        panel=next(iter(d.emg_panels.values()));self.assertTrue(panel.power_curves)
        values=panel.power_curves[0].getOriginalDataset()[1];finite=np.isfinite(values)
        self.assertTrue(finite.any());np.testing.assert_array_equal(values[finite],np.zeros(finite.sum()))
        self.assertNotIn('reference',panel.load_status.text())

    def test_invalid_power_band_keeps_other_traces_and_recovers(self):
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True)
        d.emg_power_low.setValue(20);self.finish_power()
        panel=next(iter(d.emg_panels.values()))
        self.assertIn('0 ≤ low < high',d.emg_filter_status.text())
        self.assertEqual(len(panel.processed_curves),4);self.assertFalse(panel.power_curves)
        d.emg_power_low.setValue(1);d.emg_power_high.setValue(600);self.finish_power()
        self.assertEqual(len(panel.processed_curves),4)
        self.assertIn('at most 500 Hz',panel.load_status.text())
        self.assertTrue(all(np.isnan(c.getOriginalDataset()[1]).all() for c in panel.power_curves))
        d.emg_power_high.setValue(8);self.finish_power()
        self.assertTrue(d.emg_power_ready)
        self.assertTrue(any(np.isfinite(c.getOriginalDataset()[1]).any() for c in panel.power_curves))
        self.assertFalse(d.emg_filter_status.isVisible());self.assertEqual(self.viewer.error,'')

    def test_power_preferences_follow_navigation_and_partial_windows_are_not_plotted(self):
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter.setChecked(True);d.emg_power.setChecked(True)
        d.emg_power_low.setValue(3);d.emg_power_high.setValue(8)
        self.finish_power();panel=next(iter(d.emg_panels.values()))
        x,power=panel.power_curves[0].getOriginalDataset();finite=np.isfinite(power)
        self.assertTrue(np.isnan(power[x<.5]).all());self.assertTrue(np.isnan(power[x>19.5]).all())
        self.assertTrue(np.isfinite(power[(x>=.5)&(x<=19.5)]).all())
        d.emg_filter.setChecked(False);self.assertFalse(panel.power_view.isVisible())
        self.assertFalse(d.emg_power.isEnabled());self.finish_power()
        self.assertEqual(panel.power_curves,[])
        d.emg_filter.setChecked(True);self.finish_power()
        self.assertTrue(panel.power_view.isVisible())
        d.next_recording_button.click()
        with patch('crop_ui.reader.read_channel',side_effect=self.modulated_emg):self.complete('crop_emg')
        self.assertTrue(d.emg_power.isChecked());self.assertTrue(d.emg_power_ready)
        self.assertEqual((d.emg_power_low.value(),d.emg_power_high.value()),(3,8))
        self.assertTrue(all(panel.power_curves for panel in d.emg_panels.values()))
        self.assert_stable()

    def finish_psd(self):
        with patch('emg_psd.reader.read_channel',side_effect=self.native_signal):self.complete('emg_psd')

    def test_psd_selection_accumulates_across_recordings_and_keeps_annotations(self):
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter_timer.stop()
        before=CropStore(self.flags).load(d.view).tremors;changes=self.flags.connect().total_changes
        d.set_locked(False);d.emg_psd_select.setChecked(True)
        panel=next(iter(d.emg_panels.values()))
        self.assertTrue(d.locked);self.assertTrue(panel.box.selecting);self.assertFalse(panel.box.editing)
        panel.drag(1.,4.,False);self.assertIsNotNone(panel.psd_preview)
        panel.drag(1.,4.,True);self.assertIsNone(panel.psd_preview)
        comparison=self.viewer.emg_psd_dialog;self.assertIsNotNone(comparison)
        self.assertEqual(CropStore(self.flags).load(d.view).tremors,before)
        self.assertEqual(self.flags.connect().total_changes,changes)
        panel.drag(8.,5.,True);self.assertEqual(len(comparison.entries),2)
        d.next_recording_button.click();self.complete('crop_emg')
        d.emg_low.setValue(20);d.emg_filter_timer.stop()
        next(iter(d.emg_panels.values())).drag(2.,6.,True)
        self.assertIs(self.viewer.emg_psd_dialog,comparison);self.assertTrue(comparison.isVisible())
        for _ in range(3):self.finish_psd()
        self.assertEqual(len(comparison.plot.listDataItems()),6)
        self.assertEqual([item.data(Qt.UserRole) for item in comparison.list.selectedItems()],[3])
        self.assertTrue(all(e['result'] is not None for e in comparison.entries.values()))
        self.assertIn('one.map',comparison.entries[1]['label']);self.assertIn('two.plx',comparison.entries[3]['label'])
        self.assertEqual(comparison.entries[1]['settings'],(1,200,100))
        self.assertEqual(comparison.entries[3]['settings'],(20,200,100))
        self.assertEqual(self.viewer.error,'')
        comparison.close();self.assertFalse(comparison.isVisible())
        d.emg_psd_button.click();self.assertTrue(comparison.isVisible());self.assertEqual(comparison.entries,{})
        self.assertEqual(comparison.plot.listDataItems(),[])
        d.next_patient_button.click();self.complete('library');self.complete('crop_emg')
        next(iter(d.emg_panels.values())).drag(1.,4.,True);self.finish_psd()
        self.assertIn('UCSF_003',comparison.entries[4]['label'])
        self.assertIs(self.viewer.emg_psd_dialog,comparison)
        d.set_locked(False);self.assertFalse(d.emg_psd_select.isChecked())
        self.assertTrue(all(not p.box.selecting for p in d.emg_panels.values()))
        self.assert_stable()

    def test_psd_visibility_removal_and_clear_discard_pending_results(self):
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter_timer.stop()
        d.add_emg_psd(self.channel,1,4);comparison=self.viewer.emg_psd_dialog
        d.add_emg_psd(self.channel,5,8);self.finish_psd();self.finish_psd()
        self.assertEqual(len(comparison.plot.listDataItems()),4)
        comparison.plot.setXRange(10,90,padding=0)
        comparison.stage_checks['raw'].setChecked(False)
        comparison.stage_checks['rms'].setChecked(True)
        self.assertEqual(len(comparison.plot.listDataItems()),4)
        np.testing.assert_allclose(comparison.plot.getViewBox().viewRange()[0],[10,90])
        comparison.entries[1]['item'].setCheckState(Qt.Unchecked)
        self.assertEqual(len(comparison.plot.listDataItems()),2)
        comparison.db.setChecked(False)
        expected=comparison.entries[2]['result']['powers']['rms']
        np.testing.assert_array_equal(comparison.plot.listDataItems()[1].getOriginalDataset()[1],expected)
        comparison.remove_entries({1});self.assertEqual(len(comparison.entries),1)
        d.add_emg_psd(self.channel,2,4);d.add_emg_psd(self.channel,5,7)
        comparison.clear_entries();self.assertEqual(comparison.entries,{})
        d.add_emg_psd(self.channel,8,10)
        self.finish_psd() # Cancelled active request cannot restore cleared selections.
        self.finish_psd()
        self.assertEqual(list(comparison.entries),[5]);self.assertIsNotNone(comparison.entries[5]['result'])
        self.assertEqual(self.viewer.error,'')

    def test_psd_close_cancels_queued_work_and_discards_late_results(self):
        from PySide6.QtTest import QTest
        d=self.dialog;d.emg_high.setValue(200);d.emg_filter_timer.stop()
        d.add_emg_psd(self.channel,1,4);comparison=self.viewer.emg_psd_dialog
        d.add_emg_psd(self.channel,5,8)
        with patch('emg_psd.reader.read_channel',side_effect=self.native_signal):
            completed=next(job for job in self.jobs if job[0]=='emg_psd')[2]()
        old_callback=next(job for job in self.jobs if job[0]=='emg_psd')[3]
        active=comparison.active;comparison.close()
        self.assertTrue(active['cancelled']);self.assertEqual(comparison.entries,{})
        self.assertFalse(comparison.queue);self.assertEqual(comparison.list.count(),0)
        self.assertEqual(comparison.plot.listDataItems(),[])
        d.emg_psd_button.click();self.assertTrue(comparison.isVisible())
        d.add_emg_psd(self.channel,8,11)
        self.finish_psd() # Old in-flight work finishes after a new selection was added.
        self.assertEqual(list(comparison.entries),[3]);self.assertIsNone(comparison.entries[3]['result'])
        self.finish_psd();self.assertIsNotNone(comparison.entries[3]['result'])
        self.assertEqual(len(comparison.plot.listDataItems()),2)
        QTest.keyClick(comparison,Qt.Key_Escape)
        self.assertFalse(comparison.isVisible());self.assertEqual(comparison.entries,{})
        self.assertEqual(comparison.plot.listDataItems(),[])
        old_callback(completed) # A result already computed before close cannot restore old curves.
        self.assertEqual(comparison.entries,{})
        self.assertEqual(comparison.plot.listDataItems(),[])
        self.assertEqual(self.viewer.error,'')

    def test_psd_filter_failure_is_local_and_keeps_raw_spectrum(self):
        self.dialog.add_emg_psd(self.channel,1,5);self.finish_psd()
        comparison=self.viewer.emg_psd_dialog;entry=comparison.entries[1]
        self.assertEqual(set(entry['result']['powers']),{'raw'})
        self.assertIn('below 500 Hz',' '.join(entry['result']['warnings']))
        self.dialog.add_emg_psd(self.channel,30,40);self.finish_psd()
        self.assertIsNotNone(comparison.entries[2]['error']);self.assertEqual(self.viewer.error,'')
        self.assertEqual(len(comparison.plot.listDataItems()),1)

    def test_open_on_mpx_selects_first_eligible_recording(self):
        self.dialog.close();self.app.processEvents()
        mpx=self.by_path[self.catalog['UCSF_001'][1]];self.viewer.select_view(mpx)
        self.viewer.open_crop_data();dialog=self.viewer.crop_dialog
        self.assertIsNotNone(dialog);self.assertEqual(dialog.view.label,'one.map')
        self.assertTrue(all(view.sources[0].path.suffix.lower()!='.mpx' for view in dialog.views))
        self.assertFalse(any(path.suffix.lower()=='.mpx' for path in self.indexed))


if __name__=='__main__':unittest.main()
