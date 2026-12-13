from typing import Protocol
import pandas as pd
NY = 'America/New_York'
COLUMNS = ['open', 'high', 'low', 'close', 'volume']

class CandleSource(Protocol):

    def hourly(self, symbol: str) -> pd.DataFrame:
        ...

    def daily(self, symbol: str) -> pd.DataFrame:
        ...

def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], tz=NY)).astype(float)

class FakeCandleSource:

    def __init__(self, hourly: dict[str, pd.DataFrame], daily: dict[str, pd.DataFrame], m30: dict[str, pd.DataFrame] | None=None, m15: dict[str, pd.DataFrame] | None=None):
        self._hourly = hourly
        self._daily = daily
        self._m30 = m30 or {}
        self._m15 = m15 or {}

    def hourly(self, symbol: str) -> pd.DataFrame:
        return self._hourly[symbol].copy()

    def daily(self, symbol: str) -> pd.DataFrame:
        return self._daily[symbol].copy()

    def m30(self, symbol: str) -> pd.DataFrame:
        return self._m30.get(symbol, _empty()).copy()

    def m15(self, symbol: str) -> pd.DataFrame:
        return self._m15.get(symbol, _empty()).copy()

class YFinanceSource:
    extended_hours = True
    HOURLY_PERIOD = '730d'
    DAILY_PERIOD = '5y'
    INTRADAY_PERIOD = '59d'

    def __init__(self, ticker_factory=None):
        if ticker_factory is None:
            import yfinance as yf
            yf.set_tz_cache_location('.cache/yfinance')
            ticker_factory = yf.Ticker
        self._ticker = ticker_factory

    def _fetch(self, symbol: str, period: str, interval: str) -> pd.DataFrame:
        raw = self._ticker(symbol).history(period=period, interval=interval, auto_adjust=False, prepost=interval != '1d')
        if raw is None or raw.empty:
            raise RuntimeError(f'yfinance returned no {interval} candles for {symbol}')
        df = raw.rename(columns=str.lower)[COLUMNS]
        df.index = df.index.tz_convert(NY)
        return df

    def hourly(self, symbol: str) -> pd.DataFrame:
        return self._fetch(symbol, self.HOURLY_PERIOD, '1h')

    def daily(self, symbol: str) -> pd.DataFrame:
        return self._fetch(symbol, self.DAILY_PERIOD, '1d')

    def m30(self, symbol: str) -> pd.DataFrame:
        return self._fetch(symbol, self.INTRADAY_PERIOD, '30m')

    def m15(self, symbol: str) -> pd.DataFrame:
        return self._fetch(symbol, self.INTRADAY_PERIOD, '15m')
