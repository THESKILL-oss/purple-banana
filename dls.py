from dataclasses import dataclass
import numpy as np
import candles
EC_KINDS = ('EC', 'MC')
READINGS = {'q2_touch_is_not_a_sweep': '', 'tail_close_means_not_beyond_level': '', 'low_first_invalidates': '', 'q3_same_candle_sweeping_both_levels_is_candle_3': '', 'q4_no_age_limit_for_candle_1': '', 'q4_earliest_candle_1_wins': '', 'mc_counts_as_ec': '', 'lowest_sweep_is_the_ec': '', 'candle_3_must_close_green': '', 'pattern_candles_need_an_open_market': '', 'fresh_low_ignores_the_sweep_sequence': ''}

@dataclass(frozen=True)
class Dls:
    candle1: int
    candle2: int
    candle3: int
    level: int
    shifts: tuple[int, ...]
    ec: bool
    earlier_sweeps: tuple[int, ...] = ()

def find_dls(o, h, l, c, complete=None, market_open=None):
    complete = np.ones(len(c), dtype=bool) if complete is None else complete
    market_open = np.ones(len(c), dtype=bool) if market_open is None else market_open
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
            if h[j] > h[level]:
                if candle2 is None:
                    if l[j] < l[i]:
                        rejections.append(('low_taken_first', i, j))
                        break
                    candle2 = j
                    level = j
                elif l[j] < l[i] <= c[j]:
                    _sweeps(o, h, l, c, complete, market_open, i, candle2, j, level, shifts, completed, rejections)
                    break
                else:
                    shifts.append(j)
                    level = j
            elif candle2 is None:
                if l[j] < l[i]:
                    rejections.append(('low_taken_first', i, j))
                    break
            elif l[j] < l[i]:
                _sweeps(o, h, l, c, complete, market_open, i, candle2, j, level, shifts, completed, rejections)
                break
    return (completed, rejections)

def _sweeps(o, h, l, c, complete, market_open, i, candle2, first, level, shifts, completed, rejections):
    lowest, sweeps, found = (l[i], [], False)
    for j in range(first, len(c)):
        if c[j] > h[level]:
            return
        took_level = h[j] > h[level]
        if l[j] >= lowest or (took_level and c[j] < l[i]):
            if took_level:
                shifts, level = ([*shifts, j], j)
            continue
        if c[j] < l[i]:
            if not found:
                rejections.append(('closed_below_low', i, j))
            return
        lowest = l[j]
        if c[j] <= o[j]:
            rejections.append(('candle_3_not_green', i, j))
        elif not complete[[i, candle2, j]].all():
            rejections.append(('incomplete_candle', i, j))
        elif not market_open[[i, candle2, *shifts, j]].all():
            rejections.append(('outside_market_hours', i, j))
        else:
            ec = candles.kind(o, h, l, c, j) in EC_KINDS
            if ec or not found:
                completed.append(Dls(i, candle2, j, level, tuple(shifts), ec, tuple(sweeps)))
                found = True
            if ec:
                return
        sweeps.append(j)
        if took_level:
            shifts, level = ([*shifts, j], j)
