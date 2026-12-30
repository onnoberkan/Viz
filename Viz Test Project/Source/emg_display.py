"""Additional display curves; never feed these back into EMG analysis."""
import math
import numpy as np
from scipy.ndimage import gaussian_filter1d, maximum_filter1d


UPPER_ENVELOPE_MS=300.


def upper_envelope_display(pieces, fs, window_ms=UPPER_ENVELOPE_MS):
    """A smooth upper outline of the original Hilbert amplitude, per run.

    A centered local maximum spans the nearest odd number of native samples
    to window_ms. A Gaussian smooths that peak outline, with sigma equal to
    one third of the half-window and a radius of exactly the half-window.
    This bounded radius keeps the outline above the input amplitude peaks.
    Reflection stays within each available continuous run. Copies of the
    dictionaries carry the new display array; existing arrays are untouched.
    """
    if not math.isfinite(fs) or fs<=0 or not math.isfinite(window_ms) or window_ms<=0:
        raise ValueError('Upper-envelope display needs a positive sampling rate and smoothing window.')
    size=max(1,round(window_ms*fs/1000.))
    if size%2==0:size+=1
    radius=size//2;result=[]
    for piece in pieces:
        amplitude=np.asarray(piece['envelope'],dtype=float)
        if amplitude.ndim!=1 or amplitude.shape!=np.asarray(piece['x']).shape or not np.isfinite(amplitude).all() or (amplitude<0).any():
            raise ValueError('Upper-envelope display needs matching finite Hilbert-amplitude samples.')
        if radius and len(amplitude):
            peaks=maximum_filter1d(amplitude,size=size,mode='reflect')
            upper=gaussian_filter1d(peaks,sigma=radius/3.,radius=radius,mode='reflect')
            upper=np.maximum(upper,amplitude) # Include peaks even at floating-point roundoff limits.
        else:upper=amplitude.copy()
        result.append({**piece,'upper_envelope':upper})
    return result
