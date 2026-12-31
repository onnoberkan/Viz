from dataclasses import dataclass
import math

import numpy as np
from scipy import ndimage, signal


BAND = (20., 450.)
MAINS = 60.
RATE = 100
SMOOTH_HZ = 1.
SEPARATION_DB = 4.
SHORTEST = 1.
BLIP, BLIP_ALONE, BLIP_RATIO, AROUND = .5, .75, 3., 3.
TREMOR_HZ = (3., 8.)
TREMOR_WINDOW, TREMOR_STEP = 6., .25
TREMOR_MATCH, TREMOR_HOLD = .25, .1
OTHER_RATE = .8
TREMOR_DB, TREMOR_SIZE_WINDOW = 2.5, 1.
TREMOR_SHORTEST, TREMOR_PAUSE = 5., 2.
LEAD_SHORTEST, LEAD_RATIO = 5., 2.
ROUNDING = .25
KINDS = ('rest', 'tremor', 'voluntary')


@dataclass(frozen=True)
class Movement:
    pieces: list
    levels: list
    spans: list
    threshold: float | None


def filtered(y, fs):
    y = np.asarray(y, dtype=float)
    top = min(BAND[1], .45*fs)
    if len(y) < fs or top <= BAND[0]:
        return None
    y = signal.sosfiltfilt(signal.butter(4, (BAND[0], top), 'bandpass', fs=fs, output='sos'), y - np.median(y))
    for line in np.arange(MAINS, top, MAINS):
        y = signal.filtfilt(*signal.iirnotch(line, line/4, fs), y)
    return y


def rectified(y, fs):
    edges = np.minimum(np.round(np.arange(int(len(y)/fs*RATE) + 1)*fs/RATE).astype(int), len(y))
    return np.diff(np.concatenate(([0.], np.cumsum(np.abs(y))))[edges])/np.maximum(np.diff(edges), 1)


def runs(mask):
    return np.flatnonzero(np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))).reshape(-1, 2)


def tidy(mask, pause, shortest=0.):
    mask = mask.copy()
    for a, b in runs(~mask):
        if a > 0 and b < len(mask) and b - a < pause*RATE:
            mask[a:b] = True
    for a, b in runs(mask):
        if b - a < shortest*RATE:
            mask[a:b] = False
    return mask


def without_blips(size):
    step = 5
    smooth = np.convolve(size, np.ones(step)/step, 'same')
    usual = ndimage.median_filter(smooth[::step], round(AROUND*RATE/step) | 1, mode='mirror')
    usual = np.interp(np.arange(len(size)), np.arange(len(usual))*step, usual)
    out = size.copy()
    for a, b in runs(tidy(smooth > BLIP_RATIO*usual + ROUNDING, BLIP_ALONE)):
        if b - a <= BLIP*RATE:
            part = slice(max(a - step, 0), b + step)
            out[part] = usual[part]
    return out


def level(size):
    spread = math.sqrt(2*math.log(2))/(2*math.pi*SMOOTH_HZ)
    return np.log(ndimage.gaussian_filter1d(without_blips(size), spread*RATE) + ROUNDING)


def split(values):
    x = np.sort(values)
    n = len(x)
    if n < 3:
        return None
    count = np.arange(1, n)
    total = np.cumsum(x)
    low, high = total[:-1]/count, (total[-1] - total[:-1])/(n - count)
    i = int(np.argmax(count*(n - count)*(high - low)**2))
    if (high[i] - low[i])*20/math.log(10) <= SEPARATION_DB:
        return None
    return float(x[i] + x[i+1])/2


def rhythm(size):
    x = np.log(np.convolve(size, np.ones(3)/3, 'same') + ROUNDING)
    x = signal.sosfiltfilt(signal.butter(2, (2, 20), 'bandpass', fs=RATE, output='sos'), x)
    n = len(x)
    step, half = round(TREMOR_STEP*RATE), round(TREMOR_WINDOW*RATE/2)
    center = np.arange(step//2, n + step//2, step)
    first, last = np.maximum(center - half, 0), np.minimum(center + half, n)
    shortest, longest = int(RATE/TREMOR_HZ[1]), int(RATE/TREMOR_HZ[0])
    match = np.empty((2*longest + 4, len(center)))
    for lag in range(len(match)):
        total = np.concatenate(([0.], np.cumsum(x[lag:]*x[:n-lag])))
        end = np.maximum(last - lag, first + 1)
        match[lag] = (total[np.minimum(end, n - lag)] - total[np.minimum(first, n - lag)])/(end - first)
    match /= np.maximum(match[0], 1e-12)
    peaks = np.where((match[1:-1] >= match[:-2]) & (match[1:-1] >= match[2:]), match[1:-1], 0)
    fast, near = peaks[:shortest-1].max(0), peaks[shortest-1:longest]
    lag, near, each = near.argmax(0) + shortest, near.max(0), np.arange(len(center))
    after = np.max([match[2*lag + shift, each] for shift in range(-3, 4)], axis=0)
    power = ndimage.uniform_filter1d(x*x, round(TREMOR_SIZE_WINDOW*RATE), mode='nearest')[np.minimum(center, n - 1)]
    large = np.sqrt(np.maximum(power, 0))*20/math.log(10) > TREMOR_DB
    tremor = (fast < OTHER_RATE*near) & (OTHER_RATE*after < near)
    return np.repeat(np.clip(np.minimum(near, after), 0, 1)*(large & tremor), step)[:n]


def types(values, threshold, beat):
    strong = values > threshold if threshold is not None else np.zeros(len(values), dtype=bool)
    tremor = tidy(beat > TREMOR_HOLD, TREMOR_PAUSE, TREMOR_SHORTEST)
    for a, b in runs(tremor):
        if beat[a:b].mean() <= TREMOR_MATCH:
            tremor[a:b] = False
    moving = tidy(tidy(strong, SHORTEST, SHORTEST) | tremor, SHORTEST)
    kinds = np.where(tremor, 1, 2*moving)
    for a, b in runs(kinds == 2):
        if b - a < TREMOR_PAUSE*RATE and 1 in (*kinds[max(a - 1, 0):a], *kinds[b:b+1]):
            kinds[a:b] = 1
    return kinds


def detect(pieces, fs):
    clean, sizes, logs, levels = [], [], [], []
    for piece in pieces:
        y = filtered(piece['y'], fs)
        if y is None:
            continue
        clean.append(dict(x=piece['x'], y=y.astype(np.float32)))
        sizes.append(rectified(y, fs))
        logs.append(level(sizes[-1]))
        levels.append(dict(x=float(piece['x'][0]) + (np.arange(0, len(logs[-1]), 5) + .5)/RATE,
                           y=np.exp(logs[-1][::5])))
    threshold = split(np.concatenate(logs)) if logs else None
    spans = []
    for piece, size, values in zip(clean, sizes, logs):
        kinds = types(values, threshold, rhythm(size))
        start, end = float(piece['x'][0]), float(piece['x'][-1])
        change = np.flatnonzero(np.diff(kinds)) + 1
        edges = [start, *(start + change/RATE), end]
        spans += [[float(a), float(b), KINDS[kinds[i]]] for a, b, i in zip(edges, edges[1:], [0, *change])]
    if all(kind == 'rest' for *_, kind in spans):
        spans = []
    return Movement(clean, levels, spans, None if threshold is None else math.exp(threshold))


def leading_channel(spans):
    seconds = {key: sum(end - start for start, end, kind in each if kind == 'voluntary') for key, each in spans.items()}
    if len(seconds) < 2:
        return None, 'Only one EMG channel, so there is nothing to compare.'
    first, second = sorted(seconds, key=seconds.get, reverse=True)[:2]
    if seconds[first] < LEAD_SHORTEST:
        return None, f'No channel has {LEAD_SHORTEST:.0f} s of voluntary movement.'
    if seconds[first] < LEAD_RATIO*seconds[second]:
        return None, 'Two channels have similar amounts of voluntary movement.'
    return first, ''
