"""Store a saved spike sort as its spike positions and cluster numbers, and cut the waveforms from the recording again.

The waveforms are copies of samples in the recording, so they need not travel with it. An archive is only used when it
gives back the same times and waveforms, bit by bit. Any other sort is exported whole."""

import io
import json
import struct
import zipfile
import zlib

import numpy as np

import alpha_reader as reader
from spike_sorting import channel_identity


# What a damaged sort, or a recording that does not fit it, can raise.
UNUSABLE = (OSError, EOFError, ValueError, KeyError, IndexError, TypeError, AttributeError, StopIteration, struct.error,
            zipfile.BadZipFile, zlib.error)


def load(events):
    with np.load(io.BytesIO(events), allow_pickle=False) as data:
        return {name: data[name] for name in data.files}


def is_compact(events):
    try:
        with np.load(io.BytesIO(events), allow_pickle=False) as data:
            return 'steps' in data.files
    except UNUSABLE:
        return False   # a damaged sort stays as it was saved


def cut(paths, channel_key, fs, run_indices, sample_indices):
    """Times and waveforms at these positions in the recording."""
    views, _ = reader.recordings([*paths])
    channel = next(c for view in views for c in view.channels if channel_identity(c) == channel_key)
    pieces = reader.read_channel(channel, 0, 1e12)
    before, after = max(1, round(.0005 * fs)), max(1, round(.001 * fs))
    times = np.empty(len(sample_indices))
    waveforms = np.empty((len(sample_indices), before + after + 1))
    for run in np.unique(run_indices):
        spikes = run_indices == run
        at = sample_indices[spikes]
        x, y = pieces[run]['x'], np.asarray(pieces[run]['y'], dtype=np.float64)
        if len(at) and (at.min() < before or at.max() + after >= len(y)):
            raise ValueError('A saved spike lies outside its recording.')
        times[spikes] = x[at]
        waveforms[spikes] = y[at[:, None] + np.arange(-before, after + 1)]
    return times, waveforms


def features(waveforms):
    """The two PCA features that sort_channel gives these waveforms."""
    from sklearn.decomposition import PCA
    centered = waveforms - waveforms.mean(axis=1, keepdims=True)
    result = np.zeros((len(waveforms), 2))
    if len(waveforms) >= 3 and np.any(np.ptp(centered, axis=0) > 0):
        fit = np.sort(np.random.default_rng(0).choice(len(waveforms), min(10000, len(waveforms)), replace=False))
        result = PCA(n_components=2, svd_solver='full').fit(centered[fit]).transform(centered)
    return result


def compact(events, paths, channel_key, fs, parameters):
    """The small archive of a sort, or the sort unchanged when the recording does not give back exactly the same."""
    try:
        saved = load(events)
        if json.loads(parameters).get('filtering'):
            return events
        times, waveforms = cut(paths, channel_key, fs, saved['run_indices'], saved['sample_indices'])
        if not (np.array_equal(times, saved['times']) and np.array_equal(waveforms, saved['waveforms'])):
            return events
        if saved['labels'].min() < 0 or max(saved['labels'].max(), saved['run_indices'].max()) > 255:
            return events
        steps = np.diff(saved['sample_indices'], prepend=0)
        if np.abs(steps).max() > np.iinfo(np.int32).max:
            return events
    except UNUSABLE:
        return events
    output = io.BytesIO()
    np.savez_compressed(output, labels=saved['labels'].astype(np.uint8), steps=steps.astype(np.int32),
                        run_indices=saved['run_indices'].astype(np.uint8))
    return output.getvalue()


def restore(events, paths, channel_key, fs):
    """The full sort that compact() was given."""
    small = load(events)
    run_indices = small['run_indices'].astype(np.int32)
    sample_indices = np.cumsum(small['steps'], dtype=np.int64)
    times, waveforms = cut(paths, channel_key, fs, run_indices, sample_indices)
    output = io.BytesIO()
    np.savez_compressed(output, times=times, labels=small['labels'].astype(np.int32), waveforms=waveforms,
                        features=features(waveforms), run_indices=run_indices, sample_indices=sample_indices)
    return output.getvalue()


def selected_times(events, cluster):
    """Spike times of one cluster in seconds, to the microsecond. None when the saved sort is damaged."""
    try:
        saved = load(events)
        return saved['times'][saved['labels'] == cluster].round(6).tolist()
    except UNUSABLE:
        return None
