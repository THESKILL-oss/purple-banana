def sweeps_previous_low(l, i):
    return l[i] < l[i - 1]

def kind(o, h, l, c, i):
    if not sweeps_previous_low(l, i):
        return None
    if c[i] > h[i - 1]:
        return 'MC'
    if c[i] > o[i - 1]:
        return 'EC'
    if c[i] >= l[i - 1]:
        return 'RC'
    return None

def is_swing_low(l, i):
    return bool(l[i] < l[i - 1] and l[i] < l[i + 1])

def is_swing_high(h, i):
    return bool(h[i] > h[i - 1] and h[i] > h[i + 1])

def has_bullish_fvg(h, l, first, last):
    return bool(any((l[i + 1] > h[i - 1] for i in range(first + 1, last))))

def inside_flags(h, l, touch_counts_as_taking=True):
    flags = [False] * len(h)
    base = 0
    for i in range(1, len(h)):
        if touch_counts_as_taking:
            inside = h[i] < h[base] and l[i] > l[base]
        else:
            inside = h[i] <= h[base] and l[i] >= l[base]
        if inside:
            flags[i] = True
        else:
            base = i
    return flags
