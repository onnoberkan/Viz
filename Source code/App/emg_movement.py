"""Find movement in one EMG channel from the signal alone, and tell tremor from voluntary movement.

Movement is judged by how strong the EMG is:
1. Filter: 20-450 Hz zero-phase Butterworth, and notches at 60 Hz and its harmonics. The 20 Hz corner, which removes
   movement artifact, is the one De Luca et al. (2010, doi:10.1016/j.jbiomech.2010.01.027) recommend. The slope is steeper.
2. Level: the linear envelope, which is the rectified trace after a 1 Hz zero-phase low-pass. Bursts under 0.5 s with
   0.75 s of quiet on both sides are taken out first, because a low-pass would smear them into movement.
3. Threshold: Otsu's method (1979) on the log level, so each channel sets its own split between quiet and active.
   If the two sides differ by less than 4 dB there is no clear movement, and there is no threshold.
4. Movement: the level is over the threshold for at least 1 s. Pauses under 1 s are closed.

Tremor is judged by its rhythm, whatever its strength:
5. In the 6 s around each moment, the autocorrelation of the rectified trace shows how well the bursts repeat 3 to 8
   times a second: 0 is no rhythm and 1 a perfect one. Both the next burst and the one after it have to match, and
   better than bursts at a faster or a slower rate do.
6. Tremor is a stretch of at least 5 s where the match stays over 0.1 and averages over 0.25. The bursts have to be
   large as well, varying by at least 2.5 dB (SD), because quiet muscle can carry a faint rhythm.
7. All other movement is voluntary.

Cautious keeps only the movement that clearly stands out, because weak EMG is hard to judge by eye as well:
8. Voluntary movement is unclear when its typical level (median) is less than 8 dB, or 2.5 times, over that of the
   channel's rest, or when the channel has no rest to compare it with. Unclear is neither rest nor movement. On 38
   patients that were not used to choose the 8 dB, this cut the hand-marked rest that Auto calls movement from 6.1 to
   1.3 %, and the reviewed movement that Auto finds from 89 to 65 %.
A channel whose level barely changes has no threshold and gets no spans. Its EMG alone cannot tell rest from a steady
contraction.

The leading channel of a recording has the most voluntary movement: at least 5 s, and at least twice as much as any
other channel. Otherwise the lead is unclear. The rule uses the EMG only, never the neuron or the ECoG. It does not say
which side of the body the electrodes were on.

The settings come from spans typed by hand.
"""

from dataclasses import dataclass
import math

import numpy as np
from scipy import ndimage, signal

BAND = (20., 450.)
MAINS = 60.
RATE = 100                    # Samples a second of the rectified trace. All later steps use it.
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
CLEAR_DB = 8.
# Whole-number samples are off by a quarter on average. It keeps flat stretches finite.
ROUNDING = .25


@dataclass(frozen=True)
class Movement:
    pieces: list              # The filtered trace, as x and y arrays.
    levels: list              # Its linear envelope, as x and y arrays.
    spans: list               # [start, end, 'rest', 'tremor' or 'voluntary'], or [] when nothing stands out.
    threshold: float | None   # The level above which the channel counts as active, in the units of the trace.
    cautious: list            # The same spans, with weak voluntary movement as 'unclear'.


def filtered(y, fs):
    y = np.asarray(y, dtype=float)
    top = min(BAND[1], .45*fs)
    if len(y) < fs or top <= BAND[0]:return None
    y = signal.sosfiltfilt(signal.butter(4, (BAND[0], top), 'bandpass', fs=fs, output='sos'), y - np.median(y))
    for line in np.arange(MAINS, top, MAINS):
        y = signal.filtfilt(*signal.iirnotch(line, line/4, fs), y)
    return y


def rectified(y, fs):
    """The mean size of the trace in each hundredth of a second."""
    edges = np.minimum(np.round(np.arange(int(len(y)/fs*RATE) + 1)*fs/RATE).astype(int), len(y))
    return np.diff(np.concatenate(([0.], np.cumsum(np.abs(y))))[edges])/np.maximum(np.diff(edges), 1)


def runs(mask):
    return np.flatnonzero(np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))).reshape(-1, 2)


def tidy(mask, pause, shortest=0.):
    """Close pauses between runs, then drop short runs. Both in seconds."""
    mask = mask.copy()
    for a, b in runs(~mask):
        if a > 0 and b < len(mask) and b - a < pause*RATE:mask[a:b] = True
    for a, b in runs(mask):
        if b - a < shortest*RATE:mask[a:b] = False
    return mask


def without_blips(size):
    """Bursts too short for movement, with quiet on both sides, are replaced by the usual size around them."""
    step = 5;smooth = np.convolve(size, np.ones(step)/step, 'same')
    usual = ndimage.median_filter(smooth[::step], round(AROUND*RATE/step) | 1, mode='mirror')
    usual = np.interp(np.arange(len(size)), np.arange(len(usual))*step, usual);out = size.copy()
    for a, b in runs(tidy(smooth > BLIP_RATIO*usual + ROUNDING, BLIP_ALONE)):
        if b - a <= BLIP*RATE:part = slice(max(a - step, 0), b + step);out[part] = usual[part]
    return out


def level(size):
    """The log of the linear envelope."""
    # A Gaussian low-pass, 6 dB down at SMOOTH_HZ. Others dip below zero after a strong burst.
    spread = math.sqrt(2*math.log(2))/(2*math.pi*SMOOTH_HZ)
    return np.log(ndimage.gaussian_filter1d(without_blips(size), spread*RATE) + ROUNDING)


def split(values):
    """Otsu's threshold, or None when the two sides are too alike."""
    x = np.sort(values);n = len(x)
    if n < 3:return None
    count = np.arange(1, n);total = np.cumsum(x)
    low, high = total[:-1]/count, (total[-1] - total[:-1])/(n - count)
    i = int(np.argmax(count*(n - count)*(high - low)**2))
    if (high[i] - low[i])*20/math.log(10) <= SEPARATION_DB:return None
    return float(x[i] + x[i+1])/2


def rhythm(size):
    """How well the bursts around each moment repeat at tremor rates, 0 to 1. It is 0 where they are small."""
    # The log keeps one large burst from deciding the result.
    x = np.log(np.convolve(size, np.ones(3)/3, 'same') + ROUNDING)
    x = signal.sosfiltfilt(signal.butter(2, (2, 20), 'bandpass', fs=RATE, output='sos'), x);n = len(x)
    step, half = round(TREMOR_STEP*RATE), round(TREMOR_WINDOW*RATE/2)
    center = np.arange(step//2, n + step//2, step);first, last = np.maximum(center - half, 0), np.minimum(center + half, n)
    shortest, longest = int(RATE/TREMOR_HZ[1]), int(RATE/TREMOR_HZ[0])
    match = np.empty((2*longest + 4, len(center)))
    for lag in range(len(match)):
        total = np.concatenate(([0.], np.cumsum(x[lag:]*x[:n-lag])));end = np.maximum(last - lag, first + 1)
        match[lag] = (total[np.minimum(end, n - lag)] - total[np.minimum(first, n - lag)])/(end - first)
    match /= np.maximum(match[0], 1e-12)
    # A repeat is a lag that matches better than the ones on either side of it.
    peaks = np.where((match[1:-1] >= match[:-2]) & (match[1:-1] >= match[2:]), match[1:-1], 0)
    fast, near = peaks[:shortest-1].max(0), peaks[shortest-1:longest]
    lag, near, each = near.argmax(0) + shortest, near.max(0), np.arange(len(center))
    after = np.max([match[2*lag + shift, each] for shift in range(-3, 4)], axis=0)
    # The size is judged over a shorter time, so that tremor ends where its bursts do.
    power = ndimage.uniform_filter1d(x*x, round(TREMOR_SIZE_WINDOW*RATE), mode='nearest')[np.minimum(center, n - 1)]
    large = np.sqrt(np.maximum(power, 0))*20/math.log(10) > TREMOR_DB
    # Faster bursts also match at every second or third one, and slower bursts match better at twice the time.
    tremor = (fast < OTHER_RATE*near) & (OTHER_RATE*after < near)
    return np.repeat(np.clip(np.minimum(near, after), 0, 1)*(large & tremor), step)[:n]


def types(values, threshold, beat):
    """0 for rest, 1 for tremor and 2 for voluntary movement, for each hundredth of a second."""
    strong = values > threshold if threshold is not None else np.zeros(len(values), dtype=bool)
    tremor = tidy(beat > TREMOR_HOLD, TREMOR_PAUSE, TREMOR_SHORTEST)
    for a, b in runs(tremor):
        if beat[a:b].mean() <= TREMOR_MATCH:tremor[a:b] = False
    moving = tidy(tidy(strong, SHORTEST, SHORTEST) | tremor, SHORTEST)
    kinds = np.where(tremor, 1, 2*moving)
    # The two measures do not end at the same moment. What little is left beside a tremor belongs to it.
    for a, b in runs(kinds == 2):
        if b - a < TREMOR_PAUSE*RATE and 1 in (*kinds[max(a - 1, 0):a], *kinds[b:b+1]):kinds[a:b] = 1
    return kinds


def cautious(spans, sizes):
    """The spans, with 'unclear' for voluntary movement that is not CLEAR_DB over rest. sizes holds the log level inside each span."""
    rest = [size for size, (*_, kind) in zip(sizes, spans) if kind == 'rest']
    clear = np.median(np.concatenate(rest)) + CLEAR_DB*math.log(10)/20 if rest else math.inf
    return [[start, end, 'unclear' if kind == 'voluntary' and np.median(size) < clear else kind] for size, (start, end, kind) in zip(sizes, spans)]


def detect(pieces, fs):
    """pieces are alpha_reader.read_channel's, all from one channel."""
    clean, sizes, logs, levels = [], [], [], []
    for piece in pieces:
        y = filtered(piece['y'], fs)
        if y is None:continue
        clean.append(dict(x=piece['x'], y=y.astype(np.float32)));sizes.append(rectified(y, fs));logs.append(level(sizes[-1]))
        # The level is smooth, so every fifth point draws it.
        levels.append(dict(x=float(piece['x'][0]) + (np.arange(0, len(logs[-1]), 5) + .5)/RATE, y=np.exp(logs[-1][::5])))
    threshold = split(np.concatenate(logs)) if logs else None
    spans, inside = [], []
    for piece, size, values in zip(clean, sizes, logs):
        kinds = types(values, threshold, rhythm(size));start, end = float(piece['x'][0]), float(piece['x'][-1])
        # The first and last spans reach the ends of the trace.
        change = np.flatnonzero(np.diff(kinds)) + 1;edges = [start, *(start + change/RATE), end]
        spans += [[float(a), float(b), ('rest', 'tremor', 'voluntary')[kinds[i]]] for a, b, i in zip(edges, edges[1:], [0, *change])]
        inside += np.split(values, change)
    if all(kind == 'rest' for *_, kind in spans):spans = []
    return Movement(clean, levels, spans, None if threshold is None else math.exp(threshold), cautious(spans, inside))


def leading_channel(spans):
    """The channel with clearly the most voluntary movement and, where there is none, why. spans holds the [start, end, kind] lists of each channel."""
    seconds = {key: sum(end - start for start, end, kind in each if kind == 'voluntary') for key, each in spans.items()}
    if len(seconds) < 2:return None, 'Only one EMG channel, so there is nothing to compare.'
    first, second = sorted(seconds, key=seconds.get, reverse=True)[:2]
    if seconds[first] < LEAD_SHORTEST:return None, f'No channel has {LEAD_SHORTEST:.0f} s of voluntary movement.'
    if seconds[first] < LEAD_RATIO*seconds[second]:return None, 'Two channels have similar amounts of voluntary movement.'
    return first, ''
