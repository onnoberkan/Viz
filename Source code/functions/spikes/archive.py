import io
import json
import struct
import zipfile
import zlib

import numpy as np

from functions.recordings import reader
from functions.spikes.sorting import channel_identity, pca_features, waveform_window


DAMAGED_SORT_ERRORS = (OSError, EOFError, ValueError, KeyError, IndexError, TypeError, AttributeError, StopIteration,
                       struct.error, zipfile.BadZipFile, zlib.error)


def load(events):
    with np.load(io.BytesIO(events), allow_pickle=False) as data:
        return {name: data[name] for name in data.files}


def is_compact(events):
    try:
        with np.load(io.BytesIO(events), allow_pickle=False) as data:
            return 'steps' in data.files
    except DAMAGED_SORT_ERRORS:
        return False


def cut(paths, channel_key, fs, run_indices, sample_indices):
    views, _ = reader.recordings([*paths])
    channel = next(c for view in views for c in view.channels if channel_identity(c) == channel_key)
    pieces = reader.read_channel(channel, 0, 1e12)
    before, after = waveform_window(fs)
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
    return pca_features(waveforms, np.random.default_rng(0))[0]


def compact(events, paths, channel_key, fs, parameters):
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
    except DAMAGED_SORT_ERRORS:
        return events
    output = io.BytesIO()
    np.savez_compressed(output, labels=saved['labels'].astype(np.uint8), steps=steps.astype(np.int32),
                        run_indices=saved['run_indices'].astype(np.uint8))
    return output.getvalue()


def restore(events, paths, channel_key, fs):
    small = load(events)
    run_indices = small['run_indices'].astype(np.int32)
    sample_indices = np.cumsum(small['steps'], dtype=np.int64)
    times, waveforms = cut(paths, channel_key, fs, run_indices, sample_indices)
    output = io.BytesIO()
    np.savez_compressed(output, times=times, labels=small['labels'].astype(np.int32), waveforms=waveforms,
                        features=features(waveforms), run_indices=run_indices, sample_indices=sample_indices)
    return output.getvalue()


def selected_times(events, cluster):
    try:
        saved = load(events)
        return saved['times'][saved['labels'] == cluster].round(6).tolist()
    except DAMAGED_SORT_ERRORS:
        return None
