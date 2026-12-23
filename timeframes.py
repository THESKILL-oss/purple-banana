import datetime as dt
from dataclasses import dataclass, field
import pandas as pd
from pandas.tseries.holiday import AbstractHolidayCalendar, GoodFriday, Holiday, USLaborDay, USMartinLutherKingJr, USMemorialDay, USPresidentsDay, USThanksgivingDay, nearest_workday, sunday_to_monday
from sources import NY, CandleSource
_AGG = {'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum', 'bars': 'sum', 'hours': 'sum'}
SESSION_OPEN = pd.Timedelta(hours=9, minutes=30)
SESSION_CLOSE = pd.Timedelta(hours=16)
EARLY_CLOSE = pd.Timedelta(hours=13)
SLOTS = [SESSION_OPEN + pd.Timedelta(hours=i) for i in range(7)]
EXTENDED_OPEN = pd.Timedelta(hours=4)
EXTENDED_CLOSE = pd.Timedelta(hours=20)
EXTENDED_EARLY_CLOSE = pd.Timedelta(hours=17)

def session_close(day: dt.date) -> pd.Timedelta:
    early = day.month == 11 and day.weekday() == 4 and (23 <= day.day <= 29) or (day.month in (7, 12) and day.day == (3 if day.month == 7 else 24) and (day.weekday() <= 3))
    return EARLY_CLOSE if early else SESSION_CLOSE

class _NYSEHolidays(AbstractHolidayCalendar):
    rules = [Holiday("New Year's Day", month=1, day=1, observance=sunday_to_monday), USMartinLutherKingJr, USPresidentsDay, GoodFriday, USMemorialDay, Holiday('Juneteenth', month=6, day=19, start_date='2022-01-01', observance=nearest_workday), Holiday('Independence Day', month=7, day=4, observance=nearest_workday), USLaborDay, USThanksgivingDay, Holiday('Christmas Day', month=12, day=25, observance=nearest_workday)]

def session_is_open(moment: pd.Timestamp) -> bool:
    local = moment.tz_convert(NY)
    day = pd.Timestamp(local.date())
    if day.weekday() >= 5 or len(_NYSEHolidays().holidays(day, day)):
        return False
    return SESSION_OPEN <= local - local.normalize() < session_close(day.date())

def extended_close(day: dt.date) -> pd.Timedelta:
    return EXTENDED_EARLY_CLOSE if session_close(day) == EARLY_CLOSE else EXTENDED_CLOSE

def _bar_hours(index: pd.DatetimeIndex) -> pd.Series:
    hours = [min(1.0, (session_close(ts.date()) - (ts - ts.normalize())) / pd.Timedelta(hours=1)) for ts in index]
    return pd.Series(hours, index=index)

def _no_candles() -> pd.DataFrame:
    return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume', 'hours'], index=pd.DatetimeIndex([], tz=NY)).astype(float)

@dataclass
class CandleSet:
    h1: pd.DataFrame
    h2: pd.DataFrame
    h4: pd.DataFrame
    daily: pd.DataFrame
    weekly: pd.DataFrame
    m30: pd.DataFrame = field(default_factory=_no_candles)
    m15: pd.DataFrame = field(default_factory=_no_candles)

def _aggregate_hours(h1: pd.DataFrame, hours: int) -> pd.DataFrame:
    wall = h1.copy()
    wall.index = wall.index.tz_localize(None)
    day = wall.index.normalize()
    offset = pd.Series(wall.index - day, index=wall.index)
    wall['bars'] = 1
    wall['hours'] = _bar_hours(wall.index)
    out = wall.resample(f'{hours}h', origin='start_day', offset='9h30min').agg(_AGG)
    out = out.dropna(subset=['open'])
    last_by_day = offset.groupby(day).max()
    expected = []
    for start in out.index:
        last = last_by_day[start.normalize()]
        s = start - start.normalize()
        expected.append(sum((1 for slot in SLOTS if s <= slot < s + pd.Timedelta(hours=hours) and slot <= last)))
    out['complete'] = out['bars'].to_numpy() == expected
    out['bars'] = out['bars'].astype(int)
    out.index = out.index.tz_localize(NY)
    return out

def _between(frame: pd.DataFrame, start: pd.Timedelta, end: pd.Timedelta) -> pd.DataFrame:
    frame = frame[~frame.index.duplicated(keep='last')].sort_index()
    frame = frame.dropna(subset=['open', 'high', 'low', 'close'])
    wall = frame.index.tz_convert(NY).tz_localize(None)
    since_midnight = wall - wall.normalize()
    return frame[(since_midnight >= start) & (since_midnight < end)]

def _official_session_only(h1: pd.DataFrame) -> pd.DataFrame:
    return _between(h1, SESSION_OPEN, SESSION_CLOSE)

def _length(start: pd.Timestamp, hours: float, close) -> float:
    return min(hours, (close(start.date()) - (start - start.normalize())) / pd.Timedelta(hours=1))

def _extended_candles(half_hours: pd.DataFrame, hours: int) -> pd.DataFrame:
    if half_hours.empty:
        return _no_candles().assign(bars=0, complete=True)
    wall = half_hours.copy()
    wall.index = wall.index.tz_convert(NY).tz_localize(None)
    wall['bars'] = 1
    wall['hours'] = 0.5
    out = wall.resample(f'{hours}h', origin='start_day').agg(_AGG).dropna(subset=['open'])
    out['hours'] = [_length(start, hours, extended_close) for start in out.index]
    present = set(wall.index)
    last_by_day = wall.index.to_series().groupby(wall.index.normalize()).max()
    complete = []
    for start in out.index:
        day = start.normalize()
        official = pd.date_range(day + SESSION_OPEN, day + session_close(day.date()), freq='30min', inclusive='left')
        end = start + pd.Timedelta(hours=hours)
        complete.append(all((t in present for t in official if start <= t < end and t <= last_by_day[day])))
    out['complete'] = complete
    out['bars'] = out['bars'].astype(int)
    out.index = out.index.tz_localize(NY)
    return out

def _confirmation_candles(frame: pd.DataFrame, minutes: int, extended: bool=False) -> pd.DataFrame:
    out = (_between(frame, EXTENDED_OPEN, EXTENDED_CLOSE) if extended else _official_session_only(frame)).copy()
    if out.empty:
        return _no_candles()
    close = extended_close if extended else session_close
    out['hours'] = [_length(ts, minutes / 60, close) for ts in out.index]
    out['bars'] = 1
    out['complete'] = True
    return out

def _clean_daily(daily: pd.DataFrame) -> pd.DataFrame:
    daily = daily[~daily.index.duplicated(keep='last')].sort_index()
    return daily.dropna(subset=['open', 'high', 'low', 'close'])

def _weekly_from_daily(daily: pd.DataFrame) -> pd.DataFrame:
    wall = daily.copy()
    wall.index = wall.index.tz_convert(NY).tz_localize(None).normalize()
    wall['days'] = 1
    agg = {**{k: v for k, v in _AGG.items() if k in ('open', 'high', 'low', 'close', 'volume')}, 'days': 'sum'}
    out = wall.resample('W-FRI').agg(agg).dropna(subset=['open'])
    out['days'] = out['days'].astype(int)
    out.index = out.index.tz_localize(NY)
    return out

def _deep_h4(source: CandleSource, symbol: str, built: pd.DataFrame) -> pd.DataFrame:
    if not hasattr(source, 'h4') or built.empty:
        return built
    own = _confirmation_candles(source.h4(symbol), 240, extended=True)
    older = own[own.index <= built.index[0]]
    return pd.concat([older, built[built.index > older.index[-1]]]) if len(older) else built

def _build_extended(source: CandleSource, symbol: str) -> CandleSet:
    half_hours = _between(source.m30(symbol), EXTENDED_OPEN, EXTENDED_CLOSE)
    daily = _clean_daily(source.daily(symbol))
    return CandleSet(h1=_extended_candles(half_hours, 1), h2=_extended_candles(half_hours, 2), h4=_deep_h4(source, symbol, _extended_candles(half_hours, 4)), daily=daily, weekly=_weekly_from_daily(daily), m30=_confirmation_candles(half_hours, 30, extended=True), m15=_confirmation_candles(source.m15(symbol), 15, extended=True))

def build_candles(source: CandleSource, symbol: str) -> CandleSet:
    if getattr(source, 'extended_hours', False):
        return _build_extended(source, symbol)
    h1 = _official_session_only(source.hourly(symbol))
    daily = _clean_daily(source.daily(symbol))
    extra = {name: _confirmation_candles(getattr(source, name)(symbol), minutes) for name, minutes in (('m30', 30), ('m15', 15)) if hasattr(source, name)}
    return CandleSet(h1=h1.assign(hours=_bar_hours(h1.index), bars=1, complete=True), h2=_aggregate_hours(h1, 2), h4=_aggregate_hours(h1, 4), daily=daily, weekly=_weekly_from_daily(daily), **extra)
