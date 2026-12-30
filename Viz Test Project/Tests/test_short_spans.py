"""Sorting-span quality policy preserves the rest of the saved review."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
os.environ.setdefault('VIZ_TEST_SUPPORT','/private/tmp/viz-short-unused')
os.environ.setdefault('VIZ_TEST_RECORDINGS','/private/tmp/viz-short-unused-raw')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Source'))
import library_paths
from recording_flags import RecordingFlags
from recording_spans import RecordingSpan, SpanStore
from review_sharing import trusted_database

class ShortSpanTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix='viz-short-span-test-');self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)/'raw_UCSF';self.root.mkdir()
        self.flags=RecordingFlags(self.root);self.flags.path=Path(folder.name)/'marks.db'
        self.flags.connection=trusted_database(self.flags.path);self.addCleanup(self.flags.close)
        self.view=SimpleNamespace(label='neuron.map',duration=20.,sources=[SimpleNamespace(path=self.root/'P/left_hemisphere/neuron.map')])
        self.spans=SpanStore(self.flags);self.key=self.flags.identity(self.view)[0]

    def test_threshold_and_no_automatic_reacceptance(self):
        self.assertTrue(self.flags.set_good(self.view,'P',True))
        self.spans.save(self.view,RecordingSpan(3.,13.))
        self.assertTrue(self.flags.is_good(self.view))
        self.spans.save(self.view,RecordingSpan(3.,12.999999))
        self.assertFalse(self.flags.is_good(self.view));self.assertNotIn(self.key,self.flags.good_recordings())
        self.assertFalse(self.flags.set_good(self.view,'P',True))
        self.spans.save(self.view,RecordingSpan(3.,13.))
        self.assertFalse(self.flags.is_good(self.view))
        self.assertTrue(self.flags.set_good(self.view,'P',True))
        rows=self.flags.connect().execute("SELECT old_good,new_good FROM recording_flag_history WHERE origin='span_below_10_seconds'").fetchall()
        self.assertEqual(rows,[(1,0)])

    def test_connect_clears_all_short_spans_including_unopened_and_imported(self):
        connection=self.flags.connect()
        for n,duration in enumerate((9.999,10.,10.001)):
            key=str(n)
            connection.execute('INSERT INTO recording_flags (recording_id,patient,recording,source_files,good) VALUES (?,?,?,?,1)',(key,'P','r','[]'))
            connection.execute('INSERT INTO recording_spans (recording_id,source_files,start_seconds,end_seconds) VALUES (?,?,?,?)',(key,'[]',0.,duration))
        connection.commit();self.flags.close();self.flags.connect()
        self.assertEqual(self.flags.connect().execute('SELECT recording_id,good FROM recording_flags ORDER BY recording_id').fetchall(),[('0',0),('1',1),('2',1)])
        self.flags.close();self.flags.connect()
        self.assertEqual(self.flags.connect().execute("SELECT count(*) FROM recording_flag_history WHERE origin='span_below_10_seconds'").fetchone()[0],1)
        # Reopening an imported or externally edited short good flag enforces again.
        with self.flags.connect() as connection:connection.execute("UPDATE recording_flags SET good=1 WHERE recording_id='0'")
        self.flags.close();self.flags.connect()
        self.assertEqual(self.flags.connect().execute("SELECT good FROM recording_flags WHERE recording_id='0'").fetchone(),(0,))

    def test_no_span_uses_full_duration_and_keeps_patient_identity(self):
        self.flags.set_good(self.view,'P',True);self.view.duration=9.999
        self.assertFalse(self.flags.is_good(self.view))
        self.assertEqual(self.flags.connect().execute('SELECT patient FROM recording_flags WHERE recording_id=?',(self.key,)).fetchone(),('P',))
        self.assertFalse(self.flags.set_good(self.view,'P',True))
        self.view.duration=10.
        self.assertTrue(self.flags.set_good(self.view,'P',True))

    def test_export_checks_sorting_span_even_with_a_different_crop_choice(self):
        from crop_data import CropStore,CropReview
        self.flags.set_good(self.view,'P',True)
        CropStore(self.flags).save(self.view,'P',CropReview(crop_basis='whole_recording'))
        self.spans.save(self.view,RecordingSpan(0.,9.999))
        with patch('crop_data.reader.recordings',return_value=([self.view],[])),patch('crop_data.reader.channel_options',return_value=[]):
            entry=CropStore(self.flags).export_document({'P':[self.view.sources[0].path]},range_overrides={self.key})['recordings'][0]
        self.assertFalse(entry['good_recording']);self.assertEqual(entry['crop']['mode'],'whole_recording')
        # Legacy good flags for recordings with no span also use full duration.
        with self.flags.connect() as connection:
            connection.execute('DELETE FROM recording_spans')
            connection.execute('UPDATE recording_flags SET good=1')
        self.view.duration=9.999
        with patch('crop_data.reader.recordings',return_value=([self.view],[])),patch('crop_data.reader.channel_options',return_value=[]):
            entry=CropStore(self.flags).export_document({'P':[self.view.sources[0].path]})['recordings'][0]
        self.assertFalse(entry['good_recording']);self.assertFalse(self.flags.is_good(self.view))

    def test_span_save_rolls_back_if_flag_update_fails(self):
        self.flags.set_good(self.view,'P',True);self.spans.save(self.view,RecordingSpan(0.,15.))
        with patch.object(self.flags,'unmark_short_spans',side_effect=ValueError('failed flag update')):
            with self.assertRaises(ValueError):self.spans.save(self.view,RecordingSpan(0.,9.))
        self.assertEqual(self.spans.load(self.view),RecordingSpan(0.,15.));self.assertTrue(self.flags.is_good(self.view))

    def test_auto_unmark_does_not_touch_other_annotations(self):
        connection=self.flags.connect();self.flags.set_good(self.view,'P',True)
        connection.execute('INSERT INTO neuron_notes (recording_id,source_files,note) VALUES (?,?,?)',(self.key,'[]','keep this note'))
        connection.execute('INSERT INTO crop_reviews (recording_id,source_files,patient,tremors) VALUES (?,?,?,?)',(self.key,'[]','P','{"EMG":[[0,12,"tremor"]]}'));connection.commit()
        before={t:connection.execute('SELECT * FROM '+t).fetchall() for t in ('neuron_notes','crop_reviews','unit_acceptance','spike_sorts','spike_sort_history')}
        self.spans.save(self.view,RecordingSpan(1.,9.));self.assertFalse(self.flags.is_good(self.view))
        for table,rows in before.items():self.assertEqual(connection.execute('SELECT * FROM '+table).fetchall(),rows)

if __name__=='__main__':unittest.main()
