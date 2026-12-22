import json
import logging
from pathlib import Path
import pandas as pd
from notify import format_follow_up
from sources import NY
from timeframes import build_candles
log = logging.getLogger('follow_up')
EXPIRY_SESSIONS = 10
READINGS = {'q2_target_stop_and_move_stop_need_a_print_beyond_them': ''}

def _load(path: Path) -> list[dict]:
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []

def _save(path: Path, trades: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trades, ensure_ascii=False, indent=1), encoding='utf-8')

def record_trade(path: Path, signal, first: dict | None=None) -> None:
    trades = _load(path)
    moment = pd.Timestamp(signal.time).isoformat()
    if first:
        for t in trades:
            if all((t[k] == first[k] for k in ('symbol', 'model', 'time'))):
                t['second_entry'] = moment
    if not any((t['symbol'] == signal.symbol and t['model'] == signal.model and (t['time'] == moment) for t in trades)):
        trades.append(dict(symbol=signal.symbol, model=signal.model, entry=signal.entry, stop=signal.stop, target=signal.target, move_stop_price=signal.move_stop_price, time=moment, status='open', sent=[]))
    _save(path, trades)

def breakeven_trades(path: Path, now: pd.Timestamp) -> list[dict]:
    return [t for t in _load(path) if 'breakeven' in t['sent'] and (not t.get('second_entry')) and (pd.Timestamp(t['time']).tz_convert(NY).date() == now.tz_convert(NY).date())]

def open_trades(path: Path) -> list[dict]:
    return [t for t in _load(path) if t['status'] == 'open']

def open_symbols(path: Path) -> set[str]:
    return {t['symbol'] for t in open_trades(path)}

def trade_events(trade: dict, bars: pd.DataFrame) -> list[tuple[str, pd.Timestamp]]:
    moved, events = (False, [])
    for start, bar in bars.iterrows():
        stop = trade['entry'] if moved else trade['stop']
        if bar['low'] < stop:
            events.append(('breakeven' if moved else 'stop', start))
            break
        if bar['high'] > trade['target']:
            events.append(('target', start))
            break
        if not moved and bar['high'] > trade['move_stop_price']:
            moved = True
            events.append(('move_stop', start))
    return events

def _bars(candles, since: pd.Timestamp, now: pd.Timestamp) -> pd.DataFrame:
    frame = candles.m15 if len(candles.m15) else candles.h1
    return frame[(frame.index >= since) & (frame.index <= now)].sort_index()

def follow_up(path: Path, candles_by_symbol: dict, source, notifier, now: pd.Timestamp) -> tuple[int, dict]:
    trades, sent_count, failed, changed = (_load(path), 0, {}, False)
    for trade in trades:
        if trade['status'] != 'open':
            continue
        symbol, since = (trade['symbol'], pd.Timestamp(trade['time']))
        try:
            candles = candles_by_symbol.get(symbol) or build_candles(source, symbol)
            events = [event for event, _ in trade_events(trade, _bars(candles, since, now))]
        except Exception as error:
            log.error('%s: follow-up failed: %r', symbol, error)
            failed[symbol] = repr(error)
            continue
        for event in events:
            if event in trade['sent']:
                continue
            text = format_follow_up(event, trade, now)
            if notifier is None:
                print(f'DRY-RUN would send:\n{text}\n')
                continue
            try:
                notifier.send_text(text)
            except Exception as error:
                log.error('%s: follow-up send failed: %r', symbol, error)
                failed[symbol] = repr(error)
                break
            trade['sent'].append(event)
            sent_count += 1
            changed = True
        if notifier is None:
            continue
        if events and events[-1] != 'move_stop' and (events[-1] in trade['sent']):
            trade['status'], changed = ('closed', True)
        elif _sessions_between(since, now) > EXPIRY_SESSIONS:
            trade['status'], changed = ('expired', True)
    if changed:
        _save(path, trades)
    return (sent_count, failed)

def _sessions_between(since: pd.Timestamp, now: pd.Timestamp) -> int:
    return len(pd.bdate_range(since.date(), now.date())) - 1
