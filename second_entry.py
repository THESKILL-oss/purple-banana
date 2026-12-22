import pandas as pd
from candles import kind
from dls import EC_KINDS
from entry import TARGET_R
from follow_up import trade_events
from scan import buy_gates, in_entry_window
from scan_result import LogEntry, Signal
from sources import NY
from timeframes import CandleSet
MODEL = 'M15 EC'
CANDLE = pd.Timedelta(minutes=15)
READINGS = {'q5_second_entry_after_breakeven': '', 'same_session': '', 'exit_candle_can_be_the_ec': '', 'first_ec_that_passes': '', 'entry_no_trade_rules_stay_with_the_dls': '', 'move_stop_of_the_first_trade': ''}

def second_entry(candles: CandleSet, trade: dict, now: pd.Timestamp) -> Signal | None:
    since = pd.Timestamp(trade['time']).tz_convert(NY)
    m15 = candles.m15
    bars = m15[(m15.index >= since) & (m15.index <= now) & (m15.index < since.normalize() + pd.DateOffset(days=1))]
    events = trade_events(trade, bars)
    if trade['model'] == MODEL or not events or events[-1][0] != 'breakeven':
        return None
    o, h, l, c = (bars[k].to_numpy() for k in ('open', 'high', 'low', 'close'))
    for i in range(bars.index.get_loc(events[-1][1]), len(bars) - 1):
        entry, stop, moment = (float(o[i + 1]), float(l[i]), bars.index[i + 1])
        if kind(o, h, l, c, i) not in EC_KINDS or entry <= stop:
            continue
        if not (in_entry_window(bars.index[i] + CANDLE) and in_entry_window(moment)):
            continue
        gates = buy_gates(candles, moment, trade['symbol'])
        if not gates.passed:
            continue
        risk = entry - stop
        move_r = round((trade['move_stop_price'] - trade['entry']) / (trade['entry'] - trade['stop']), 2)
        found = LogEntry(week=None, day=None, kind='condition', rule='second_entry', passed=True, bias=None, detail="EC on the 15 minute candles after a breakeven: enter at the next candle's open", symbol=trade['symbol'], timeframe='m15', facts={'ec': bars.index[i], 'first_model': trade['model'], 'first_time': since})
        return Signal(symbol=trade['symbol'], model=MODEL, entry=entry, stop=stop, target=entry + TARGET_R * risk, move_stop_r=move_r, move_stop_price=entry + move_r * risk, time=moment, log=[*gates.entries, found])
    return None
