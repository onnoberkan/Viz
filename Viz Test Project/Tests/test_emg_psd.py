"""Scientific checks for matched raw/filtered PSDs and gap weighting."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
from scipy.signal import welch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Source'))
from emg_psd import segment_psds,read_segment_psds


class EmgPsdTests(unittest.TestCase):
    def test_native_psd_peak_power_and_bandpass_attenuation(self):
        fs=4000.;x=np.arange(8*int(fs))/fs
        y=1200+3*np.sin(2*np.pi*80*x)+2*np.sin(2*np.pi*900*x);original=y.copy()
        result=segment_psds([dict(x=x,y=y)],fs,1,7,(20,300,100))
        f=result['frequency'];raw=result['powers']['raw'];filtered=result['powers']['bandpass']
        self.assertEqual(result['resolution_hz'],.5);self.assertEqual(result['used_seconds'],6)
        self.assertEqual(result['windows'],5);self.assertEqual(f[-1],fs/2)
        self.assertEqual(f[np.argmax(raw)],80)
        self.assertAlmostEqual(float(raw.sum()*.5),6.5,places=8)
        self.assertAlmostEqual(float(filtered.sum()*.5),4.5,delta=.01)
        self.assertLess(filtered[np.argmin(abs(f-900))]/raw[np.argmin(abs(f-900))],1e-6)
        np.testing.assert_array_equal(y,original)

    def test_envelope_and_envelope_rms_retain_tremor_modulation(self):
        fs=2000.;x=np.arange(10*int(fs))/fs
        y=(3+np.sin(2*np.pi*5*x))*np.sin(2*np.pi*100*x)
        result=segment_psds([dict(x=x,y=y)],fs,2,8,(20,400,100))
        f=result['frequency']
        for name in ('envelope','rms'):
            self.assertEqual(f[np.argmax(result['powers'][name])],5)
        self.assertEqual(f[np.argmax(result['powers']['bandpass'])],100)

    def test_gaps_are_never_joined_and_run_weights_count_complete_windows(self):
        fs=1000.;a=np.arange(4000)/fs;b=7+np.arange(2000)/fs
        one=dict(x=a,y=np.sin(2*np.pi*70*a));two=dict(x=b,y=4*np.sin(2*np.pi*70*b))
        result=segment_psds([one,two],fs,0,10,(20,200,100))
        reference=[]
        for piece in (one,two):
            f,p=welch(piece['y'],fs=fs,window='hann',nperseg=2000,noverlap=1000,detrend='constant',scaling='density')
            reference.append(p)
        np.testing.assert_array_equal(result['frequency'],f)
        np.testing.assert_allclose(result['powers']['raw'],(3*reference[0]+reference[1])/4)
        self.assertEqual(result['runs'],2);self.assertEqual(result['windows'],4)
        self.assertEqual(result['used_seconds'],6)

    def test_short_and_incompatible_runs_explain_partial_or_raw_only_psds(self):
        fs=1000.;x=np.arange(4000)/fs
        long=dict(x=x,y=np.sin(2*np.pi*70*x));short=dict(x=5+np.arange(10)/fs,y=np.arange(10))
        result=segment_psds([long,short],fs,0,6,(20,200,100))
        self.assertEqual(result['runs'],1);self.assertTrue(result['warnings'])
        result=segment_psds([long],fs,0,4,(1,500,100))
        self.assertEqual(set(result['powers']),{'raw'})
        self.assertIn('below 500 Hz',' '.join(result['warnings']))
        result=segment_psds([long],fs,0,.1,(20,200,100))
        self.assertEqual(result['resolution_hz'],10);self.assertIn('coarser',' '.join(result['warnings']))
        with self.assertRaisesRegex(ValueError,'No usable samples'):segment_psds([long],fs,10,11,(20,200,100))
        with self.assertRaises(InterruptedError):segment_psds([long],fs,0,4,(20,200,100),cancelled=lambda:True)

    def test_read_uses_filter_context_but_psd_uses_only_selected_native_samples(self):
        fs=2000.;channel=SimpleNamespace(fs=fs)
        def read(_,start,end,cache):
            x=start+np.arange(round((end-start)*fs))/fs
            return [dict(x=x,y=np.sin(2*np.pi*80*x))]
        with patch('emg_psd.reader.resolve_channels',return_value=[channel]),patch('emg_psd.reader.read_channel',side_effect=read) as reader:
            result=read_segment_psds(channel,4,6,10,(1,400,100),None,None)
        self.assertEqual(reader.call_args.args[1:3],(1,9))
        self.assertEqual(result['used_seconds'],2)


if __name__=='__main__':unittest.main()
