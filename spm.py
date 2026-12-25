from dataclasses import dataclass
import numpy as np
import candles
from scan_result import LogEntry
READINGS = {'touch_counts_as_reached': '', 'close_must_be_strictly_above': '', 'inside_must_be_strictly_inside': '', 'same_candle_new_low_is_candle_2': '', 'wick_touch_after_candle_2_keeps_candle_1': '', 'decline_starts_at_previous_spm_extreme_or_first_candle': ''}

def _entry(symbol, timeframe, rule, passed, reason=None, kind='condition', detail='', facts=None):
    return LogEntry(week=None, day=None, kind=kind, rule=rule, passed=passed, bias=None, detail=detail, symbol=symbol, timeframe=timeframe, reason=reason, facts=facts or {})

@dataclass(frozen=True)
class Spm:
    direction: str
    candle1: int
    candle2: int
    signal: int

def find_spms(o, h, l, c, complete=None):
    complete = np.ones(len(c), dtype=bool) if complete is None else complete
    inside = candles.inside_flags(h, l)
    frames = {direction: tuple((np.asarray(a).tolist() for a in arrays)) for direction, arrays in (('bullish', (o, h, l, c)), ('bearish', (-o, -l, -h, -c)))}
    lowest = dict.fromkeys(frames, (None, 0, 0))
    found = {direction: {} for direction in frames}
    spms: list[Spm] = []
    rejections = []
    for t in range(1, len(c)):
        for direction, (fo, fh, fl, fc) in frames.items():
            start, blocked = _decline_start(direction, spms[-1] if spms else None)
            if start > t - 1:
                continue
            seen, upto, idx2 = lowest[direction]
            if seen != start:
                upto, idx2 = (start + 1, start)
            for i in range(upto, t):
                if fl[i] < fl[idx2]:
                    idx2 = i
            lowest[direction] = (start, t, idx2)
            if fl[t] < fl[idx2]:
                continue
            if idx2 not in found[direction]:
                found[direction][idx2] = _candle1(fo, fh, fc, inside, idx2)
            k1 = found[direction][idx2]
            if k1 is None:
                continue
            if fc[t] > fh[k1] and blocked:
                rejections.append(('alternation', direction, k1, idx2, t))
            elif fc[t] > fh[k1]:
                if not complete[[k1, idx2, t]].all():
                    rejections.append(('incomplete_candle', direction, k1, idx2, t))
                    continue
                spms.append(Spm(direction, k1, idx2, t))
                break
            elif fh[t] > fh[k1]:
                rejections.append(('wick_break_only', direction, k1, idx2, t))
    return (spms, rejections)

def check_spm(bars, symbol, timeframe):
    o, h, l, c = (bars[k].to_numpy() for k in ('open', 'high', 'low', 'close'))
    ts = bars.index
    spms, rejections = find_spms(o, h, l, c, bars['complete'].to_numpy())
    last_spm = spms[-1] if spms else None
    log = [_entry(symbol, timeframe, 'spm_setup', False, reason=reason, facts={'candle1': ts[k1], 'candle2': ts[idx2], 'candle': ts[t]}) for reason, direction, k1, idx2, t in rejections if direction == 'bullish' and t == len(c) - 1]
    readings = _entry(symbol, timeframe, 'spm_readings', True, kind='ambiguity', detail='strictest reading applied where the rules are unclear', facts={'readings': dict(READINGS)})
    if last_spm is None:
        return [_entry(symbol, timeframe, 'spm_bullish', False, reason='no_spm'), *log, readings]
    if last_spm.direction == 'bearish':
        return [_entry(symbol, timeframe, 'spm_bullish', False, reason='latest_spm_is_bearish'), *log, readings]
    return [_entry(symbol, timeframe, 'spm_bullish', True, facts={'candle1': ts[last_spm.candle1], 'candle2': ts[last_spm.candle2], 'signal': ts[last_spm.signal], 'candle2_kind': candles.kind(o, h, l, c, last_spm.candle2), 'candle2_is_swing_low': candles.is_swing_low(l, last_spm.candle2), 'fvg_up_between_candle2_and_signal': candles.has_bullish_fvg(h, l, last_spm.candle2, last_spm.signal)}), *log, readings]

def _decline_start(direction, last_spm):
    if last_spm is None:
        return (0, False)
    if last_spm.direction != direction:
        return (last_spm.candle2 + 1, False)
    return (last_spm.signal + 1, True)

def _candle1(o, h, c, inside, idx2):
    reached = h[idx2]
    for k in range(idx2 - 1, -1, -1):
        high_not_reached = h[k] > reached
        engulfed = c[idx2] > max(o[k], c[k])
        if high_not_reached and (not engulfed) and (not inside[k]):
            return k
        reached = max(reached, h[k])
    return None
