from dataclasses import dataclass, field
import numpy as np
import candles
from scan_result import LogEntry
READINGS = {'6.1_tail_close_is_close_not_above_the_upper_level': '', '6.2_range_is_the_combined_range_of_the_three_candles': '', '6.3_swing_is_the_latest_confirmed_daily_swing_of_either_kind': '', '6.4_reverse_mc_is_the_mirror_of_mc': '', '6.4_engulfing_needs_a_bullish_mc_closing_above_candle_2_open': '', '6.5_fvg_is_the_latest_bearish_gap_after_a_swing_high': '', '6.6_consecutive_means_the_last_three_fvgs_in_a_row': '', '6.7_touch_is_not_fresh': ''}

@dataclass(frozen=True)
class Verdict:
    passed: bool
    reason: str | None = None
    facts: dict = field(default_factory=dict)

@dataclass(frozen=True)
class EntryContext:
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    ts: object
    dls: object
    timeframe: str = ''
    daily: object = None

@dataclass(frozen=True)
class GateContext:
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    ts: object
    signal: int

def daily_swing_reached(ctx: EntryContext) -> Verdict | None:
    if ctx.daily is None or len(ctx.daily) < 4:
        return None
    dh, dl, dts = (ctx.daily['high'].to_numpy(), ctx.daily['low'].to_numpy(), ctx.daily.index)
    k = len(dh) - 1
    highs = [i for i in range(1, k - 1) if candles.is_swing_high(dh, i)]
    lows = [i for i in range(1, k - 1) if candles.is_swing_low(dl, i)]
    reached = []
    if highs and dh[k] >= dh[highs[-1]]:
        reached.append(('swing_high', dts[highs[-1]]))
    if lows and dl[k] <= dl[lows[-1]]:
        reached.append(('swing_low', dts[lows[-1]]))
    if not reached:
        return Verdict(True)
    facts = {'daily_candle': dts[k], 'reached': reached, 'model': f'{ctx.timeframe} DLS' + (' + EC' if ctx.dls.ec else '')}
    if ctx.timeframe == 'H2' and ctx.dls.ec:
        return Verdict(True, facts=facts)
    return Verdict(False, 'daily_swing_model_not_allowed', facts)

def bearish_fvg_reversed(ctx: EntryContext) -> Verdict | None:
    d = ctx.dls
    for a in range(d.candle3 - 3, -1, -1):
        if ctx.l[a] > ctx.h[a + 2] and any((s >= 1 and candles.is_swing_high(ctx.h, s) for s in (a - 1, a, a + 1))):
            top = float(ctx.l[a])
            facts = {'fvg_first_candle': ctx.ts[a], 'fvg_top': top, 'candle3_close': float(ctx.c[d.candle3])}
            return Verdict(False, 'bearish_fvg_reversed', facts) if ctx.c[d.candle3] > top else Verdict(True, facts=facts)
    return None

def candle_1_low_fresh(ctx: EntryContext) -> Verdict | None:
    d = ctx.dls
    if not d.ec:
        return None
    touched = [k for k in range(d.candle1 + 1, d.candle3) if ctx.l[k] <= ctx.l[d.candle1] and k not in d.earlier_sweeps]
    if touched:
        return Verdict(False, 'candle_1_low_touched', {'candle1': ctx.ts[d.candle1], 'touched_by': ctx.ts[touched[0]]})
    return Verdict(True)

def seven_tail_closes_after_dls(ctx: EntryContext) -> Verdict | None:
    d = ctx.dls
    level, run = (ctx.h[d.level], 0)
    for k in range(d.candle3 + 1, len(ctx.c)):
        run = run + 1 if ctx.c[k] <= level else 0
        if run >= 7:
            return Verdict(False, 'seven_tail_closes', {'candle3': ctx.ts[d.candle3], 'seventh': ctx.ts[k]})
    return Verdict(True)

def reverse_mc_candle_2(ctx: EntryContext) -> Verdict | None:
    d = ctx.dls
    if candles.kind(-ctx.o, -ctx.l, -ctx.h, -ctx.c, d.candle2) != 'MC':
        return None
    engulfers = [k for k in range(d.candle2 + 1, d.candle3 + 1) if candles.kind(ctx.o, ctx.h, ctx.l, ctx.c, k) == 'MC' and ctx.c[k] > ctx.o[d.candle2]]
    if engulfers:
        return Verdict(True, facts={'engulfed_by': ctx.ts[engulfers[0]]})
    return Verdict(False, 'reverse_mc_not_engulfed', {'candle2': ctx.ts[d.candle2]})

def big_signal_candle(ctx: GateContext) -> Verdict | None:
    s = ctx.signal
    if s < 3:
        return None
    prior = slice(s - 3, s)
    prior_range = float(ctx.h[prior].max() - ctx.l[prior].min())
    size = float(ctx.h[s] - ctx.l[s])
    facts = {'signal': ctx.ts[s], 'range': size, 'previous_three_range': prior_range}
    return Verdict(False, 'signal_candle_bigger', facts) if size > prior_range else Verdict(True, facts=facts)

def three_fvgs_without_return(ctx: GateContext) -> Verdict | None:
    s = ctx.signal
    gaps = []
    for i in range(1, s):
        if ctx.l[i + 1] > ctx.h[i - 1]:
            gaps.append((i, True))
        elif ctx.h[i + 1] < ctx.l[i - 1]:
            gaps.append((i, False))
    last = gaps[-3:]
    if len(last) < 3 or not all((bullish for _, bullish in last)):
        return None
    tops = [float(ctx.l[i + 1]) for i, _ in last]
    formed = last[-1][0] + 1
    back = [k for k in range(formed + 1, s + 1) if ctx.l[k] < max(tops)]
    facts = {'fvg_centres': [ctx.ts[i] for i, _ in last], 'tops': tops}
    if back:
        return Verdict(True, facts={**facts, 'returned': ctx.ts[back[0]]})
    return Verdict(False, 'three_fvgs_no_return', facts)
ENTRY_RULES = {1: seven_tail_closes_after_dls, 3: daily_swing_reached, 4: reverse_mc_candle_2, 5: bearish_fvg_reversed, 7: candle_1_low_fresh}
GATE_RULES = {2: big_signal_candle, 6: three_fvgs_without_return}

def evaluate(rules, ctx, symbol, timeframe):
    log = []
    for number, rule in rules.items():
        verdict = rule(ctx)
        if verdict is None:
            continue
        log.append(LogEntry(week=None, day=None, kind='condition', rule=f'no_trade_6_{number}', passed=verdict.passed, bias=None, detail=f'no-trade rule 6.{number}', symbol=symbol, timeframe=timeframe, reason=verdict.reason, facts=verdict.facts))
    return (log, any((not e.passed for e in log)))
