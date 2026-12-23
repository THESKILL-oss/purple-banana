import json
import logging
import random
import re
import string
import time
import pandas as pd
from sources import COLUMNS, NY, CandleSource
URL = 'wss://data.tradingview.com/socket.io/websocket'
ORIGIN = 'https://data.tradingview.com'
TIMEOUT = 20
HOURLY_BARS = 5000
M30_BARS = 1500
M15_BARS = 3000
H4_BARS = 1500
DAILY_BARS = 1300
US_EXCHANGES = ('NASDAQ', 'NYSE', 'AMEX')
LISTINGS: dict[str, str] = {}
log = logging.getLogger('tradingview')

def _connect():
    from websocket import create_connection
    return create_connection(URL, origin=ORIGIN, timeout=TIMEOUT)

def _framed(text: str) -> str:
    return f'~m~{len(text)}~m~{text}'

class SymbolNotServed(RuntimeError):
    pass

class TradingViewSource:
    extended_hours = True

    def __init__(self, connect=_connect, give_up_after: int=5):
        self._connect = connect
        self._give_up_after = give_up_after
        self._failures = 0
        self._socket = None
        self._listing: dict[str, str] = {}
        self._fetched: tuple[str, dict] | None = None

    def m30(self, symbol: str) -> pd.DataFrame:
        self._fetched = None
        frames = {'m30': self._series(symbol, '30', M30_BARS), 'm15': self._series(symbol, '15', M15_BARS), 'h4': self._series(symbol, '240', H4_BARS), 'daily': self._daily(symbol)}
        self._fetched = (symbol, frames)
        return frames['m30'].copy()

    def m15(self, symbol: str) -> pd.DataFrame:
        return self._part(symbol, 'm15', lambda: self._series(symbol, '15', M15_BARS))

    def h4(self, symbol: str) -> pd.DataFrame:
        return self._part(symbol, 'h4', lambda: self._series(symbol, '240', H4_BARS))

    def daily(self, symbol: str) -> pd.DataFrame:
        return self._part(symbol, 'daily', lambda: self._daily(symbol))

    def hourly(self, symbol: str) -> pd.DataFrame:
        return self._series(symbol, '60', HOURLY_BARS)

    def _part(self, symbol: str, name: str, fetch) -> pd.DataFrame:
        if self._fetched and self._fetched[0] == symbol:
            return self._fetched[1][name].copy()
        return fetch()

    def _daily(self, symbol: str) -> pd.DataFrame:
        daily = self._series(symbol, '1D', DAILY_BARS, session='regular')
        daily.index = daily.index.normalize()
        return daily

    def _series(self, symbol: str, interval: str, bars: int, session: str='extended') -> pd.DataFrame:
        if self._failures >= self._give_up_after:
            raise RuntimeError(f'TradingView gave up after {self._failures} failures in a row ({symbol} not asked)')
        try:
            try:
                frame = self._ask_us(symbol, interval, bars, session)
            except SymbolNotServed:
                raise
            except Exception:
                self._close()
                frame = self._ask_us(symbol, interval, bars, session)
        except SymbolNotServed as error:
            log.warning('%s: %s', symbol, error)
            raise
        except Exception as error:
            self._close()
            self._failures += 1
            log.warning('%s: TradingView failed: %r', symbol, error)
            raise
        self._failures = 0
        return frame

    def _ask_us(self, symbol: str, interval: str, bars: int, session: str) -> pd.DataFrame:
        if ':' in symbol:
            return self._ask(symbol, interval, bars, session)
        known = self._listing.get(symbol)
        for name in [known] if known else [f'{exchange}:{symbol}' for exchange in US_EXCHANGES]:
            try:
                frame = self._ask(name, interval, bars, session)
            except SymbolNotServed as error:
                failure = error
                continue
            self._listing[symbol] = LISTINGS[symbol] = name
            return frame
        raise failure

    def _ask(self, symbol: str, interval: str, bars: int, session: str) -> pd.DataFrame:
        if self._socket is None:
            self._socket = self._connect()
            self._send('set_auth_token', ['unauthorized_user_token'])
        chart = 'cs_' + ''.join(random.choices(string.ascii_lowercase, k=12))
        wanted = {'symbol': symbol, 'adjustment': 'splits', 'session': session}
        self._send('chart_create_session', [chart, ''])
        self._send('resolve_symbol', [chart, 's1', '=' + json.dumps(wanted)])
        self._send('create_series', [chart, 'sds', 's1', 's1', interval, bars])
        rows: dict[int, list] = {}
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            for part in re.split('~m~\\d+~m~', self._socket.recv()):
                if part.startswith('~h~'):
                    self._socket.send(_framed(part))
                    continue
                if not part.startswith('{'):
                    continue
                message = json.loads(part)
                name, args = (message.get('m'), message.get('p') or [None])
                if name in ('protocol_error', 'critical_error'):
                    raise RuntimeError(f'TradingView {name}: {args}')
                if args[0] != chart:
                    continue
                if name == 'timescale_update':
                    for bar in args[1].get('sds', {}).get('s', []):
                        rows[int(bar['v'][0])] = bar['v'][1:6]
                elif name in ('symbol_error', 'series_error'):
                    self._send('chart_delete_session', [chart])
                    raise SymbolNotServed(f'TradingView {name} for {symbol}: {args[1:]}')
                elif name == 'series_completed':
                    self._send('chart_delete_session', [chart])
                    return _candles(symbol, interval, rows)
        raise TimeoutError(f'TradingView did not finish the {interval} candles of {symbol}')

    def _send(self, name: str, args: list) -> None:
        self._socket.send(_framed(json.dumps({'m': name, 'p': args}, separators=(',', ':'))))

    def _close(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception:
                pass
        self._socket = None

def _candles(symbol: str, interval: str, rows: dict[int, list]) -> pd.DataFrame:
    if not rows:
        raise SymbolNotServed(f'TradingView returned no {interval} candles for {symbol}')
    times = sorted(rows)
    values = [(rows[t] + [0.0])[:5] for t in times]
    index = pd.to_datetime(times, unit='s', utc=True).tz_convert(NY)
    return pd.DataFrame(values, columns=COLUMNS, index=index).astype(float)
