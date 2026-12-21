import json
import logging
import time
import zlib
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
import pandas as pd
log = logging.getLogger('sharia')
SHARIA_LIMITS = {'debt': ('الدين اللي عليه فايدة / القيمة السوقية', 30), 'cash': ('الكاش والأوراق اللي عليها فايدة / القيمة السوقية', 30), 'interest_income': ('دخل الفوايد / إجمالي الإيرادات', 5)}
EXCLUDED = ('bank', 'insurance', 'savings institution', 'finance', 'lending', 'mortgage', 'investment', 'real estate investment trust', 'beer', 'wine', 'liquor', 'beverages: alcoholic', 'distiller', 'tobacco', 'cigarette', 'managed health care', 'casino', 'gaming', 'gambling', 'lottery', 'racetrack', 'financial services', 'reit', 'brewer', 'healthcare plans', 'credit services')
SHARIA_FIELDS = ('market_cap', 'debt', 'cash', 'interest_income', 'revenue')
SHARIA_CACHE = 'sharia.json'
SHARIA_REFRESH = pd.Timedelta(days=7)
SHARIA_JITTER = pd.Timedelta(days=1)
SHARIA_ERROR_BACKOFF = pd.Timedelta(minutes=30)
SHARIA_BUDGET = 180.0
SHARIA_WORKERS = 8
CHUNK_PER_WORKER = 4
MIN_CHUNK_WAIT = 5.0
GIVE_UP_ERRORS = 20
WARN_ERROR_SHARE = 0.1
WARN_MIN_FETCHES = 10

def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number != number else number

def failing_ratio(data: dict | None) -> tuple[str, float] | None:
    figures = {name: _number((data or {}).get(name)) for name in SHARIA_FIELDS}
    if any((v is None for v in figures.values())) or figures['market_cap'] <= 0 or figures['revenue'] <= 0:
        raise ValueError('missing fundamentals')
    bases = {'debt': figures['market_cap'], 'cash': figures['market_cap'], 'interest_income': figures['revenue']}
    for name, (_, limit) in SHARIA_LIMITS.items():
        if figures[name] * 100 >= bases[name] * limit:
            return (name, figures[name] / bases[name] * 100)
    return None

@lru_cache
def _per_dollar(currency: str) -> float | None:
    import yfinance as yf
    return _number(yf.Ticker(f'{currency}=X').info.get('regularMarketPrice'))

def fundamentals_from_yahoo(ticker, per_dollar=_per_dollar) -> dict:
    info = ticker.info or {}
    statement = ticker.income_stmt
    columns = sorted(statement.columns, reverse=True) if statement is not None else []

    def line(column, *labels):
        return next((v for label in labels if (v := _number(statement[column].get(label))) is not None), None)
    revenue_labels = ('Total Revenue', 'Operating Revenue')
    column = next((c for c in columns if line(c, *revenue_labels) is not None), columns[0] if columns else None)
    revenue = line(column, *revenue_labels) if column is not None else None
    interest = line(column, 'Interest Income', 'Interest Income Non Operating') if column is not None else None
    if interest is None and column is not None and ((net := line(column, 'Net Interest Income')) is not None):
        interest = max(0.0, net + abs(line(column, 'Interest Expense') or 0))
    debt, cash = (_number(info.get('totalDebt')), _number(info.get('totalCash')))
    currency = info.get('financialCurrency')
    if currency and currency != 'USD':
        rate = per_dollar(currency)
        debt, cash = (v / rate if v is not None and rate else None for v in (debt, cash))
    business = f"{info.get('sector') or ''} {info.get('industry') or ''}".strip()
    return {'market_cap': _number(info.get('marketCap')), 'debt': debt, 'cash': cash, 'interest_income': interest, 'revenue': revenue if revenue is not None else _number(info.get('totalRevenue')), **({'business': business} if business else {})}

def fetch_fundamentals(symbol: str) -> dict:
    import yfinance as yf
    return fundamentals_from_yahoo(yf.Ticker(symbol))

def _ratios(figures: dict) -> dict | None:
    try:
        failing_ratio(figures)
    except ValueError:
        return None
    return {'debt': figures['debt'] / figures['market_cap'] * 100, 'cash': figures['cash'] / figures['market_cap'] * 100, 'interest_income': figures['interest_income'] / figures['revenue'] * 100}

@dataclass(frozen=True)
class ShariaVerdict:
    status: str
    ratio: str | None = None
    percent: float | None = None

def _verdict_of(entry) -> ShariaVerdict | None:
    figures = entry.get('fundamentals') if isinstance(entry, dict) else None
    if not isinstance(figures, dict):
        return None
    if any((word in str(entry.get('business', '')).lower() for word in EXCLUDED)):
        return ShariaVerdict('dropped', 'activity')
    try:
        failed = failing_ratio(figures)
    except ValueError:
        return ShariaVerdict('missing')
    return ShariaVerdict('dropped', *failed) if failed else ShariaVerdict('passes')

def sharia_verdict(settings_path: Path, symbol: str) -> ShariaVerdict | None:
    try:
        cache = json.loads(Path(settings_path).with_name(SHARIA_CACHE).read_text(encoding='utf-8'))
        return _verdict_of(cache[symbol])
    except (OSError, ValueError, KeyError, TypeError):
        return None

@dataclass
class ShariaReport:
    kept: int = 0
    dropped: int = 0
    missing: int = 0
    pending: int = 0
    attempts: int = 0
    errors: int = 0
    gave_up: bool = False
    out_of_time: bool = False
    seconds: float = 0.0

    @property
    def broad_failure(self) -> bool:
        return self.attempts >= WARN_MIN_FETCHES and self.errors / self.attempts > WARN_ERROR_SHARE

    def line(self) -> str:
        return f'AAOIFI: {self.kept} kept, {self.dropped} dropped, {self.missing} missing data, {self.pending} not checked yet; {self.attempts} fetched ({self.errors} errors) in {self.seconds:.0f}s'

    def warning(self) -> str | None:
        if not self.broad_failure:
            return None
        return f'رادار: فلتر AAOIFI، {self.errors} من {self.attempts} طلب بيانات مالية فشلوا ({round(100 * self.errors / self.attempts)}%) والأسهم دي مستنية الدورة الجاية.'

def _jitter(symbol: str) -> pd.Timedelta:
    return SHARIA_JITTER * (zlib.crc32(symbol.encode()) % 2001 / 1000 - 1)

class ShariaFilter:

    def __init__(self, cache_path: Path, now, fetch=fetch_fundamentals, *, workers: int=SHARIA_WORKERS, budget: float=SHARIA_BUDGET, clock=time.monotonic):
        self.path, self.now, self.fetch = (Path(cache_path), pd.Timestamp(now), fetch)
        self.workers, self.budget, self.clock = (max(1, workers), budget, clock)
        try:
            cache = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            cache = {}
        self.cache = cache if isinstance(cache, dict) else {}
        self.report, self.changed = (ShariaReport(), False)

    def _due(self, symbol: str) -> bool:
        entry = self.cache.get(symbol)
        try:
            if 'retry_at' in entry:
                return self.now >= pd.Timestamp(entry['retry_at'])
            if 'business' not in entry:
                return True
            return self.now >= pd.Timestamp(entry['fetched']) + SHARIA_REFRESH + _jitter(symbol)
        except (KeyError, TypeError, ValueError):
            return True

    def _passes(self, symbol: str) -> bool:
        verdict = _verdict_of(self.cache.get(symbol))
        return verdict is not None and verdict.status == 'passes'

    def _record(self, symbol: str, data) -> None:
        figures = {name: _number((data or {}).get(name)) for name in SHARIA_FIELDS}
        if all((v is None for v in figures.values())):
            raise ValueError('the source returned no figures')
        self.cache[symbol] = {'fetched': self.now.isoformat(), 'fundamentals': figures, 'ratios': _ratios(figures), 'business': str(data.get('business', ''))}
        self.changed = True

    def _record_error(self, symbol: str, error: Exception) -> None:
        entry = self.cache.get(symbol)
        self.cache[symbol] = {**(entry if isinstance(entry, dict) else {}), 'error': repr(error), 'retry_at': (self.now + SHARIA_ERROR_BACKOFF).isoformat()}
        self.changed = True

    def refresh(self, candidates: list[str], limit: int) -> None:
        started = self.clock()
        deadline = started + self.budget
        chunk_size = self.workers * CHUNK_PER_WORKER
        passing = 0
        pool = ThreadPoolExecutor(max_workers=self.workers)
        try:
            for start in range(0, len(candidates), chunk_size):
                if passing >= limit:
                    break
                if self.clock() >= deadline:
                    self.report.out_of_time = True
                    break
                chunk = candidates[start:start + chunk_size]
                due = [s for s in chunk if self._due(s)]
                futures = {pool.submit(self.fetch, s): s for s in due}
                wait(futures, timeout=max(deadline - self.clock(), MIN_CHUNK_WAIT))
                for future, symbol in futures.items():
                    if not future.done():
                        continue
                    self.report.attempts += 1
                    try:
                        self._record(symbol, future.result())
                    except Exception as error:
                        self.report.errors += 1
                        self._record_error(symbol, error)
                        log.warning('sharia_source_error %s: %r', symbol, error)
                self.save()
                passing += sum((self._passes(s) for s in chunk))
                if self.report.errors >= GIVE_UP_ERRORS and self.report.errors * 2 > self.report.attempts:
                    self.report.gave_up = True
                    log.error('sharia: %d of %d fundamentals fetches failed, not asking again this pass', self.report.errors, self.report.attempts)
                    break
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            self.save()
            self.report.seconds = self.clock() - started

    def choose(self, candidates: list[str], limit: int) -> list[str]:
        kept = []
        for symbol in candidates:
            if len(kept) >= limit:
                break
            verdict = _verdict_of(self.cache.get(symbol))
            if verdict is None:
                self.report.pending += 1
            elif verdict.status == 'missing':
                self.report.missing += 1
                log.warning('sharia_data_missing %s', symbol)
            elif verdict.ratio == 'activity':
                self.report.dropped += 1
                log.info('sharia_dropped %s activity', symbol)
            elif verdict.status == 'dropped':
                self.report.dropped += 1
                log.info('sharia_dropped %s %s %.1f%% (limit %d%%)', symbol, verdict.ratio, verdict.percent, SHARIA_LIMITS[verdict.ratio][1])
            else:
                self.report.kept += 1
                kept.append(symbol)
        return kept

    def save(self) -> None:
        if not self.changed:
            return
        self.changed = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1), encoding='utf-8')
