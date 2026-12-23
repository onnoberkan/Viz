"""Display-only EMG bandpass, analytic amplitude, and moving RMS of that amplitude."""
import math
import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.fft import next_fast_len
from scipy.signal import butter, hilbert, sosfiltfilt
from emg_power import sliding_band_power


def validate_settings(low, high, rms_ms):
    if not all(math.isfinite(value) for value in (low,high,rms_ms)):
        raise ValueError('Use finite filter frequencies and an RMS window.')
    if not 0<low<high:
        raise ValueError('The bandpass must have 0 < low cutoff < high cutoff.')
    if rms_ms<=0:raise ValueError('The RMS window must be greater than zero.')


def context_seconds(low, rms_ms):
    """Use surrounding data to reduce processing artifacts at the displayed span edges."""
    return max(3./low,rms_ms/1000.)


def trim_pieces(pieces, start, end):
    result=[]
    for piece in pieces:
        x=np.asarray(piece['x']);mask=(x>=start)&(x<end)
        if np.any(mask):result.append({**piece,'x':x[mask],'y':np.asarray(piece['y'])[mask]})
    return result


def process_emg(pieces, fs, low=1., high=500., rms_ms=100., cancelled=lambda:False, include_power=False, power_band=(1.,10.)):
    """Process continuous runs independently, retaining native times and amplitude units.

    RMS = sqrt(mean(abs(hilbert(bandpassed))**2)) over a centered moving window.
    Power integrates the bandpassed voltage PSD, before envelope or RMS processing.
    No normalization, amplitude shift, gap interpolation or resampling is performed.
    """
    validate_settings(low,high,rms_ms)
    if not math.isfinite(fs) or fs<=0:raise ValueError('This channel has no valid sampling rate.')
    if high>=fs/2:
        raise ValueError(f'High cutoff must be below {fs/2:g} Hz for this channel (sampling rate {fs:g} Hz).')
    sos=butter(4,[low,high],btype='bandpass',fs=fs,output='sos')
    minimum=3*(2*len(sos)+1)+2
    window=max(1,int(round(rms_ms*fs/1000.)))
    if window%2==0:window+=1
    output=[];warnings=[]
    def check():
        if cancelled():raise InterruptedError('EMG processing cancelled')
    for piece in pieces:
        check();x=np.asarray(piece['x'],dtype=np.float64);y=np.asarray(piece['y'],dtype=np.float64)
        if x.ndim!=1 or y.ndim!=1 or x.shape!=y.shape:
            warnings.append('A run has mismatched time and signal samples; its overlay was skipped.');continue
        if len(y)<max(minimum,window):
            warnings.append('A continuous run is too short for this filter or RMS window; its overlay was skipped.');continue
        if not np.isfinite(y).all() or not np.isfinite(x).all():
            warnings.append('A run contains non-finite samples; its overlay was skipped.');continue
        if not np.allclose(np.diff(x),1./fs,rtol=1e-5,atol=1e-9):
            warnings.append('A run contains a time gap or irregular sampling; its overlay was skipped.');continue
        pad=min(len(y)-1,max(minimum,int(math.ceil(context_seconds(low,rms_ms)*fs))))
        filtered=sosfiltfilt(sos,y-y.mean(),padlen=pad)
        check()
        # Reflect within this run only: neither the transform nor smoothing crosses gaps.
        extra=next_fast_len(len(filtered)+2*pad)-len(filtered)
        before=extra//2
        padded=np.pad(filtered,(before,extra-before),mode='reflect')
        envelope=np.abs(hilbert(padded)[before:before+len(filtered)])
        check()
        rms=np.sqrt(np.maximum(0.,uniform_filter1d(envelope**2,size=window,mode='reflect')))
        signal=dict(x=x,bandpass=filtered,envelope=envelope,rms=rms)
        if include_power:
            try:
                signal['power']=sliding_band_power(x,filtered,fs,cancelled,low=power_band[0],high=power_band[1])
                if not np.isfinite(signal['power']).any():
                    warnings.append('No full centered 1-second window in this run; its power trace is unavailable.')
            except ValueError as error:
                signal['power']=np.full(len(x),np.nan)
                warnings.append(f'Power trace unavailable: {error}')
        output.append(signal)
        if len(y)<math.ceil(3.*fs/low):
            warnings.append('This run contains fewer than three low-cutoff cycles; estimates near its edges may be less reliable.')
    check()
    return output,list(dict.fromkeys(warnings))


def trim_processed(pieces, start, end):
    result=[]
    for piece in pieces:
        mask=(piece['x']>=start)&(piece['x']<end)
        if np.any(mask):result.append({name:values[mask] for name,values in piece.items()})
    return result
