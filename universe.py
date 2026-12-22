import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import requests
from sharia import EXCLUDED, SHARIA_CACHE, ShariaFilter, ShariaReport, fetch_fundamentals
SCREENER = 'https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true'
TV_SCANNER = 'https://scanner.tradingview.com/america/scan'
TV_VOLUME = 'average_volume_10d_calc'
TV_COLUMNS = ('name', 'close', TV_VOLUME, 'sector', 'industry', 'type', 'typespecs')
LIST_CACHE = 'stock_list.json'
ROW_FIELDS = ('symbol', 'name', 'lastsale', 'volume', 'sector', 'industry')
MIN_LISTED = 100
SAVED_MAX_AGE = timedelta(days=3)
DEFAULT_MIN, DEFAULT_MAX = (0.5, 10000.0)
DEFAULT_LIMIT = 400
MIN_VOLUME = 500000
EXCLUDED_SYMBOLS = {'AGCC', 'CLOV'}
SHARE_NAMES = ('common stock', 'ordinary share', 'american depositary', 'class a', 'class b')
NOT_SHARES = ('warrant', 'right', 'unit', 'preferred', 'notes', 'debenture', 'depositary share representing')
log = logging.getLogger('universe')

def _price(row: dict) -> float | None:
    try:
        return float(str(row.get('lastsale', '')).replace('$', '').replace(',', ''))
    except ValueError:
        return None

def _volume(row: dict) -> int:
    try:
        return int(float(row.get('volume') or 0))
    except ValueError:
        return 0

def _is_plain_share(row: dict) -> bool:
    symbol, name = (row.get('symbol', ''), (row.get('name') or '').lower())
    if not symbol.isalpha():
        return False
    return any((word in name for word in SHARE_NAMES)) and (not any((word in name for word in NOT_SHARES)))

def _is_excluded_business(row: dict) -> bool:
    if str(row.get('symbol', '')).upper() in EXCLUDED_SYMBOLS:
        return True
    text = f"{row.get('sector', '')} {row.get('industry', '')}".lower()
    return any((word in text for word in EXCLUDED))

def candidates(rows: list[dict], low: float, high: float, min_volume: int=MIN_VOLUME) -> list[str]:
    picked = [r for r in rows if (p := _price(r)) is not None and low <= p <= high and (_volume(r) >= min_volume) and _is_plain_share(r) and (not _is_excluded_business(r))]
    picked.sort(key=_volume, reverse=True)
    return [r['symbol'].upper() for r in picked]

def select(rows: list[dict], low: float, high: float, limit: int=DEFAULT_LIMIT, min_volume: int=MIN_VOLUME, keep=None) -> list[str]:
    symbols = []
    for symbol in candidates(rows, low, high, min_volume):
        if len(symbols) >= limit:
            break
        if keep is None or keep(symbol):
            symbols.append(symbol)
    return symbols

def fetch_rows(get=requests.get) -> list[dict]:
    response = get(SCREENER, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'}, timeout=30)
    response.raise_for_status()
    return response.json()['data']['rows']

def fetch_tradingview_rows(post=requests.post) -> list[dict]:
    query = {'filter': [{'left': 'exchange', 'operation': 'in_range', 'right': ['NASDAQ', 'NYSE', 'AMEX']}, {'left': TV_VOLUME, 'operation': 'egreater', 'right': MIN_VOLUME}], 'columns': list(TV_COLUMNS), 'range': [0, 10000]}
    response = post(TV_SCANNER, json=query, headers={'User-Agent': 'Mozilla/5.0'}, timeout=30)
    response.raise_for_status()
    rows = []
    for item in response.json()['data']:
        stock = dict(zip(TV_COLUMNS, item['d']))
        if stock['type'] == 'dr' or (stock['type'] == 'stock' and 'common' in (stock['typespecs'] or [])):
            rows.append({'symbol': stock['name'], 'name': 'Common Stock', 'lastsale': stock['close'], 'volume': stock[TV_VOLUME], 'sector': stock['sector'], 'industry': stock['industry']})
    return rows

def _load_list(cache: Path, now) -> tuple[list, str, timedelta] | None:
    data = _settings(cache)
    try:
        rows, source, age = (data['rows'], data['source'], now - datetime.fromisoformat(data['saved']))
    except (KeyError, TypeError, ValueError):
        return None
    return (rows, source, age) if isinstance(rows, list) and rows else None

def fetch_stock_rows(cache: Path, now, nasdaq, tradingview) -> tuple[list[dict], str]:

    def fetched(source, name: str) -> list[dict]:
        rows = source()
        if sum((_price(row) is not None and bool(row.get('name')) for row in rows or [])) < MIN_LISTED:
            raise ValueError(f'{name}: not a whole list')
        try:
            _save_settings(cache, source=name, saved=now.isoformat(), rows=[{field: row.get(field) for field in ROW_FIELDS} for row in rows])
        except OSError as error:
            log.error('stock list not saved: %r', error)
        return rows

    def warning(origin: str, age: timedelta) -> str:
        return f'رادار: قايمة Nasdaq فشلت ({failure})، القايمة من {origin}، عمرها {int(age.total_seconds() // 3600)} ساعة.'
    try:
        return (fetched(nasdaq, 'Nasdaq'), '')
    except Exception as error:
        failure = repr(error)
    saved = _load_list(cache, now)
    if saved is None or saved[1] != 'Nasdaq' or saved[2] > SAVED_MAX_AGE:
        try:
            return (fetched(tradingview, 'TradingView'), warning('TradingView مباشرة', timedelta()))
        except Exception as error:
            if saved is None:
                raise RuntimeError(f'Nasdaq: {failure}; TradingView: {error!r}') from error
    rows, source, age = saved
    return (rows, warning(f'آخر نسخة محفوظة من {source}', age))

def _settings(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}

def _save_settings(path: Path, **changes) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({**_settings(path), **changes}), encoding='utf-8')

def load_range(path: Path) -> tuple[float, float]:
    data = _settings(path)
    try:
        return (float(data['min_price']), float(data['max_price']))
    except (ValueError, KeyError, TypeError):
        return (DEFAULT_MIN, DEFAULT_MAX)

def save_range(path: Path, low: float, high: float) -> None:
    _save_settings(path, min_price=low, max_price=high)

def load_mc_on(path: Path) -> bool:
    return _settings(path).get('mc_on') is not False

def save_mc_on(path: Path, on: bool) -> None:
    _save_settings(path, mc_on=on)

def _tickers(path: Path, key: str) -> list[str]:
    value = _settings(path).get(key)
    return [s for s in value if isinstance(s, str)] if isinstance(value, list) else []

def user_added(path: Path) -> list[str]:
    return _tickers(path, 'added')

def user_removed(path: Path) -> list[str]:
    return _tickers(path, 'removed')

def add_stock(path: Path, symbol: str) -> None:
    _save_settings(path, added=[*(s for s in user_added(path) if s != symbol), symbol], removed=[s for s in user_removed(path) if s != symbol])

def remove_stock(path: Path, symbol: str) -> None:
    _save_settings(path, added=[s for s in user_added(path) if s != symbol], removed=[*(s for s in user_removed(path) if s != symbol), symbol])

@dataclass
class StockList:
    symbols: list[str]
    sharia: ShariaReport

def build_pass_list(rows: list[dict], settings_path: Path, now, fetch=None, limit: int=DEFAULT_LIMIT, **filter_options) -> StockList:
    low, high = load_range(settings_path)
    removed = set(user_removed(settings_path))
    sharia = ShariaFilter(Path(settings_path).with_name(SHARIA_CACHE), now, fetch or fetch_fundamentals, **filter_options)
    wanted = [s for s in candidates(rows, low, high) if s not in removed]
    sharia.refresh(wanted, limit)
    symbols = sharia.choose(wanted, limit)
    return StockList(symbols + [s for s in user_added(settings_path) if s not in symbols], sharia.report)

def pass_list(rows: list[dict], settings_path: Path, now, fetch=None, **options) -> list[str]:
    return build_pass_list(rows, settings_path, now, fetch, **options).symbols
