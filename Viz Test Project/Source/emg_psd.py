"""Native-sample, gap-aware spectra for temporary EMG segment comparisons."""
import math
import numpy as np
from scipy.signal import welch

import alpha_reader as reader
from emg_processing import context_seconds, process_emg, trim_pieces, trim_processed, validate_settings


def segment_psds(pieces, fs, start, end, settings, cancelled=lambda: False):
    """Use identical Welch windows for raw and derived stages, without joining runs.

    Input includes surrounding filter context. Only samples in [start, end) enter
    the PSD. Run estimates are weighted by their number of complete Welch windows.
    """
    validate_settings(*settings)
    if not math.isfinite(fs) or fs <= 0:raise ValueError('Invalid EMG sampling rate.')
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        raise ValueError('Select a nonempty time segment.')
    if cancelled():raise InterruptedError('PSD comparison cancelled')
    raw = trim_pieces(pieces, start, end)
    warnings = []
    try:
        processed, warnings = process_emg(pieces, fs, *settings, cancelled=cancelled)
        processed = trim_processed(processed, start, end)
    except ValueError as error:
        processed = [];warnings.append(str(error))
    runs = []
    # process_emg can skip an unsuitable run. Match timestamps rather than zipping.
    for piece in raw:
        x = np.asarray(piece['x'], dtype=float);y = np.asarray(piece['y'], dtype=float)
        if x.ndim != 1 or y.ndim != 1 or len(x) < 8 or x.shape != y.shape or not np.isfinite(y).all() or not np.isfinite(x).all():
            warnings.append('A short or invalid selected run was omitted.');continue
        if not np.allclose(np.diff(x), 1/fs, rtol=1e-5, atol=1e-9):
            warnings.append('A selected run with irregular sampling was omitted.');continue
        derived = next((p for p in processed if np.array_equal(x, p['x'])), None)
        if derived is not None:runs.append(dict(raw=y, **{k:derived[k] for k in ('bandpass','envelope','rms')}))
    if runs:
        if len(runs) != len(raw):warnings.append('Raw and filtered PSDs use only the same successfully processed runs.')
    else:
        # A useful raw PSD remains available when a filter cannot be applied.
        for piece in raw:
            x = np.asarray(piece['x'], dtype=float);y = np.asarray(piece['y'], dtype=float)
            if (x.ndim == y.ndim == 1 and len(x) >= 8 and x.shape == y.shape and np.isfinite(x).all() and np.isfinite(y).all()
                    and np.allclose(np.diff(x), 1/fs, rtol=1e-5, atol=1e-9)):
                runs.append(dict(raw=y))
        if runs:warnings.append('Filtered PSDs unavailable for this selection; showing raw only.')
    if not runs:raise ValueError('No usable samples in this segment. Select a longer recorded interval.')
    nperseg = min(max(8, int(2*fs)), max(len(run['raw']) for run in runs))
    noverlap = nperseg//2;step = nperseg-noverlap
    total_windows = 0;used_samples = 0;used_runs = 0;powers = {};frequencies = None
    for run in runs:
        if cancelled():raise InterruptedError('PSD comparison cancelled')
        count = len(run['raw'])
        if count < nperseg:
            warnings.append('A run shorter than the Welch window was omitted to preserve frequency resolution.');continue
        windows = 1+(count-nperseg)//step
        for name, values in run.items():
            frequencies, power = welch(values, fs=fs, window='hann', nperseg=nperseg,
                noverlap=noverlap, detrend='constant', scaling='density', average='mean')
            if name not in powers:powers[name] = np.zeros_like(power)
            powers[name] += windows*power
        total_windows += windows;used_samples += nperseg+(windows-1)*step;used_runs += 1
    for name in powers:powers[name] /= total_windows
    if nperseg/fs < 1:warnings.append('Short segment: frequency resolution is coarser than 1 Hz.')
    return dict(frequency=frequencies, powers=powers, fs=fs, nperseg=nperseg,
        resolution_hz=fs/nperseg, window_seconds=nperseg/fs, windows=total_windows,
        runs=used_runs, used_seconds=used_samples/fs, warnings=list(dict.fromkeys(warnings)))


def read_segment_psds(channel, start, end, duration, settings, source_cache, wave_cache,
                      cancelled=lambda: False):
    """Read native samples with context, then return compact spectra only."""
    validate_settings(*settings)
    resolved = reader.resolve_channels([channel], source_cache, cancelled)[0]
    padding = context_seconds(settings[0], settings[2])
    pieces = reader.read_channel(resolved, max(0., start-padding), min(duration, end+padding), wave_cache)
    return segment_psds(pieces, channel.fs, start, end, settings, cancelled)
