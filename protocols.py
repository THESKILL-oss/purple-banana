import datetime as dt
import functools
from dataclasses import dataclass
import numpy as np
import candles
from scan_result import LogEntry
from spm import find_spms
BUY, NO_ALERT = ('buy', 'no-alert')
READINGS = {'touch_counts_as_taking': '', 'body_close_is_strict': '', 'doji_has_no_colour': '', 'inside_colour': '', 'inside_flip_line': '', 'p4_flip_line': '', 'flip_back': '', 'one_flip_per_week': '', 'flip_needs_closed_day': '', 'rejection_both_sides': '', 'rejection_spm_window': '', 'rejection_invalidations_ignored': '', 'bearish_rejection': '', 'not_implemented_p1_p2': '', 'not_implemented_p4_daily_spm': ''}

@dataclass(frozen=True)
class Bar:
    date: dt.date
    open: float
    high: float
    low: float
    close: float

def _colour(bar: Bar) -> str | None:
    return BUY if bar.close > bar.open else NO_ALERT if bar.close < bar.open else None

def _manipulation(day: Bar, prev: Bar, buy_flip: bool) -> bool:
    sign = 1 if buy_flip else -1
    rows = [(sign * b.open, sign * (b.high if buy_flip else b.low), sign * (b.low if buy_flip else b.high), sign * b.close) for b in (prev, day)]
    o, h, l, c = zip(*rows)
    return candles.kind(o, h, l, c, 1) is not None

def _walk(week_days: list[Bar], prev_of: dict, original: str, up: float, down: float, needs_manipulation: bool):
    state, flip, flips, used = (original, None, [], False)
    for d in week_days:
        if state == original and (not used):
            to_buy = original == NO_ALERT
            passed = d.close > up if to_buy else d.close < down
            if passed and (not needs_manipulation or _manipulation(d, prev_of[d.date], to_buy)):
                state, flip = (BUY if to_buy else NO_ALERT, d)
                flips.append((d.date, state))
        elif state != original and flip is not None:
            back = d.close < flip.low if state == BUY else d.close > flip.high
            if back:
                state, flip, used = (original, None, True)
                flips.append((d.date, state))
    return (state, flips)

def _entry(friday, target, rule, bias, detail):
    return LogEntry(friday, target, 'decision', rule, bias == BUY, bias, detail)

def decide_week(friday: dt.date, weekly: list[Bar], target: dt.date, daily: list[Bar]=()) -> list[LogEntry]:
    if len(weekly) < 2:
        return [LogEntry(friday, target, 'decision', 'no-history', False, NO_ALERT, 'needs two earlier weekly candles')]
    all_daily = tuple(daily)
    daily = [d for d in daily if d.date < target]
    prev_of = {d.date: daily[n - 1] for n, d in enumerate(daily) if n}
    monday = friday - dt.timedelta(days=4)
    week_days = [d for d in daily if d.date >= monday]
    inside = candles.inside_flags([w.high for w in weekly], [w.low for w in weekly])
    last = weekly[-1]
    base_at = len(weekly) - 2
    while inside[base_at]:
        base_at -= 1
    base = weekly[base_at]
    if inside[-1]:
        count = len(weekly) - 1 - base_at
        colour = _colour(base if count == 1 else last)
        if colour is None:
            return [_entry(friday, target, 'protocol-3', NO_ALERT, 'inside weekly candle with a flat colour: no alert')]
        state, flips = _walk(week_days, prev_of, colour, last.high, last.low, False)
        who = 'base candle' if count == 1 else f'last of {count} inside candles'
        side = 'buy' if colour == BUY else 'sell, no alert'
        return _flip_result(friday, target, 'protocol-3', colour, state, flips, f"last weekly candle is inside its base: bias follows the {who}'s colour ({side})", 'daily body close beyond the inside candle')
    if last.close > base.high:
        state, flips = _walk(week_days, prev_of, BUY, last.high, last.low, True)
        return _flip_result(friday, target, 'protocol-4', BUY, state, flips, 'last weekly candle closed by body above the base high: buy', 'daily manipulation candle closing by body beyond last week')
    if last.close < base.low:
        state, flips = _walk(week_days, prev_of, NO_ALERT, last.high, last.low, True)
        return _flip_result(friday, target, 'protocol-4', NO_ALERT, state, flips, 'last weekly candle closed by body below the base low: sell week, no alert', 'daily manipulation candle closing by body beyond last week')
    return _rejection(friday, target, last, base, daily, all_daily)

def _flip_result(friday, target, rule, original, state, flips, text, flip_text):
    if flips:
        text += f'; {len(flips)} flip(s) this week, latest on {flips[-1][0]} ({flip_text})'
    rule_out = rule if state == original else rule + '.flip'
    if state != original:
        text += f": bias is now {('buy' if state == BUY else 'no alert')}"
    return [_entry(friday, target, rule_out, state, text)]

@functools.lru_cache(maxsize=16)
def _daily_spms(all_daily: tuple) -> tuple:
    o, h, l, c = (np.array([getattr(d, k) for d in all_daily], dtype=float) for k in ('open', 'high', 'low', 'close'))
    return tuple(find_spms(o, h, l, c)[0])

def _rejection(friday, target, last, base, daily, all_daily):
    took_high, took_low = (last.high >= base.high, last.low <= base.low)
    if took_high and took_low:
        return [_entry(friday, target, 'protocol-rejection', NO_ALERT, 'weekly candle took both sides of its base and closed inside: no trading this week')]
    if took_high:
        return [_entry(friday, target, 'protocol-rejection', NO_ALERT, 'weekly rejection candle took the base high and closed back inside: sell week, no alert')]
    since = last.date - dt.timedelta(days=4)
    spms = [s for s in _daily_spms(all_daily) if s.signal < len(daily)]
    signal = daily[spms[-1].signal] if spms and spms[-1].direction == 'bullish' else None
    if signal is not None and signal.date >= since:
        return [_entry(friday, target, 'protocol-5', BUY, f'weekly rejection candle took the base low and closed back inside, then a bullish daily SPM signalled on {signal.date}: buy from the next day')]
    return [_entry(friday, target, 'protocol-rejection', NO_ALERT, 'weekly rejection candle took the base low and closed back inside: no trading until a bullish daily SPM')]
