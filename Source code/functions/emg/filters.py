import math

import numpy as np
from scipy.fft import next_fast_len
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, get_window, hilbert, oaconvolve, sosfiltfilt


def validate_power_band(low, high):
    if not all(math.isfinite(value) for value in (low, high)) or not 0 <= low < high:
        raise ValueError('Power range must have finite frequencies with 0 ≤ low < high.')


def band_weights(fs, size, low=1., high=10.):
    validate_power_band(low, high)
    frequencies = np.fft.rfftfreq(size, 1/fs)
    if high > frequencies[-1]:
        raise ValueError(f'Power upper frequency must be at most {frequencies[-1]:g} Hz for this channel '
                         f'(sampling rate {fs:g} Hz).')
    nodes = np.r_[low, frequencies[(frequencies > low) & (frequencies < high)], high]
    widths = np.diff(nodes)/2
    areas = np.r_[widths, 0.] + np.r_[0., widths]
    weights = np.zeros(len(frequencies))
    for node, area in zip(nodes, areas):
        upper = min(max(1, int(np.searchsorted(frequencies, node))), len(frequencies) - 1)
        fraction = (node - frequencies[upper-1])/(frequencies[upper] - frequencies[upper-1])
        weights[upper-1] += area*(1 - fraction)
        weights[upper] += area*fraction
    return weights


def sliding_band_power(x, signal, fs, cancelled=lambda: False, low=1., high=10.):
    x = np.asarray(x, dtype=float)
    signal = np.asarray(signal, dtype=float)
    if not math.isfinite(fs) or fs <= 0:
        raise ValueError('Invalid EMG sampling rate.')
    if x.ndim != 1 or x.shape != signal.shape or not np.isfinite(signal).all():
        raise ValueError('Power requires matching, finite, one-dimensional samples.')
    size = max(4, round(fs))
    weights = band_weights(fs, size, low, high)
    result = np.full(len(x), np.nan)
    if len(x) < size:
        return result
    taper = get_window('hann', size, fftbins=True)
    scale = fs*np.sum(taper*taper)
    values = signal - signal.mean()
    cumulative = np.r_[0., np.cumsum(values, dtype=float)]
    means = (cumulative[size:] - cumulative[:-size])/size
    total = np.zeros(len(means))
    samples = np.arange(size, dtype=float)
    for index in np.flatnonzero(weights > 0):
        if cancelled():
            raise InterruptedError('EMG power calculation cancelled')
        kernel = taper*np.exp(-2j*np.pi*index*samples/size)
        fourier = oaconvolve(values, kernel[::-1], mode='valid') - means*kernel.sum()
        sides = 1. if index == 0 or (size % 2 == 0 and index == size//2) else 2.
        total += weights[index]*sides*(fourier.real**2 + fourier.imag**2)/scale
    centers = np.arange(len(total)) + size//2
    valid = (x[centers] >= x[0] + .5 - 1e-10) & (x[centers] <= x[-1] + 1/fs - .5 + 1e-10)
    result[centers[valid]] = np.maximum(0., total[valid])
    if cancelled():
        raise InterruptedError('EMG power calculation cancelled')
    return result


def validate_settings(low, high, rms_ms):
    if not all(math.isfinite(value) for value in (low, high, rms_ms)):
        raise ValueError('Use finite filter frequencies and an RMS window.')
    if not 0 < low < high:
        raise ValueError('The bandpass must have 0 < low cutoff < high cutoff.')
    if rms_ms <= 0:
        raise ValueError('The RMS window must be greater than zero.')


def context_seconds(low, rms_ms):
    return max(3./low, rms_ms/1000.)


def evenly_sampled(x, fs):
    return np.allclose(np.diff(x), 1./fs, rtol=1e-5, atol=1e-9)


def trim_processed(pieces, start, end):
    result = []
    for piece in pieces:
        mask = (piece['x'] >= start) & (piece['x'] < end)
        if np.any(mask):
            result.append({name: values[mask] for name, values in piece.items()})
    return result


def run_problem(x, y, fs, shortest):
    if x.ndim != 1 or y.ndim != 1 or x.shape != y.shape:
        return 'A run has mismatched time and signal samples; its overlay was skipped.'
    if len(y) < shortest:
        return 'A continuous run is too short for this filter or RMS window; its overlay was skipped.'
    if not np.isfinite(y).all() or not np.isfinite(x).all():
        return 'A run contains non-finite samples; its overlay was skipped.'
    if not evenly_sampled(x, fs):
        return 'A run contains a time gap or irregular sampling; its overlay was skipped.'
    return None


def process_emg(pieces, fs, low=1., high=500., rms_ms=100., cancelled=lambda: False, include_power=False,
                power_band=(1., 10.)):
    validate_settings(low, high, rms_ms)
    if not math.isfinite(fs) or fs <= 0:
        raise ValueError('This channel has no valid sampling rate.')
    if high >= fs/2:
        raise ValueError(f'High cutoff must be below {fs/2:g} Hz for this channel (sampling rate {fs:g} Hz).')
    sos = butter(4, [low, high], btype='bandpass', fs=fs, output='sos')
    minimum = 3*(2*len(sos) + 1) + 2
    window = max(1, int(round(rms_ms*fs/1000.)))
    if window % 2 == 0:
        window += 1
    output = []
    warnings = []

    def check():
        if cancelled():
            raise InterruptedError('EMG processing cancelled')

    for piece in pieces:
        check()
        x = np.asarray(piece['x'], dtype=np.float64)
        y = np.asarray(piece['y'], dtype=np.float64)
        problem = run_problem(x, y, fs, max(minimum, window))
        if problem:
            warnings.append(problem)
            continue
        pad = min(len(y) - 1, max(minimum, int(math.ceil(context_seconds(low, rms_ms)*fs))))
        bandpass = sosfiltfilt(sos, y - y.mean(), padlen=pad)
        check()
        extra = next_fast_len(len(bandpass) + 2*pad) - len(bandpass)
        before = extra//2
        padded = np.pad(bandpass, (before, extra - before), mode='reflect')
        envelope = np.abs(hilbert(padded)[before:before+len(bandpass)])
        check()
        rms = np.sqrt(np.maximum(0., uniform_filter1d(envelope**2, size=window, mode='reflect')))
        stages = dict(x=x, bandpass=bandpass, envelope=envelope, rms=rms)
        if include_power:
            try:
                stages['power'] = sliding_band_power(x, bandpass, fs, cancelled, *power_band)
                if not np.isfinite(stages['power']).any():
                    warnings.append('No full centered 1-second window in this run; its power trace is unavailable.')
            except ValueError as error:
                stages['power'] = np.full(len(x), np.nan)
                warnings.append(f'Power trace unavailable: {error}')
        output.append(stages)
        if len(y) < math.ceil(3.*fs/low):
            warnings.append('This run contains fewer than three low-cutoff cycles; '
                            'estimates near its edges may be less reliable.')
    check()
    return output, list(dict.fromkeys(warnings))
