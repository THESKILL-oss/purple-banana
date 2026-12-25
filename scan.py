import dataclasses
import datetime as dt
import functools
import pandas as pd
import no_trade
from candles import kind
from entry import check_entry
from protocols import Bar, Days, decide_week
from scan_result import LogEntry, McAlert, ScanResult
from spm import check_spm
from sources import NY
from timeframes import CandleSet, session_close
_DAY = dt.timedelta(days=1)
_WINDOW = (dt.time(2, 15), dt.time(11, 0))

def in_entry_window(moment: pd.Timestamp) -> bool:
    return _WINDOW[0] <= moment.tz_convert(NY).time() <= _WINDOW[1]

def closed(bars: pd.DataFrame, now: pd.Timestamp) -> pd.DataFrame:
    if bars.empty:
        return bars
    end = bars.index + pd.to_timedelta(bars['hours'], unit='h')
    return bars[end <= now]

def _bars(frame: pd.DataFrame) -> list[Bar]:
    if frame.empty:
        return []
    columns = (frame[k].tolist() for k in ('open', 'high', 'low', 'close'))
    return [Bar(*row) for row in zip(frame.index.tz_convert(NY).date, *columns)]

def next_session(now: pd.Timestamp) -> dt.date:
    day = now.date()
    if now.weekday() >= 5 or now.normalize() + session_close(day) <= now:
        day += _DAY
    while day.weekday() >= 5:
        day += _DAY
    return day

def _is_mc(rows: list) -> bool:
    if len(rows) < 2:
        return False
    o, h, l, c = (list(col) for col in zip(*rows))
    return kind(o, h, l, c, len(rows) - 1) == 'MC'

def _mc_alerts(symbol: str, daily: list[Bar], h4_closed: pd.DataFrame) -> list[McAlert]:
    h4_closed = h4_closed[h4_closed['complete'].astype(bool)]
    'Info-only alerts: the latest closed daily and 4h candle, if it is an MC (called only under a buy bias).'
    alerts = []
    if _is_mc([(d.open, d.high, d.low, d.close) for d in daily]):
        alerts.append(McAlert(symbol, 'daily', pd.Timestamp(daily[-1].date, tz=NY)))
    if _is_mc(list(h4_closed[['open', 'high', 'low', 'close']].itertuples(index=False, name=None))):
        alerts.append(McAlert(symbol, '4h', h4_closed.index[-1]))
    return alerts

@functools.lru_cache(maxsize=32)
def _bias_log(weekly: tuple, daily: tuple, target: dt.date, this_friday: dt.date) -> tuple:
    log: list[LogEntry] = []
    days = Days(daily)
    for friday in sorted({w.date for w in weekly} | {this_friday}):
        session = target if friday == this_friday else friday
        log += decide_week(friday, [w for w in weekly if w.date < friday], session, days)
    return tuple(log)

@dataclasses.dataclass(frozen=True)
class _BiasPath:
    this_friday: dt.date
    daily: list[Bar]
    log: tuple[LogEntry, ...]

def _bias_path(candles: CandleSet, target: dt.date) -> _BiasPath:
    this_friday = target + dt.timedelta(days=4 - target.weekday())
    weekly = [w for w in _bars(candles.weekly) if w.date <= this_friday]
    daily = [d for d in _bars(candles.daily) if d.date < target]
    return _BiasPath(this_friday, daily, _bias_log(tuple(weekly), tuple(daily), target, this_friday))

def session_bias(candles: CandleSet, target: dt.date) -> LogEntry:
    return _bias_path(candles, target).log[-1]

@dataclasses.dataclass(frozen=True)
class Gates:
    passed: bool
    entries: list[LogEntry]
    bias_is_buy: bool
    log: list[LogEntry]
    daily: list[Bar]
    h4: pd.DataFrame

def buy_gates(candles: CandleSet, now: pd.Timestamp, symbol: str='') -> Gates:
    bias = _bias_path(candles, next_session(now))
    h4 = closed(candles.h4, now)
    spm_log = check_spm(h4, symbol, '4h')
    log = [*bias.log, *spm_log]
    entries = [e for e in log if e.kind == 'decision' and e.week == bias.this_friday and e.passed]
    bias_is_buy = bool(entries)
    spm_gate = next((e for e in spm_log if e.rule == 'spm_bullish' and e.passed), None)
    rejected = False
    if spm_gate:
        ctx = no_trade.GateContext(*(h4[k].to_numpy() for k in ('open', 'high', 'low', 'close')), h4.index)
        gate_rules, rejected = no_trade.evaluate(no_trade.GATE_RULES, ctx, symbol, '4h')
        log += gate_rules
        entries += [spm_gate, *gate_rules]
    return Gates(bias_is_buy and spm_gate is not None and (not rejected), entries, bias_is_buy, log, bias.daily, h4)

def scan(candles: CandleSet, now: pd.Timestamp, symbol: str='') -> ScanResult:
    now = now.tz_convert(NY)
    gates = buy_gates(candles, now, symbol)
    log = list(gates.log)
    signals = []
    alerts = _mc_alerts(symbol, gates.daily, gates.h4) if gates.bias_is_buy else []
    daily_closed = candles.daily[candles.daily.index < pd.Timestamp(next_session(now), tz=NY)]
    if gates.passed:
        frames = (('H2', candles.h2, candles.m30), ('H1', candles.h1, candles.m15), ('M30', candles.m30, None), ('M15', candles.m15, None))
        for label, full, confirm in frames:
            started = full[full.index <= now]
            finished = closed(started, now)
            entries, signal = check_entry(label, started, finished, None if confirm is None else confirm[confirm.index <= now], None if confirm is None else closed(confirm, now), now, symbol, gates.entries, daily_closed, gates.h4)
            log += entries
            in_window = signal and in_entry_window(signal.time)
            if in_window and signal.model.endswith('+ EC'):
                in_window = in_entry_window(finished.index[-1] + pd.Timedelta(hours=finished['hours'].iloc[-1]))
            if in_window:
                signals.append(signal)
            elif signal:
                log.append(LogEntry(week=None, day=None, kind='condition', rule='entry_window', passed=False, bias=None, detail='', symbol=symbol, timeframe=label.lower(), reason='outside_entry_window', facts={'time': signal.time}))
    return ScanResult(signals=signals, log=log, alerts=alerts)
