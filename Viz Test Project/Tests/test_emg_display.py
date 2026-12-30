"""Upper-envelope display follows peaks without changing any analysis inputs."""
from pathlib import Path
import sys
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Source'))
from emg_display import upper_envelope_display
from emg_processing import process_emg,trim_processed


class EmgDisplayTests(unittest.TestCase):
    def test_outline_bounds_peaks_reduces_fast_jitter_and_keeps_native_times(self):
        fs=1000.;x=np.arange(5000)/fs
        amplitude=10+2*np.sin(2*np.pi*.5*x)+.7*np.sin(2*np.pi*40*x)
        original=amplitude.copy();piece={'x':x,'envelope':amplitude}
        result=upper_envelope_display([piece],fs)[0]
        upper=result['upper_envelope']
        self.assertTrue(np.all(upper>=amplitude))
        self.assertLessEqual(float(upper.max()),float(amplitude.max())+1e-12)
        self.assertLess(float(np.mean(np.abs(np.diff(upper)))),float(np.mean(np.abs(np.diff(amplitude))))/5)
        np.testing.assert_array_equal(result['x'],x);np.testing.assert_array_equal(amplitude,original)
        self.assertNotIn('upper_envelope',piece)
        # A peak at either edge is still bounded; zero regions remain nonnegative.
        amplitude=np.zeros(500);amplitude[[0,250,-1]]=[5,9,7]
        upper=upper_envelope_display([dict(x=x[:500],envelope=amplitude)],fs)[0]['upper_envelope']
        self.assertTrue(np.all(upper>=amplitude));self.assertTrue(np.isfinite(upper).all())

    def test_smoother_default_reduces_ripple_and_still_tracks_slow_bursts(self):
        fs=1000.;x=np.arange(10000)/fs
        amplitude=10+3*np.sin(2*np.pi*.5*x)+.8*np.sin(2*np.pi*7*x)+.7*np.sin(2*np.pi*40*x)
        pieces=[dict(x=x,envelope=amplitude)]
        previous=upper_envelope_display(pieces,fs,100.)[0]['upper_envelope']
        smoother=upper_envelope_display(pieces,fs)[0]
        upper=smoother['upper_envelope']
        # Curvature measures visible rapid changes in slope, rather than flattening bursts.
        self.assertLess(np.mean(np.abs(np.diff(upper,2))),np.mean(np.abs(np.diff(previous,2)))/4)
        self.assertGreater(np.ptp(upper),4.)
        self.assertTrue(np.all(upper>=amplitude))
        np.testing.assert_array_equal(smoother['x'],x)

    def test_each_run_is_independent_and_original_rms_power_and_other_arrays_are_unchanged(self):
        fs=2000.;x=np.arange(10000)/fs
        pieces=[dict(x=x,y=(5+np.sin(2*np.pi*3*x))*np.sin(2*np.pi*100*x)),
                dict(x=x+10,y=(10+2*np.sin(2*np.pi*3*x))*np.sin(2*np.pi*100*x))]
        baseline,_=process_emg(pieces,fs,20,400,100,include_power=True,power_band=(90.,110.))
        before=[{k:v.copy() for k,v in piece.items()} for piece in baseline]
        for window in (1.,100.,500.):
            result=upper_envelope_display(baseline,fs,window)
            alone=upper_envelope_display(baseline[:1],fs,window)
            np.testing.assert_array_equal(result[0]['upper_envelope'],alone[0]['upper_envelope'])
            for original,output,saved in zip(baseline,result,before):
                self.assertEqual(set(original),set(saved))
                for name in saved:
                    np.testing.assert_array_equal(original[name],saved[name])
                    np.testing.assert_array_equal(output[name],saved[name])
            clipped=trim_processed(result,1.,4.)
            mask=(baseline[0]['x']>=1.)&(baseline[0]['x']<4.)
            np.testing.assert_array_equal(clipped[0]['rms'],baseline[0]['rms'][mask])
            np.testing.assert_array_equal(clipped[0]['power'],baseline[0]['power'][mask])
        zero={'x':x,'envelope':np.zeros(len(x))}
        high={'x':x+10,'envelope':np.full(len(x),1000.)}
        result=upper_envelope_display([zero,high],fs)
        np.testing.assert_array_equal(result[0]['upper_envelope'],np.zeros(len(x)))
        np.testing.assert_allclose(result[1]['upper_envelope'],1000.)

    def test_invalid_display_settings_and_empty_runs(self):
        piece=dict(x=np.arange(5),envelope=np.ones(5))
        for fs,window in ((0,100),(1000,0),(1000,float('nan')),(float('inf'),100)):
            with self.assertRaises(ValueError):upper_envelope_display([piece],fs,window)
        self.assertEqual(upper_envelope_display([],1000),[])
        result=upper_envelope_display([dict(x=np.array([]),envelope=np.array([]))],1000)
        self.assertEqual(len(result[0]['upper_envelope']),0)
        with self.assertRaises(ValueError):upper_envelope_display([dict(x=np.arange(2),envelope=[1,np.nan])],1000)


if __name__=='__main__':unittest.main()
