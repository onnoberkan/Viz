"""A centered one-second Hilbert-envelope power trace in an adjustable frequency band."""
import math
import numpy as np
from scipy.signal import get_window, oaconvolve


def validate_power_band(low, high):
    if not all(math.isfinite(value) for value in (low,high)) or not 0<=low<high:
        raise ValueError('Power range must have finite frequencies with 0 ≤ low < high.')


def band_weights(fs, size, low=1., high=10.):
    """Trapezoidal integration of linearly interpolated one-sided PSD from low to high."""
    validate_power_band(low,high)
    frequencies=np.fft.rfftfreq(size,1/fs)
    if high>frequencies[-1]:
        raise ValueError(f'Power upper frequency must be at most {frequencies[-1]:g} Hz for this channel (sampling rate {fs:g} Hz).')
    nodes=np.r_[low,frequencies[(frequencies>low)&(frequencies<high)],high]
    widths=np.diff(nodes)/2;areas=np.r_[widths,0.]+np.r_[0.,widths]
    weights=np.zeros(len(frequencies))
    for point,area in zip(nodes,areas):
        upper=min(max(1,int(np.searchsorted(frequencies,point))),len(frequencies)-1)
        fraction=(point-frequencies[upper-1])/(frequencies[upper]-frequencies[upper-1])
        weights[upper-1]+=area*(1-fraction);weights[upper]+=area*fraction
    return weights


def envelope_band_power(x, envelope, fs, cancelled=lambda:False, low=1., high=10.):
    """Native-sample sliding Hann periodograms, integrated over exactly low–high Hz.

    Equivalent to scipy.signal.periodogram(window, fs, window='hann',
    detrend='constant', scaling='density') for every centered one-second window.
    FFT convolution computes only the frequency bins needed for the integral;
    no full spectrogram, temporal downsampling or gap interpolation is used.
    Missing full windows, including the first/last 0.5 s of a run, remain NaN.
    """
    x=np.asarray(x,dtype=float);envelope=np.asarray(envelope,dtype=float)
    if not math.isfinite(fs) or fs<=0:raise ValueError('Invalid EMG sampling rate.')
    if x.ndim!=1 or x.shape!=envelope.shape or not np.isfinite(envelope).all():
        raise ValueError('Power requires matching, finite, one-dimensional samples.')
    size=max(4,round(fs));weights=band_weights(fs,size,low,high)
    result=np.full(len(x),np.nan)
    if len(x)<size:return result
    taper=get_window('hann',size,fftbins=True);normalizer=fs*np.sum(taper*taper)
    # A constant shift cancels in local detrending and improves cumulative-sum accuracy.
    values=envelope-envelope.mean()
    cumulative=np.r_[0.,np.cumsum(values,dtype=float)]
    means=(cumulative[size:]-cumulative[:-size])/size
    total=np.zeros(len(means));samples=np.arange(size,dtype=float)
    for index in np.flatnonzero(weights>0):
        if cancelled():raise InterruptedError('EMG power calculation cancelled')
        kernel=taper*np.exp(-2j*np.pi*index*samples/size)
        fourier=oaconvolve(values,kernel[::-1],mode='valid')-means*kernel.sum()
        factor=1. if index==0 or (size%2==0 and index==size//2) else 2.
        total+=weights[index]*factor*(fourier.real**2+fourier.imag**2)/normalizer
    left=size//2;centers=np.arange(len(total))+left
    valid=(x[centers]>=x[0]+.5-1e-10)&(x[centers]<=x[-1]+1/fs-.5+1e-10)
    result[centers[valid]]=np.maximum(0.,total[valid])
    if cancelled():raise InterruptedError('EMG power calculation cancelled')
    return result


def normalize_recording_power(pieces, fs, cancelled=lambda:False):
    """Normalize by the integral of the whole-recording mean sliding-window PSD, minus 1.

    Spectral integration and averaging commute: averaging the absolute local
    band powers equals integrating the mean PSD of every valid native-center
    one-second Hann window. This is a maximally overlapping Welch estimate,
    without constructing its full spectrogram. Weight runs by valid window count.
    `pieces` must cover the whole recording, before cropping. Never join gaps.
    """
    total=0.;count=0;peak=0.
    for piece in pieces:
        if cancelled():raise InterruptedError('EMG power normalization cancelled')
        envelope=piece['envelope'];peak=max(peak,float(np.max(np.abs(envelope),initial=0.)))
        power=piece['power'];valid=np.isfinite(power)
        total+=float(np.sum(power[valid]));count+=int(valid.sum())
    reference=total/count if count else 0.
    warnings=[]
    if not math.isfinite(reference) or reference<=(100*np.finfo(float).eps*max(peak,1.))**2:
        warnings.append('Whole-recording envelope power in the selected frequency range is zero, negligible or unavailable; normalized power cannot be shown.')
        for piece in pieces:piece['power'][:]=np.nan
        return None,warnings
    for piece in pieces:piece['power']=piece['power']/reference-1.
    return reference,warnings
