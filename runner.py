import argparse
import json
import logging
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
import pandas as pd
from bot_commands import handle_commands
from chart import draw_chart
from follow_up import breakeven_trades, follow_up, open_symbols, record_trade
from log_page import render_log_page, summary_text, update_day
from universe import LIST_CACHE, build_pass_list, fetch_rows, fetch_stock_rows, fetch_tradingview_rows, load_mc_on, load_range
from notify import TelegramNotifier, format_chart_caption, format_market_open, format_mc_digest, format_message
from scan import scan
from scan_result import ScanResult
from second_entry import second_entry
from sources import NY, CandleSource
from timeframes import build_candles, session_is_open
from tradingview import TradingViewSource
HERE = Path(__file__).parent
DEFAULT_WATCHLIST = HERE / 'watchlist.txt'
DEFAULT_STATE = HERE / 'state' / 'sent.json'
DEFAULT_LOG = HERE / 'log.html'
SETTINGS = HERE / 'state' / 'settings.json'
CATCH_UP = pd.Timedelta(hours=4)
RUN_HOURS = (pd.Timedelta(hours=4), pd.Timedelta(hours=20, minutes=30))
DEFAULT_DELAY = 1.0
DEFAULT_WORKERS = 8
PASS_BUDGET = 12 * 60
WARN_FAILED_SHARE = 0.1
WARN_PASS_SECONDS = 14 * 60
WARN_STALE = pd.Timedelta(minutes=45)
HEALTH_PREFIX = 'RADAR_HEALTH'
NO_ADMIN_NOTICE = '::warning::TELEGRAM_ADMIN_CHAT_ID is empty: the developer warnings (failed stocks, slow pass, stale bot) are only logged, nobody is told'
log = logging.getLogger('runner')

def load_watchlist(path: Path) -> list[str]:
    symbols: list[str] = []
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        ticker = line.split('#', 1)[0].strip().upper()
        if ticker and ticker not in symbols:
            symbols.append(ticker)
    return symbols

def notifier_from_env() -> TelegramNotifier | None:
    if not os.environ.get('TELEGRAM_BOT_TOKEN'):
        return None
    return TelegramNotifier.from_env()

def in_run_hours(now: pd.Timestamp) -> bool:
    now = now.tz_convert(NY)
    return now.weekday() < 5 and RUN_HOURS[0] <= now - now.normalize() <= RUN_HOURS[1]

def _signal_key(s) -> str:
    return f'signal|{s.symbol}|{s.model}|{pd.Timestamp(s.time).isoformat()}'

def _alert_key(a) -> str:
    return f'mc|{a.symbol}|{a.timeframe}|{pd.Timestamp(a.candle_time).isoformat()}'

def _mc_notice(alerts: list, sent: set[str], now: pd.Timestamp) -> tuple | None:
    new = [a for a in alerts if _alert_key(a) not in sent]
    if not new:
        return None
    alert = min(new, key=lambda a: a.timeframe != 'daily')
    day_key = f'mcday|{alert.symbol}|{now.tz_convert(NY).date()}'
    if day_key in sent:
        return None
    return (alert, [day_key, *map(_alert_key, new)])

def _load_sent(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, list):
            raise ValueError('not a list')
        return set(data)
    except ValueError as error:
        backup = path.with_name(f'{path.name}.corrupt-{pd.Timestamp.now():%Y%m%d-%H%M%S}')
        path.replace(backup)
        log.error('state file %s is corrupt (%r): backed up as %s, starting empty', path, error, backup.name)
        return set()

def _scan_times(since: pd.Timestamp | None, now: pd.Timestamp) -> list[pd.Timestamp]:
    if since is None:
        return [now]
    start = max(since, now - CATCH_UP)
    times = []
    boundary = start.floor('15min')
    while boundary < now:
        times.append(boundary)
        boundary += pd.Timedelta(minutes=15)
    return [*times, now]

def next_pass_time(now: pd.Timestamp, minutes: int=15, offset_seconds: int=30) -> pd.Timestamp:
    base = now.floor(f'{minutes}min')
    target = base + pd.Timedelta(seconds=offset_seconds)
    return target if target > now else base + pd.Timedelta(minutes=minutes, seconds=offset_seconds)

def _save_sent(path: Path, sent: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(sent), ensure_ascii=False, indent=1), encoding='utf-8')

def _send_chart(notifier, signal, candles) -> None:
    if not hasattr(notifier, 'send_photo'):
        return
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f'{signal.symbol}.png'
            draw_chart(signal, candles, path)
            notifier.send_photo(path, format_chart_caption(signal))
    except Exception as error:
        log.error('%s: chart failed: %r', signal.symbol, error)

def _load_last_pass(state_path: Path) -> pd.Timestamp | None:
    try:
        return pd.Timestamp(state_path.with_name('last_pass.txt').read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return None

def _save_last_pass(state_path: Path, moment: pd.Timestamp) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.with_name('last_pass.txt').write_text(moment.isoformat(), encoding='utf-8')

@dataclass
class RunSummary:
    ok: int = 0
    failed: dict[str, str] = field(default_factory=dict)
    signals_found: int = 0
    alerts_found: int = 0
    sent: int = 0
    dry_run: bool = False
    total: int = 0
    skipped: int = 0
    prepass: float = 0.0
    duration: float = 0.0

    @property
    def health(self) -> dict:
        return {'served': self.ok, 'failed': self.total - self.ok, 'total': self.total, 'prepass_s': round(self.prepass, 1), 'duration_s': round(self.duration, 1)}

    def health_line(self) -> str:
        return f'{HEALTH_PREFIX} {json.dumps(self.health)}'

def stale_minutes(now: pd.Timestamp, since: pd.Timestamp | None) -> int | None:
    if since is None or not in_run_hours(now):
        return None
    if since.tz_convert(NY).date() != now.tz_convert(NY).date() or now - since < WARN_STALE:
        return None
    return int((now - since) // pd.Timedelta(minutes=1))

def developer_warnings(summary: 'RunSummary', now: pd.Timestamp, since: pd.Timestamp | None) -> list[str]:
    health, texts = (summary.health, [])
    if health['total'] and health['failed'] / health['total'] > WARN_FAILED_SHARE:
        share = round(100 * health['failed'] / health['total'])
        texts.append(f"رادار: {health['failed']} سهم فشلوا من {health['total']} ({share}%، الحد {WARN_FAILED_SHARE:.0%}) في الدورة، والمقروء {health['served']}.")
    if health['duration_s'] > WARN_PASS_SECONDS:
        texts.append(f"رادار: الدورة أخدت {health['duration_s']:g} ثانية (منها {health['prepass_s']:g} قبل الفحص)، أكتر من {WARN_PASS_SECONDS // 60} دقيقة ({health['served']}/{health['total']} مقروء).")
    if (silent := stale_minutes(now, since)) is not None:
        texts.append(f'رادار: مفيش دورة بقالها {silent} دقيقة (الحد {WARN_STALE // pd.Timedelta(minutes=1)}) جوه ساعات التشغيل.')
    return texts

def _warn_developer(admin_notifier, texts: list[str]) -> None:
    for text in texts:
        log.warning('developer warning: %s', text)
        if admin_notifier is None:
            continue
        try:
            admin_notifier.send_text(text)
        except Exception as error:
            log.error('developer warning not sent: %r', error)

def _announce_open(notifier, summary: RunSummary, sent: set[str], state_path: Path, now: pd.Timestamp) -> None:
    key = f'open|{now.tz_convert(NY).date()}'
    if key in sent or not session_is_open(now) or (not summary.ok):
        return
    if notifier is None:
        print(f'DRY-RUN would send:\n{format_market_open(summary.ok, now)}\n')
        return
    if not hasattr(notifier, 'send_market_open'):
        return
    try:
        notifier.send_market_open(summary.ok, now)
    except Exception as error:
        log.error('market open message failed: %r', error)
        summary.failed['market open'] = repr(error)
        return
    sent.add(key)
    summary.sent += 1
    _save_sent(state_path, sent)

@dataclass
class _Outcome:
    symbol: str
    candles: object = None
    result: ScanResult | None = None
    error: Exception | None = None

class _SourceOnDemand:

    def __init__(self, factory):
        self._factory, self._source = (factory, None)

    def __getattr__(self, name):
        if self._source is None:
            self._source = self._factory()
        return getattr(self._source, name)

class _OutOfTime(Exception):
    pass

def _ordered_scans(symbols, source, source_factory, workers, since, now, scan_fn, delay, sleep, deadline):
    thread = threading.local()

    def scan_one(symbol: str) -> _Outcome:
        candles = None
        if time.monotonic() > deadline:
            return _Outcome(symbol, error=_OutOfTime('not read: the pass ran out of time'))
        try:
            if hasattr(thread, 'source'):
                if delay:
                    sleep(delay)
            else:
                thread.source = source_factory() if workers > 1 else source
            candles = build_candles(thread.source, symbol)
            result = scan_fn(candles, now, symbol)
            for moment in _scan_times(since, now)[:-1]:
                earlier = scan_fn(candles, moment, symbol)
                known = {_signal_key(s) for s in result.signals}
                result.signals += [s for s in earlier.signals if _signal_key(s) not in known]
                known = {_alert_key(a) for a in result.alerts}
                result.alerts += [a for a in earlier.alerts if _alert_key(a) not in known]
                result.log += [e for e in earlier.log if e.rule == 'entry_window' and e not in result.log]
            return _Outcome(symbol, candles, result)
        except Exception as error:
            return _Outcome(symbol, candles, error=error)
    if workers <= 1:
        for symbol in symbols:
            yield scan_one(symbol)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        yield from pool.map(scan_one, symbols)

def run_once(symbols: list[str], source: CandleSource, notifier, now: pd.Timestamp, *, since: pd.Timestamp | None=None, state_path: Path=DEFAULT_STATE, log_path: Path=DEFAULT_LOG, delay: float=0.0, sleep=time.sleep, scan_fn=scan, workers: int=1, source_factory=None, clock=time.monotonic, admin_notifier=None, prepass_seconds: float=0.0, prepass_warnings: tuple[str, ...]=()) -> RunSummary:
    if workers > 1 and source_factory is None:
        raise ValueError('workers > 1 needs a source_factory: a source is not shared between threads')
    if source is None:
        if source_factory is None:
            raise ValueError('run_once needs a source or a source_factory')
        source = _SourceOnDemand(source_factory)
    started = clock()
    deadline = time.monotonic() + PASS_BUDGET - prepass_seconds
    summary = RunSummary(dry_run=notifier is None, total=len(symbols), prepass=prepass_seconds)
    if summary.dry_run:
        print('DRY-RUN: no TELEGRAM_BOT_TOKEN set, nothing will be sent')
    sent = _load_sent(state_path)
    digest = notifier is not None and hasattr(notifier, 'send_mc_digest')
    mc_on = load_mc_on(Path(state_path).with_name('settings.json'))
    notices: list = []
    merged = ScanResult()
    trades_path = Path(state_path).with_name('trades.json')
    followed = open_symbols(trades_path) | {t['symbol'] for t in breakeven_trades(trades_path, now)}
    built: dict = {}

    def deliver(symbol: str, keys: list[str], item, text: str, method: str) -> bool:
        if keys[0] in sent:
            return False
        if notifier is None:
            print(f'DRY-RUN would send:\n{text}\n')
            return False
        try:
            getattr(notifier, method)(item)
        except Exception as error:
            log.error('%s: send failed: %r', symbol, error)
            summary.failed[symbol] = repr(error)
            return False
        sent.update(keys)
        summary.sent += 1
        _save_sent(state_path, sent)
        return True
    for outcome in _ordered_scans(symbols, source, source_factory, workers, since, now, scan_fn, delay, sleep, deadline):
        symbol, candles, result = (outcome.symbol, outcome.candles, outcome.result)
        if symbol in followed and candles is not None:
            built[symbol] = candles
        if outcome.error is not None:
            log.error('%s: scan failed: %r', symbol, outcome.error)
            summary.failed[symbol] = repr(outcome.error)
            summary.skipped += isinstance(outcome.error, _OutOfTime)
            continue
        summary.ok += 1
        merged.signals += result.signals
        merged.alerts += result.alerts
        merged.log += result.log
        items = [([_signal_key(s)], s, format_message(s), 'send_signal') for s in result.signals]
        if mc_on and (notice := _mc_notice(result.alerts, sent, now)):
            alert, keys = notice
            if digest:
                notices.append(notice)
            else:
                items.append((keys, alert, format_mc_digest([alert]), 'send_mc_alert'))
        summary.signals_found += len(result.signals)
        summary.alerts_found += len(result.alerts)
        for keys, item, text, method in items:
            if deliver(symbol, keys, item, text, method) and method == 'send_signal':
                record_trade(trades_path, item)
                built[symbol] = candles
                _send_chart(notifier, item, candles)
    _announce_open(notifier, summary, sent, state_path, now)
    if notices:
        try:
            notifier.send_mc_digest([alert for alert, _ in notices], now)
        except Exception as error:
            log.error('MC digest send failed: %r', error)
            summary.failed['MC digest'] = repr(error)
        else:
            sent.update((key for _, keys in notices for key in keys))
            summary.sent += len(notices)
            _save_sent(state_path, sent)
    follow_sent, follow_failed = follow_up(trades_path, built, source, notifier, now)
    summary.sent += follow_sent
    summary.failed.update(follow_failed)
    moments = _scan_times(since, now)
    for trade in breakeven_trades(trades_path, now):
        symbol = trade['symbol']
        if symbol not in built or symbol not in symbols:
            continue
        try:
            found = second_entry(built[symbol], trade, now)
        except Exception as error:
            log.error('%s: second entry failed: %r', symbol, error)
            summary.failed[symbol] = repr(error)
            continue
        if found is None or not any((found.time <= m < found.time + pd.Timedelta(minutes=15) for m in moments)):
            continue
        key = _signal_key(found)
        if key not in sent:
            merged.signals.append(found)
            summary.signals_found += 1
        told = deliver(symbol, [key], found, format_message(found), 'send_signal')
        if key in sent:
            record_trade(trades_path, found, first=trade)
        if told:
            _send_chart(notifier, found, built[symbol])
    day = update_day(Path(state_path).with_name('day.json'), merged, summary.ok, now)
    Path(log_path).write_text(render_log_page(day), encoding='utf-8')
    Path(log_path).with_suffix('.txt').write_text(summary_text(day, now), encoding='utf-8')
    summary.duration = prepass_seconds + clock() - started
    _warn_developer(admin_notifier, [*prepass_warnings, *developer_warnings(summary, now, since)])
    return summary

def _report(summary: RunSummary) -> None:
    mode = ' (dry-run)' if summary.dry_run else ''
    print(f'pass done{mode}: {summary.ok}/{summary.total} symbols ok, {len(summary.failed)} failed, {summary.signals_found} signals, {summary.alerts_found} MC alerts, {summary.sent} sent')
    for symbol, error in summary.failed.items():
        print(f'  FAILED {symbol}: {error}')
    print(summary.health_line())

def admin_notifier_from_env() -> TelegramNotifier | None:
    token, chat_id = (os.environ.get('TELEGRAM_BOT_TOKEN'), os.environ.get('TELEGRAM_ADMIN_CHAT_ID'))
    return TelegramNotifier(token, chat_id) if token and chat_id else None

@dataclass
class PassPlan:
    symbols: list[str]
    warnings: list[str] = field(default_factory=list)

def pass_symbols(use_universe: bool, watchlist: Path) -> PassPlan:
    if not use_universe:
        return PassPlan(load_watchlist(watchlist))
    token, chat_id = (os.environ.get('TELEGRAM_BOT_TOKEN'), os.environ.get('TELEGRAM_CHAT_ID'))
    if token and chat_id:
        try:
            handle_commands(token, chat_id, SETTINGS, SETTINGS.with_name('tg_offset.txt'))
        except Exception as error:
            log.error('telegram commands failed: %r', error)
    low, high = load_range(SETTINGS)
    try:
        now = pd.Timestamp.now(tz=NY)
        rows, list_warning = fetch_stock_rows(SETTINGS.with_name(LIST_CACHE), now, fetch_rows, fetch_tradingview_rows)
        stocks = build_pass_list(rows, SETTINGS, now)
    except Exception as error:
        log.error('stock list failed, scanning the watchlist instead: %r', error)
        return PassPlan(load_watchlist(watchlist), [f'رادار: قايمة الأسهم فشلت ({error!r})، الدورة اشتغلت على الـ watchlist بدل نطاق السعر.'])
    print(f'price range {low:g}-{high:g}: {len(stocks.symbols)} stocks')
    print(stocks.sharia.line())
    return PassPlan(stocks.symbols, [w for w in (list_warning, stocks.sharia.warning()) if w])

def main(argv: list[str] | None=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--watchlist', type=Path, default=DEFAULT_WATCHLIST)
    ap.add_argument('--loop', action='store_true', help='repeat every --interval minutes during run hours')
    ap.add_argument('--interval', type=float, default=15, help='minutes between passes in loop mode')
    ap.add_argument('--delay', type=float, default=DEFAULT_DELAY, help='seconds to wait between symbols')
    ap.add_argument('--workers', type=int, default=DEFAULT_WORKERS, help='symbols read and scanned at the same time, each worker on its own TradingView connection (1 = one after the other); --delay then applies per worker')
    ap.add_argument('--universe', action='store_true', help="scan every US stock in the user's price range (set on Telegram with /price) instead of the watchlist")
    ap.add_argument('--market-hours', action='store_true', help='one pass only inside run hours (04:00-20:30 New York, weekdays); used by the cloud schedule')
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='replace')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    notifier = notifier_from_env()
    admin = admin_notifier_from_env()
    last_pass = _load_last_pass(DEFAULT_STATE)
    while True:
        now = pd.Timestamp.now(tz=NY)
        if not args.loop and (not args.market_hours) or in_run_hours(now):
            if not os.environ.get('TELEGRAM_ADMIN_CHAT_ID'):
                print(NO_ADMIN_NOTICE)
            asked = time.monotonic()
            plan = pass_symbols(args.universe, args.watchlist)
            prepass = time.monotonic() - asked
            source = TradingViewSource() if args.workers <= 1 else None
            summary = run_once(plan.symbols, source, notifier, now, since=last_pass, delay=args.delay, state_path=DEFAULT_STATE, log_path=DEFAULT_LOG, workers=args.workers, source_factory=TradingViewSource, admin_notifier=admin, prepass_seconds=prepass, prepass_warnings=tuple(plan.warnings))
            _report(summary)
            if summary.ok and (not summary.skipped):
                last_pass = now
                _save_last_pass(DEFAULT_STATE, now)
        if not args.loop:
            return
        wake = next_pass_time(pd.Timestamp.now(tz=NY), int(args.interval))
        time.sleep(max(0.0, (wake - pd.Timestamp.now(tz=NY)).total_seconds()))
if __name__ == '__main__':
    main()
