"""Scientific checks for the displayed EMG pipeline, not the Hilbert imaginary component."""
import sys
from pathlib import Path
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Source'))
from emg_processing import process_emg,trim_pieces,trim_processed


class EmgProcessingTests(unittest.TestCase):
    def test_bandpass_rejects_outside_components_and_preserves_amplitude_phase(self):
        fs=4000.;x=np.arange(8*int(fs))/fs
        target=3*np.sin(2*np.pi*80*x)
        y=2000+target+10*np.sin(2*np.pi*.2*x)+2*np.sin(2*np.pi*1000*x)
        original=y.copy();result,warnings=process_emg([dict(x=x,y=y)],fs,20,400,100)
        self.assertEqual(warnings,[]);signal=result[0];core=(x>2)&(x<6)
        np.testing.assert_array_equal(y,original);np.testing.assert_array_equal(signal['x'],x)
        self.assertLess(np.sqrt(np.mean((signal['bandpass'][core]-target[core])**2)),.02)
        self.assertAlmostEqual(float(signal['envelope'][core].mean()),3.,places=2)
        self.assertAlmostEqual(float(signal['rms'][core].mean()),3.,places=2)
        # RMS of the analytic amplitude is 3, not the voltage RMS 3/sqrt(2).
        self.assertGreater(float(signal['rms'][core].mean()),2.9)

    def test_envelope_tracks_modulation_and_rms_is_centered_mean_square_of_envelope(self):
        fs=2000.;x=np.arange(8*int(fs))/fs;amplitude=2+.5*np.sin(2*np.pi*x)
        result,_=process_emg([dict(x=x,y=amplitude*np.sin(2*np.pi*100*x))],fs,20,400,200)
        signal=result[0];core=(x>2)&(x<6)
        self.assertLess(np.mean(abs(signal['envelope'][core]-amplitude[core])),.01)
        reference=np.sqrt(np.convolve(signal['envelope']**2,np.ones(401)/401,mode='same'))
        np.testing.assert_allclose(signal['rms'][core],reference[core],rtol=1e-10,atol=1e-10)

    def test_runs_are_independent_and_keep_gaps_and_native_timestamps(self):
        fs=2000.;t=np.arange(2*int(fs))/fs
        first=dict(x=t,y=np.sin(2*np.pi*60*t))
        second=dict(x=t+5,y=4*np.sin(2*np.pi*60*t))
        one,_=process_emg([first],fs,10,300,100)
        both,_=process_emg([first,second],fs,10,300,100)
        self.assertEqual(len(both),2)
        for name in ('x','bandpass','envelope','rms'):np.testing.assert_array_equal(one[0][name],both[0][name])
        self.assertAlmostEqual(float(both[1]['rms'][1000:-1000].mean()),4.,places=2)
        self.assertLess(both[0]['x'][-1],2.);self.assertGreaterEqual(both[1]['x'][0],5.)
        clipped=trim_processed(both,.5,5.5)
        self.assertTrue(all(np.all((piece['x']>=.5)&(piece['x']<5.5)) for piece in clipped))
        raw=trim_pieces([first,second],.5,5.5)
        for a,b in zip(raw,clipped):np.testing.assert_array_equal(a['x'],b['x'])

    def test_zero_dc_short_and_invalid_runs_do_not_produce_fake_overlays(self):
        fs=1000.;x=np.arange(5000)/fs
        result,warnings=process_emg([dict(x=x,y=np.full(len(x),1200.))],fs,1,200,100)
        self.assertEqual(warnings,[])
        for name in ('bandpass','envelope','rms'):np.testing.assert_array_equal(result[0][name],np.zeros(len(x)))
        for piece in (dict(x=x[:10],y=x[:10]),dict(x=x,y=np.full(len(x),np.nan)),dict(x=np.r_[x[:1000],x[1000:]+1],y=x)):
            result,warnings=process_emg([piece],fs,1,200,100)
            self.assertEqual(result,[]);self.assertTrue(warnings)

    def test_bad_settings_and_nyquist_are_rejected_explicitly(self):
        x=np.arange(2000)/1000.;pieces=[dict(x=x,y=x)]
        for values in ((0,200,100),(200,20,100),(1,200,0),(1,float('nan'),100),(1,500,100)):
            with self.assertRaises(ValueError):process_emg(pieces,1000,*values)
        with self.assertRaisesRegex(ValueError,'below 500 Hz'):process_emg(pieces,1000,1,500,100)
        with self.assertRaises(InterruptedError):process_emg(pieces,1000,1,200,100,cancelled=lambda:True)


if __name__=='__main__':unittest.main()
