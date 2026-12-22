import json
from html import escape
from pathlib import Path
import pandas as pd
from notify import FRAME_AR, WEEKDAYS_AR, layout, riyadh
from page_style import page
from scan_result import ScanResult
from sources import NY
_CONFIRMATION_OF = {'30m': 'h2', '15m': 'h1'}
_MAX_IN_TEXT = 6
_MAX_MESSAGE = 4096
_WHY = {'no_trade_6_1': 'فاتت 7 إغلاقات يومية من غير ما السعر يطلع', 'no_trade_6_2': 'شمعة 4 ساعات اللي قبل النموذج صاعدة وأكبر من مجموع الثلاث اللي قبلها', 'no_trade_6_3': 'السهم وصل قمة أو قاع يومي، والنموذج ده مش مسموح هناك', 'no_trade_6_4': 'شمعة 2 كانت هابطة قوية والشمعة اللي بعدها ما ابتلعتهاش', 'no_trade_6_5': 'شمعة 3 قفلت فوق فجوة هابطة', 'no_trade_6_7': 'قاع شمعة 1 اتلمس قبل شمعة 3', 'no_confirmation_candles': 'لسه مفيش تأكيد على الفريم الصغير', 'no_spm': 'لسه مفيش تأكيد على الفريم الصغير', 'no_spm_after_candle_3': 'لسه مفيش تأكيد على الفريم الصغير', 'price_reached_candle_2_high': 'السعر وصل قمة شمعة 2 قبل التأكيد', 'next_candle_not_open': 'مستني الشمعة الجاية تفتح', 'entry_not_above_stop': 'سعر الدخول طلع تحت الوقف', 'stale': 'وقت الدخول فات', 'outside_entry_window': 'وقت الدخول برّه 2:15 لحد 11:00 بتوقيت نيويورك'}

def _ny_date(moment) -> str:
    t = pd.Timestamp(moment)
    return (t if t.tzinfo is None else t.tz_convert(NY)).date().isoformat()

def _empty_day(date: str) -> dict:
    return {'date': date, 'stocks': 0, 'signals': {}, 'near': {}, 'mc': {}}

def stored_day(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return {**_empty_day(data['date']), **data}
    except (OSError, ValueError, KeyError, TypeError):
        return None

def todays_day(path: Path, now: pd.Timestamp) -> dict | None:
    day = stored_day(path)
    return day if day and day['date'] == _ny_date(now) else None

def _load(path: Path, date: str) -> dict:
    day = stored_day(path)
    return day if day and day['date'] == date else _empty_day(date)

def _near_misses(result: ScanResult, date: str) -> dict:
    found = {}
    for e in result.log:
        if e.rule == 'dls' and e.passed and (_ny_date(e.facts['candle3']) == date):
            found[e.symbol, e.timeframe] = None
    for e in result.log:
        key = (e.symbol, _CONFIRMATION_OF.get(e.timeframe, e.timeframe))
        if e.passed or key not in found or found[key]:
            continue
        if e.rule.startswith('no_trade_'):
            found[key] = e.rule
        elif e.rule in ('confirmation', 'entry', 'entry_window'):
            found[key] = e.reason
    return {f'{s}|{tf}': {'symbol': s, 'timeframe': tf, 'why': why} for (s, tf), why in found.items() if why}

def update_day(path: Path, result: ScanResult, scanned: int, now: pd.Timestamp) -> dict:
    date = _ny_date(now)
    day = _load(path, date)
    day['stocks'] = max(day['stocks'], scanned)
    for s in result.signals:
        if _ny_date(s.time) != date:
            continue
        day['signals'][f'{s.symbol}|{s.model}|{pd.Timestamp(s.time).isoformat()}'] = {'symbol': s.symbol, 'model': s.model, 'time': pd.Timestamp(s.time).isoformat(), 'entry': s.entry, 'stop': s.stop, 'target': s.target, 'move_stop_price': s.move_stop_price}
    for key, miss in _near_misses(result, date).items():
        if miss['why'] != 'stale' or key not in day['near']:
            day['near'][key] = miss
    signalled = {(s['symbol'], s['model'].split()[0].lower()) for s in day['signals'].values()}
    day['near'] = {k: m for k, m in day['near'].items() if (m['symbol'], m['timeframe']) not in signalled}
    for a in result.alerts:
        if _ny_date(a.candle_time) == date:
            day['mc'][f'{a.symbol}|{a.timeframe}'] = {'symbol': a.symbol, 'timeframe': a.timeframe}
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(day, ensure_ascii=False, indent=1), encoding='utf-8')
    return day

def _title(day: dict) -> str:
    date = pd.Timestamp(day['date'])
    return f'ملخص يوم {WEEKDAYS_AR[date.weekday()]} {date.day}/{date.month}'

def _signals(day: dict) -> list[dict]:
    return sorted(day['signals'].values(), key=lambda s: s['time'])

def _near(day: dict) -> list[dict]:
    return sorted(day['near'].values(), key=lambda m: (m['symbol'], m['timeframe']))

def _mc_symbols(day: dict) -> list[str]:
    return sorted({a['symbol'] for a in day['mc'].values()})

def summary_text(day: dict, when=None, note: str='التفاصيل في الملف 👇', list_mc: bool=False) -> str:
    signals, mc = (_signals(day), _mc_symbols(day))
    found = [f'إشارات الشراء: {len(signals)}' if signals else 'مفيش إشارة شراء النهارده']
    found += [f"• {s['symbol']}: دخول {s['entry']:.2f} · وقف {s['stop']:.2f} · هدف {s['target']:.2f}" for s in signals[:_MAX_IN_TEXT]]

    def message(shown: int) -> str:
        names = [' · '.join(mc[:shown])] if shown else []
        if shown and shown < len(mc):
            names.append(f'و{len(mc) - shown} سهم كمان')
        return layout(f'📊 {_title(day)}', [f"فحصنا {day['stocks']} سهم"], found, [f"أسهم قربت وما اكتملتش: {len({m['symbol'] for m in day['near'].values()})}", f'أسهم عملت شمعة MC (للمتابعة): {len(mc)}', *names], when=when, note=note)
    shown = len(mc) if list_mc else 0
    while shown and len(message(shown)) > _MAX_MESSAGE:
        shown -= 1
    return message(shown)
_CSS = '<style>\nmain{max-width:560px;padding:20px 14px 40px}\nh1{font-size:1.5rem;margin:0}\nh2{font-size:1.05rem;margin:1.8rem 0 .6rem}\n.sub{color:var(--muted);font-size:.9rem;margin:.2rem 0 1rem}\n.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}\n.tile,.box{background:var(--card);border:1px solid var(--line);border-radius:16px;box-shadow:var(--shadow)}\n.tile{padding:12px 6px;text-align:center;font-size:.8rem;color:var(--muted);line-height:1.4}\n.tile b{display:block;font-size:1.9rem;color:var(--text);line-height:1.3}\n.tile.hot b{color:var(--ok)}\n.box{padding:14px 16px;margin:8px 0}\n.head{display:flex;justify-content:space-between;align-items:baseline;gap:8px}\n.sym{font-size:1.15rem;font-weight:700;direction:ltr}\n.tag{color:var(--muted);font-size:.8rem}\n.prices{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin-top:10px;text-align:center}\n.prices div{background:var(--head);border-radius:10px;padding:6px;font-size:.75rem;color:var(--muted)}\n.prices b{display:block;font-size:1.05rem;color:var(--text)}\n.prices .stop b{color:var(--bad)}.prices .target b{color:var(--ok)}\n.why{margin:4px 0 0;font-size:.9rem}\n.chips{display:flex;flex-wrap:wrap;gap:6px;direction:ltr;justify-content:flex-end}\n.chips span{background:var(--card);border:1px solid var(--line);border-radius:99px;padding:3px 12px;font-size:.85rem}\n</style>'

def _tile(number: int, label: str, hot: bool=False) -> str:
    return f"""<div class="tile{(' hot' if hot else '')}"><b>{number}</b>{label}</div>"""

def _signal_box(s: dict) -> str:
    when = riyadh(s['time'])
    prices = ''.join((f'<div class="{css}">{label}<b>{s[key]:.2f}</b></div>' for css, label, key in (('entry', 'الدخول', 'entry'), ('stop', 'الوقف', 'stop'), ('target', 'الهدف', 'target'))))
    return f"""<div class="box"><div class="head"><span class="sym">{escape(s['symbol'])}</span><span class="tag"><bdi>{escape(s['model'])}</bdi> · الساعة {when:%H:%M} بتوقيت السعودية</span></div><div class="prices">{prices}</div><p class="why">انقل الوقف لسعر الدخول لما السعر يوصل {s['move_stop_price']:.2f}</p></div>"""

def _near_box(m: dict) -> str:
    return f"""<div class="box"><div class="head"><span class="sym">{escape(m['symbol'])}</span><span class="tag">فريم {FRAME_AR.get(m['timeframe'], escape(m['timeframe']))}</span></div><p class="why">{_WHY.get(m['why'], 'شرط من الشروط ما اكتملش')}</p></div>"""

def render_log_page(day: dict) -> str:
    signals, near, mc = (_signals(day), _near(day), _mc_symbols(day))
    body = [_CSS, f'<h1>{_title(day)}</h1>', f"""<p class="sub">فحصنا {day['stocks']} سهم · يوم السوق الأمريكي</p>""", '<div class="tiles">', _tile(len(signals), 'إشارة شراء', bool(signals)), _tile(len({m['symbol'] for m in near}), 'قربت وما اكتملتش'), _tile(len(mc), 'شمعة MC'), '</div>', '<h2>إشارات الشراء</h2>']
    body += [_signal_box(s) for s in signals] or ['<div class="box">مفيش إشارة اكتملت فيها كل الشروط النهارده.</div>']
    if near:
        body += ['<h2>قربت وما اكتملتش</h2>', '<p class="sub">النموذج اتكوّن بس في شرط منعه. دي مش صفقات.</p>', *map(_near_box, near)]
    if mc:
        body += ['<h2>شمعة MC</h2>', '<p class="sub">للمتابعة بس، مش إشارة دخول.</p>', '<div class="chips">' + ''.join((f'<span>{escape(s)}</span>' for s in mc)) + '</div>']
    return page('ملخص الرادار', ''.join(body))
