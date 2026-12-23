from dataclasses import dataclass
import numpy as np
import candles
EC_KINDS = ('EC', 'MC')
READINGS = {'q2_touch_is_not_a_sweep': '', 'tail_close_means_not_beyond_level': '', 'low_first_invalidates': '', 'q3_same_candle_sweeping_both_levels_is_candle_3': '', 'q4_no_age_limit_for_candle_1': '', 'q4_earliest_candle_1_wins': '', 'mc_counts_as_ec': '', 'candle_3_any_colour_any_hour': ''}

@dataclass(frozen=True)
class Dls:
    candle1: int
    candle2: int
    candle3: int
    level: int
    shifts: tuple[int, ...]
    ec: bool

def find_dls(o, h, l, c, complete=None):
    complete = np.ones(len(c), dtype=bool) if complete is None else complete
    inside = candles.inside_flags(h, l)
    completed: list[Dls] = []
    rejections = []
    for i in range(len(c) - 1):
        if inside[i]:
            continue
        level, candle2, shifts = (i, None, [])
        for j in range(i + 1, len(c)):
            if c[j] > h[level]:
                rejections.append(('cancelled', i, j))
                break
            if candle2 is None:
                if l[j] < l[i]:
                    rejections.append(('low_taken_first', i, j))
                    break
                if h[j] > h[level]:
                    candle2 = level = j
            elif l[j] < l[i] <= c[j]:
                if complete[[i, candle2, j]].all():
                    ec = candles.kind(o, h, l, c, j) in EC_KINDS
                    completed.append(Dls(i, candle2, j, level, tuple(shifts), ec))
                else:
                    rejections.append(('incomplete_candle', i, j))
                break
            elif l[j] < l[i]:
                rejections.append(('closed_below_low', i, j))
                break
            elif h[j] > h[level]:
                shifts.append(j)
                level = j
    return (completed, rejections)
