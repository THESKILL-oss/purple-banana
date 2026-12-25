import datetime as dt
import functools
from dataclasses import dataclass
import numpy as np
import candles
from scan_result import LogEntry
from spm import find_spms
BUY, NO_ALERT = ('buy', 'no-alert')
READINGS = {'touch_counts_as_taking': '', 'body_close_is_strict': '', 'doji_has_no_colour': '', 'inside_colour': '', 'inside_rejection_not_separate': '', 'inside_flip_line': '', 'p4_flip_line': '', 'flip_back': '', 'flips_repeat_in_p3_only': '', 'flip_needs_closed_day': '', 'rejection_both_sides': '', 'rejection_spm_window': '', 'rejection_top_needs_bearish_spm': '', 'rejection_invalidations': '', 'not_implemented_p2': '', 'p1_wave': '', 'p1_gaps': '', 'p1_reached': '', 'p1_swing': '', 'p1_spm': '', 'p1_protected_low': '', 'p1_window': '', 'p1_wins': '', 'p4_daily_spm': ''}

@dataclass(frozen=True)
class Bar:
    date: dt.date
    open: float
    high: float
    low: float
    close: float

def _colour(bar: Bar) -> str | None:
    return BUY if bar.close > bar.open else NO_ALERT if bar.close < bar.open else None

def _manipulation(day: Bar, prev: Bar, buy_flip: bool) -> str | None:
    sign = 1 if buy_flip else -1
    rows = [(sign * b.open, sign * (b.high if buy_flip else b.low), sign * (b.low if buy_flip else b.high), sign * b.close) for b in (prev, day)]
    o, h, l, c = zip(*rows)
    return candles.kind(o, h, l, c, 1)

def _walk(week_days: list[Bar], prev_of: dict, original: str, up: float, down: float, needs_manipulation: bool, repeats: bool=False):
    state, flip, flips, used = (original, None, [], False)
    for d in week_days:
        if flip is None:
            if used:
                continue
            to_buy = original == NO_ALERT
            passed = d.close > up if to_buy else d.close < down
            if passed and (not needs_manipulation or _manipulation(d, prev_of[d.date], to_buy) == 'MC'):
                state, flip = (BUY if to_buy else NO_ALERT, d)
                flips.append((d.date, state))
        elif d.close < flip.low if state == BUY else d.close > flip.high:
            state = NO_ALERT if state == BUY else BUY
            flip, used = (d if repeats else None, True)
            flips.append((d.date, state))
    return (state, flips)

def _entry(friday, target, rule, bias, detail):
    return LogEntry(friday, target, 'decision', rule, bias == BUY, bias, detail)

def _weekly_fvg(weekly: list[Bar], daily: list[Bar], all_daily: tuple, monday: dt.date) -> str | None:
    high, low = ([w.high for w in weekly], [w.low for w in weekly])
    middles = range(1, len(weekly) - 1)
    tops = [i for i in middles if candles.is_swing_high(high, i)]
    start = next((i for i in reversed(middles) if candles.is_swing_low(low, i) and tops and (i < tops[-1])), None)
    if start is None:
        return None
    end = next((i for i in tops if i > start))
    gaps = [(high[i - 1], low[i + 1]) for i in range(start + 1, end) if low[i + 1] > high[i - 1]]
    live = [(bottom, top) for bottom, top in gaps if all((w.close >= bottom for w in weekly[end + 1:]))]
    half = (low[start] + high[end]) / 2
    if not live:
        return None

    def reached(day: Bar, zones: list) -> bool:
        return any((day.low <= top and day.high >= bottom for bottom, top in zones))

    def in_discount(day: Bar) -> bool:
        return day.low < half and reached(day, [gap for gap in live if gap[0] < half])
    confirms_spm = in_discount if len(gaps) > 2 else lambda day: reached(day, live)
    spms = {s.signal: s for s in _spms_before(daily, all_daily)}
    lows = [d.low for d in daily]
    first = next((n for n, d in enumerate(daily) if d.date > weekly[end].date), len(daily))
    swing_allowed, protected, swing_at, spm_at = (len(gaps) <= 2, None, None, None)
    for n in range(first, len(daily)):
        if protected is not None and lows[n] < protected:
            swing_allowed, protected, swing_at, spm_at = (False, None, None, None)
        middle = n - 1
        if swing_allowed and middle >= first and candles.is_swing_low(lows, middle) and in_discount(daily[middle]):
            protected, swing_at = (lows[middle], n)
        if n in spms and spms[n].direction == 'bearish':
            spm_at = None
        elif n in spms and any((confirms_spm(d) for d in daily[max(first, spms[n].candle1):n + 1])):
            spm_at = n
    confirmed = max((n for n in (swing_at, spm_at) if n is not None), default=None)
    if confirmed is None or (confirmed + 1 < len(daily) and daily[confirmed + 1].date < monday):
        return None
    what = 'bullish daily SPM' if confirmed == spm_at else 'daily swing low'
    return f'price reached a weekly FVG and a {what} confirmed on {daily[confirmed].date}: buy from the next day'

def decide_week(friday: dt.date, weekly: list[Bar], target: dt.date, daily: list[Bar]=()) -> list[LogEntry]:
    if len(weekly) < 2:
        return [LogEntry(friday, target, 'decision', 'no-history', False, NO_ALERT, 'needs two earlier weekly candles')]
    all_daily = daily if isinstance(daily, Days) else Days(daily)
    daily = [d for d in daily if d.date < target]
    prev_of = {d.date: daily[n - 1] for n, d in enumerate(daily) if n}
    monday = friday - dt.timedelta(days=4)
    weekly_fvg = _weekly_fvg(weekly, daily, all_daily, monday)
    if weekly_fvg:
        return [_entry(friday, target, 'protocol-1', BUY, weekly_fvg)]
    week_days = [d for d in daily if d.date >= monday]
    inside = candles.inside_flags([w.high for w in weekly], [w.low for w in weekly])
    last = weekly[-1]
    base_at = len(weekly) - 2
    while inside[base_at]:
        base_at -= 1
    base, previous = (weekly[base_at], weekly[-2])
    if inside[-1]:
        count = len(weekly) - 1 - base_at
        if count == 1:
            colour = _colour(base)
            who, flat = ("base candle's colour", 'inside weekly candle with a flat colour: no alert')
        else:
            colour = BUY if last.close > previous.high else NO_ALERT if last.close < previous.low else None
            who = f'body close of the last of {count} inside candles beyond the previous one'
            flat = f'{count} inside weekly candles and no body close beyond the previous one: no trading'
        if colour is None:
            return [_entry(friday, target, 'protocol-3', NO_ALERT, flat)]
        state, flips = _walk(week_days, prev_of, colour, last.high, last.low, False, repeats=True)
        side = 'buy' if colour == BUY else 'sell, no alert'
        return _flip_result(friday, target, 'protocol-3', colour, state, flips, f'last weekly candle is inside its base: bias follows the {who} ({side})', 'daily body close beyond the line')
    if last.close > previous.high or last.close < previous.low:
        original = BUY if last.close > previous.high else NO_ALERT
        state, flips = _walk(week_days, prev_of, original, last.high, last.low, True)
        text = "last weekly candle closed by body above the previous week's high: buy" if original == BUY else "last weekly candle closed by body below the previous week's low: sell week, no alert"
        entry, = _flip_result(friday, target, 'protocol-4', original, state, flips, text, 'daily manipulation candle closing by body beyond last week')
        spms = _spms_before(daily, all_daily)
        if state == BUY and spms and (spms[-1].direction == 'bearish'):
            signalled = daily[spms[-1].signal].date
            if signalled > flips[-1][0] if flips else signalled >= last.date - dt.timedelta(days=4):
                return [_entry(friday, target, 'protocol-4.daily-spm', NO_ALERT, f'{entry.detail}; stopped by the bearish daily SPM of {signalled}: no alert')]
        return [entry]
    return _rejection(friday, target, last, previous, daily, all_daily, week_days, prev_of)

def _flip_result(friday, target, rule, original, state, flips, text, flip_text):
    if flips:
        text += f'; {len(flips)} flip(s) this week, latest on {flips[-1][0]} ({flip_text})'
    rule_out = rule if state == original else rule + '.flip'
    if state != original:
        text += f": bias is now {('buy' if state == BUY else 'no alert')}"
    return [_entry(friday, target, rule_out, state, text)]

class Days(tuple):

    @functools.cached_property
    def _hash(self) -> int:
        return super().__hash__()

    def __hash__(self) -> int:
        return self._hash

@functools.lru_cache(maxsize=16)
def _daily_spms(all_daily: tuple) -> tuple:
    o, h, l, c = (np.array([getattr(d, k) for d in all_daily], dtype=float) for k in ('open', 'high', 'low', 'close'))
    return tuple(find_spms(o, h, l, c)[0])

def _spms_before(daily: list[Bar], all_daily: tuple) -> list:
    return [s for s in _daily_spms(all_daily) if s.signal < len(daily)]

def _rejection(friday, target, last, previous, daily, all_daily, week_days, prev_of):
    took_high, took_low = (last.high >= previous.high, last.low <= previous.low)
    if took_high and took_low:
        return [_entry(friday, target, 'protocol-rejection', NO_ALERT, 'weekly candle took both sides of the previous week and closed inside: no trading this week')]
    since = last.date - dt.timedelta(days=4)
    spms = _spms_before(daily, all_daily)
    if took_low:
        side, original = ('low', BUY)
        signal = spms[-1] if spms and spms[-1].direction == 'bullish' else None
    else:
        side, original = ('high', NO_ALERT)
        signal = next((s for s in spms if s.direction == 'bearish' and daily[s.signal].date >= since), None)
    signalled = daily[signal.signal].date if signal is not None else None
    if signalled is None or signalled < since:
        wanted = 'bullish' if took_low else 'bearish'
        return [_entry(friday, target, 'protocol-rejection', NO_ALERT, f"weekly rejection candle took the previous week's {side} and closed back inside: no trading until a {wanted} daily SPM")]
    fridays = [d for d in daily if since <= d.date <= last.date]
    to_buy = original == NO_ALERT
    for day in (d for d in week_days if d.date > signalled):
        closed_beyond = fridays and (day.close > fridays[-1].high if to_buy else day.close < fridays[-1].low)
        if closed_beyond or _manipulation(day, prev_of[day.date], to_buy) == 'MC':
            turned = BUY if to_buy else NO_ALERT
            why = 'body close beyond the rejection Friday candle' if closed_beyond else 'daily MC'
            return [_entry(friday, target, 'protocol-5.flip', turned, f"protocol 5 turned on {day.date} ({why}): bias is now {('buy' if to_buy else 'no alert')}")]
    if original == NO_ALERT:
        return [_entry(friday, target, 'protocol-rejection', NO_ALERT, "weekly rejection candle took the previous week's high, then a bearish daily SPM: sell week, no alert")]
    return [_entry(friday, target, 'protocol-5', BUY, f"weekly rejection candle took the previous week's low and closed back inside, then a bullish daily SPM signalled on {signalled}: buy from the next day")]
