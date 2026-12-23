"""Native-time local power agrees with explicit PSD integration in native amplitude-squared units."""
from pathlib import Path
import sys
import unittest
import numpy as np
from scipy.signal import periodogram,welch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Source'))
from emg_power import sliding_band_power,band_weights
from emg_processing import process_emg,trim_processed


def integrate(f,power,low=1.,high=10.):
    nodes=np.r_[low,f[(f>low)&(f<high)],high]
    values=np.interp(nodes,f,power)
    return float(np.trapezoid(values,nodes))


class EmgPowerTests(unittest.TestCase):
    def test_each_native_point_matches_a_centered_one_second_periodogram(self):
        rng=np.random.default_rng(172)
        for fs in (1000.,3004.807710647583):
            x=np.arange(round(4*fs))/fs
            envelope=50+3*np.sin(2*np.pi*5*x)+2*np.sin(2*np.pi*20*x)+rng.normal(0,.1,len(x))
            original=envelope.copy();power=sliding_band_power(x,envelope,fs)
            size=round(fs);left=size//2;indices=np.flatnonzero(np.isfinite(power))
            self.assertGreaterEqual(x[indices[0]],.5)
            self.assertLessEqual(x[indices[-1]],x[-1]+1/fs-.5+1e-10)
            self.assertTrue(np.all(np.diff(indices)==1))
            for center in indices[::max(1,len(indices)//25)]:
                f,density=periodogram(envelope[center-left:center-left+size],fs=fs,
                    window='hann',detrend='constant',scaling='density')
                self.assertAlmostEqual(power[center],integrate(f,density),places=9)
            np.testing.assert_array_equal(envelope,original)

    def test_adjustable_ranges_match_periodograms_including_fractional_edges(self):
        fs=1000.;x=np.arange(4000)/fs
        y=10+3*np.sin(2*np.pi*5*x)+2*np.sin(2*np.pi*20*x)
        for low,high in ((3.,7.),(18.,22.),(3.25,7.75),(0.,8.)):
            result=sliding_band_power(x,y,fs,low=low,high=high)
            f,density=periodogram(y[1500:2500],fs=fs,window='hann',detrend='constant',scaling='density')
            self.assertAlmostEqual(result[2000],integrate(f,density,low,high),places=10)
        self.assertAlmostEqual(sliding_band_power(x,y,fs,low=3,high=7)[2000],4.5,places=10)
        self.assertAlmostEqual(sliding_band_power(x,y,fs,low=18,high=22)[2000],2.,places=10)

    def test_bad_power_limits_do_not_remove_other_processed_stages(self):
        fs=1000.;x=np.arange(3000)/fs;y=(5+np.sin(2*np.pi*5*x))*np.sin(2*np.pi*100*x)
        for limits in ((10,1),(-1,10),(1,float('nan')),(1,600)):
            with self.assertRaises(ValueError):sliding_band_power(x,y,fs,low=limits[0],high=limits[1])
        result,warnings=process_emg([dict(x=x,y=y)],fs,20,300,100,include_power=True,power_band=(1,600))
        self.assertTrue(warnings);self.assertEqual(len(result),1)
        self.assertTrue(np.isnan(result[0]['power']).all())
        for stage in ('bandpass','envelope','rms'):self.assertTrue(np.isfinite(result[0][stage]).all())

    def test_only_one_to_ten_hz_fluctuations_contribute_and_dc_is_removed(self):
        fs=1000.;x=np.arange(5000)/fs
        low=sliding_band_power(x,1000+3*np.sin(2*np.pi*5*x),fs)
        high=sliding_band_power(x,1000+3*np.sin(2*np.pi*20*x),fs)
        dc=sliding_band_power(x,np.full(len(x),1000.),fs)
        np.testing.assert_allclose(low[np.isfinite(low)],4.5,atol=1e-10)
        self.assertLess(np.nanmax(high),1e-20)
        np.testing.assert_array_equal(dc[np.isfinite(dc)],np.zeros(np.isfinite(dc).sum()))

    def test_raw_powers_are_independent_between_runs_and_retained_after_cropping(self):
        fs=1000.;x=np.arange(6000)/fs
        signals=[np.sin(2*np.pi*5*x),3*np.sin(2*np.pi*5*x)]
        pieces=[dict(x=x+10*i,bandpass=y,power=sliding_band_power(x+10*i,y,fs)) for i,y in enumerate(signals)]
        for piece,target in zip(pieces,(.5,4.5)):
            np.testing.assert_allclose(piece['power'][np.isfinite(piece['power'])],target,atol=1e-10)
        selected=trim_processed(pieces,1,2)
        np.testing.assert_allclose(selected[0]['power'],.5,atol=1e-10)

    def test_mean_absolute_power_equals_integrated_whole_recording_mean_psd(self):
        fs=100.;x=np.arange(250)/fs
        y=5+(1+x)*np.sin(2*np.pi*5*x)
        absolute=sliding_band_power(x,y,fs)
        f,density=welch(y,fs=fs,window='hann',nperseg=100,noverlap=99,detrend='constant',scaling='density')
        self.assertAlmostEqual(float(np.nanmean(absolute)),integrate(f,density),places=10)
        self.assertGreater(float(np.nanmean(absolute)),1.)

    def test_end_to_end_bandpass_is_used_not_envelope_or_rms_and_runs_do_not_bridge_gaps(self):
        fs=2000.;x=np.arange(6000)/fs
        pieces=[dict(x=x,y=(5+np.sin(2*np.pi*5*x))*np.sin(2*np.pi*100*x)),
                dict(x=x+5,y=(5+2*np.sin(2*np.pi*5*x))*np.sin(2*np.pi*100*x))]
        result,_=process_emg(pieces,fs,20,400,100,include_power=True,power_band=(90.,110.))
        for piece in result:
            valid=np.isfinite(piece['power']);self.assertGreaterEqual(piece['x'][valid][0],piece['x'][0]+.5)
            self.assertLessEqual(piece['x'][valid][-1],piece['x'][-1]+1/fs-.5+1e-10)
            direct=sliding_band_power(piece['x'],piece['bandpass'],fs,low=90.,high=110.)
            np.testing.assert_allclose(piece['power'],direct,equal_nan=True)
            centers=np.flatnonzero(valid);size=round(fs)
            for center in centers[::max(1,len(centers)//8)]:
                f,density=periodogram(piece['bandpass'][center-size//2:center-size//2+size],
                    fs=fs,window='hann',detrend='constant',scaling='density')
                self.assertAlmostEqual(piece['power'][center],integrate(f,density,90.,110.),places=9)
            for stage in ('envelope','rms'):
                wrong=sliding_band_power(piece['x'],piece[stage],fs,low=90.,high=110.)
                self.assertGreater(np.nanmax(np.abs(piece['power']-wrong)),.5)

    def test_short_flat_invalid_and_canceled_data_keep_zero_power_and_missing_windows(self):
        fs=1000.;x=np.arange(500)/fs
        self.assertTrue(np.isnan(sliding_band_power(x,np.ones(len(x)),fs)).all())
        x=np.arange(4000)/fs
        result,warnings=process_emg([dict(x=x,y=np.full(len(x),1200.))],fs,1,200,100,include_power=True)
        self.assertFalse(warnings)
        power=result[0]['power'];valid=np.isfinite(power)
        self.assertTrue(valid.any());np.testing.assert_array_equal(power[valid],np.zeros(valid.sum()))
        with self.assertRaises(InterruptedError):sliding_band_power(x,np.ones(len(x)),fs,cancelled=lambda:True)
        with self.assertRaises(ValueError):sliding_band_power(x,np.ones(len(x)),0)


if __name__=='__main__':unittest.main()
