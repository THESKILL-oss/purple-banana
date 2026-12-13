import numpy as np
import pandas as pd
import dls
import no_trade
from scan_result import LogEntry, Signal
from spm import find_spms
from timeframes import during_session
MODELS = {'H2': ('30m', 0.77, 0.83), 'H1': ('15m', 1.04, 0.72)}
TARGET_R = 2.0
READINGS = {'target_is_2r': '', 'confirmation_after_candle_3': '', 'price_reached_candle_2_high': '', 'only_the_latest_event_signals': ''}

def _entry(symbol, timeframe, rule, passed, reason=None, kind='condition', detail='', facts=None):
    return LogEntry(week=None, day=None, kind=kind, rule=rule, passed=passed, bias=None, detail=detail, symbol=symbol, timeframe=timeframe, reason=reason, facts=facts or {})

def _arrays(frame):
    return tuple((frame[k].to_numpy() for k in ('open', 'high', 'low', 'close')))

def _complete(frame):
    return frame['complete'].to_numpy() if 'complete' in frame else None

def check_entry(label, full, closed, confirm_full, confirm_closed, now, symbol, gates, daily=None):
    confirm_tf, r_plain, r_ec = MODELS[label]
    tf = label.lower()
    log = [_entry(symbol, tf, 'dls_readings', True, kind='ambiguity', detail='strictest reading applied where the rules are unclear', facts={'readings': {**dls.READINGS, **READINGS, **no_trade.READINGS}})]
    o, h, l, c = _arrays(closed)
    ts = closed.index
    completed, rejections = dls.find_dls(o, h, l, c, _complete(closed), during_session(closed))
    last = len(c) - 1
    log += [_entry(symbol, tf, 'dls_setup', False, reason=reason, facts={'candle1': ts[k1], 'candle': ts[k]}) for reason, k1, k in rejections if k == last]
    if not completed:
        return ([_entry(symbol, tf, 'dls', False, reason='no_dls'), *log], None)
    best = max(completed, key=lambda d: (d.candle3, -d.candle1))
    facts = {'candle1': ts[best.candle1], 'candle2': ts[best.candle2], 'candle3': ts[best.candle3], 'level_candle': ts[best.level], 'shifts': [ts[s] for s in best.shifts], 'ec': best.ec}
    dls_entry = _entry(symbol, tf, 'dls', True, facts=facts, detail='DLS completed' + (' with an EC as candle 3' if best.ec else ''))
    rules, rejected = no_trade.evaluate(no_trade.ENTRY_RULES, no_trade.EntryContext(o, h, l, c, ts, best, label, daily), symbol, tf)
    if rejected:
        return ([dls_entry, *rules, *log], None)
    stop = float(l[best.candle1:best.candle3 + 1].min())
    level = float(h[best.level])
    end3 = ts[best.candle3] + pd.Timedelta(hours=float(closed['hours'].iloc[best.candle3]))
    if best.ec:
        if best.candle3 != last:
            return ([dls_entry, _entry(symbol, tf, 'entry', False, reason='stale'), *log], None)
        if len(full) <= len(closed):
            return ([dls_entry, _entry(symbol, tf, 'entry', False, reason='next_candle_not_open'), *log], None)
        entry, entry_time = (float(full['open'].iloc[len(closed)]), full.index[len(closed)])
        model, move_r = (f'{label} DLS + EC', r_ec)
        passed = _entry(symbol, tf, 'entry', True, facts={'entry': 'open of the candle after candle 3'}, detail="EC: enter at the next candle's open, no smaller-timeframe confirmation")
    else:
        confirmation = _confirmation(confirm_tf, confirm_closed, end3, level, symbol)
        if confirmation[0] is not None:
            return ([dls_entry, confirmation[0], *log], None)
        entry, entry_time = (confirmation[1], confirmation[2])
        model, move_r = (f'{label} DLS', r_plain)
        passed = confirmation[3]
    if entry <= stop:
        reject = _entry(symbol, tf, 'entry', False, reason='entry_not_above_stop', facts={'entry': entry, 'stop': stop})
        return ([dls_entry, reject, *log], None)
    risk = entry - stop
    signal = Signal(symbol=symbol, model=model, entry=entry, stop=stop, target=entry + TARGET_R * risk, move_stop_r=move_r, move_stop_price=entry + move_r * risk, time=entry_time, log=[*gates, dls_entry, *rules, passed])
    return ([dls_entry, *rules, passed, *log], signal)

def _confirmation(timeframe, closed, end3, level, symbol):
    fail = lambda reason, **facts: (_entry(symbol, timeframe, 'confirmation', False, reason=reason, facts=facts), None, None, None)
    if closed.empty:
        return fail('no_confirmation_candles')
    o, h, l, c = _arrays(closed)
    ts = closed.index
    spms, _ = find_spms(o, h, l, c, _complete(closed))
    if not spms or spms[-1].direction != 'bullish':
        return fail('no_spm')
    spm = spms[-1]
    if spm.signal != len(c) - 1 or ts[spm.signal] < end3:
        return fail('no_spm_after_candle_3' if ts[spm.signal] < end3 else 'stale')
    after = ts >= end3
    if h[after].max() >= level:
        return fail('price_reached_candle_2_high', level=level)
    end = ts[spm.signal] + pd.Timedelta(hours=float(closed['hours'].iloc[spm.signal]))
    ok = _entry(symbol, timeframe, 'confirmation', True, facts={'candle1': ts[spm.candle1], 'candle2': ts[spm.candle2], 'signal': ts[spm.signal]}, detail="bullish SPM closed before price reached candle 2's high: enter at its close")
    return (None, float(c[spm.signal]), end, ok)
