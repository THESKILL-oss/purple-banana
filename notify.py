import os
import sys
import pandas as pd
import requests
from scan_result import McAlert, Signal
from sources import NY
from tradingview import LISTINGS
API = 'https://api.telegram.org/bot{token}/{method}'
TRADINGVIEW = 'https://www.tradingview.com/chart/?symbol={symbol}'
RIYADH = 'Asia/Riyadh'
WEEKDAYS_AR = ['الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']
DIVIDER = '━' * 14
SECOND_ENTRY_AR = 'دخول ثاني بعد التعادل: شمعة ابتلاعية على فريم 15 دقيقة'
LOSS_LINE = '⚠️ الخسارة واردة، وصفقة رابحة بتعوّض خسارتين'
FRAME_AR = {'h1': 'ساعة', 'h2': 'ساعتين', 'm30': '30 دقيقة', 'm15': '15 دقيقة', '4h': '4 ساعات', 'daily': 'يومي'}

def riyadh(moment) -> pd.Timestamp:
    t = pd.Timestamp(moment)
    return (t.tz_localize(NY) if t.tzinfo is None else t).tz_convert(RIYADH)

def frame_phrase(frame: str) -> str:
    return f'فريم {FRAME_AR[frame]}' if frame.startswith('m') else f'ال{FRAME_AR[frame]}'

def saudi_time(moment) -> str:
    t = riyadh(moment)
    half = 'م' if t.hour >= 12 else 'ص'
    return f'{WEEKDAYS_AR[t.weekday()]} {t.day}/{t.month}، {t.hour % 12 or 12}:{t.minute:02d} {half} (السعودية)'

def layout(title: str, *blocks: list[str], when=None, note: str='') -> str:
    lines = [title]
    for block in blocks:
        if block:
            lines += [DIVIDER, *block]
    footer = ([f'🕒 {saudi_time(when)}'] if when is not None else []) + ([note] if note else [])
    if footer:
        lines += ['', *footer]
    return '\n'.join(lines)

def level_lines(entry: float, stop: float, target: float) -> list[str]:
    return [f'💵 الدخول:  {entry:.2f}', f'🛑 الوقف:   {stop:.2f}', f'🎯 الهدف:   {target:.2f}']

def _why(signal: Signal) -> list[str]:
    lines = ['ليه الإشارة دي؟']
    if any((e.kind == 'decision' and e.bias == 'buy' for e in signal.log)):
        lines.append('• الأسبوع: شراء')
    if any((e.rule == 'spm_bullish' and e.passed for e in signal.log)):
        lines.append('• فريم 4 ساعات: صاعد')
    if any((e.rule == 'second_entry' for e in signal.log)):
        return [*lines, f'• {SECOND_ENTRY_AR}']
    engulfing = ' مع شمعة ابتلاعية' if signal.model.endswith('+ EC') else ''
    frame = frame_phrase(signal.frame)
    lines.append(f'• نموذج الدخول: DLS على {frame}{engulfing}')
    return lines

def format_message(signal: Signal) -> str:
    return layout(f'🟢 إشارة شراء: {signal.symbol}', [*level_lines(signal.entry, signal.stop, signal.target), '', f'↗️ لما السعر يوصل {signal.move_stop_price:.2f}', 'انقل الوقف لسعر الدخول'], _why(signal), when=signal.time, note=LOSS_LINE)

def format_chart_caption(signal: Signal) -> str:
    return layout(f'📈 شارت الإشارة: {signal.symbol}', level_lines(signal.entry, signal.stop, signal.target), when=signal.time)

def format_market_open(stocks: int, when) -> str:
    return layout('☀️ السوق فتح', [f'البوت شغال وبيفحص {stocks} سهم', 'أول ما تطلع إشارة هتوصلك هنا'], when=when)

def chart_button(symbol: str) -> dict:
    url = TRADINGVIEW.format(symbol=LISTINGS.get(symbol, symbol).replace('-', '.'))
    return {'inline_keyboard': [[{'text': '📈 افتح الشارت', 'url': url}]]}

def _r(trade, price: float) -> str:
    value = round((price - trade['entry']) / (trade['entry'] - trade['stop']), 1)
    return f'{value:+g}R' if value else '0R'

def format_follow_up(event: str, trade, when=None) -> str:
    entry, stop, target = (trade['entry'], trade['stop'], trade['target'])
    note = ''
    if event == 'move_stop':
        title, stop_now = ('↗️ انقل الوقف', entry)
        news = [f"السعر وصل {trade['move_stop_price']:.2f}", 'انقل الوقف لسعر الدخول دلوقتي']
    elif event == 'target':
        title, stop_now = ('✅ ضرب الهدف', stop)
        news = [f'السعر وصل الهدف {target:.2f}', f'📊 النتيجة: {_r(trade, target)}']
    elif event == 'stop':
        title, stop_now, note = ('❌ ضرب الوقف', stop, LOSS_LINE)
        news = [f'السعر نزل للوقف {stop:.2f}', f'📊 النتيجة: {_r(trade, stop)}']
    elif event == 'breakeven':
        title, stop_now = ('⚪ خروج على التعادل', entry)
        news = ['السعر رجع لسعر الدخول بعد نقل الوقف', f'📊 النتيجة: {_r(trade, entry)}']
    else:
        raise ValueError(f'unknown follow-up event: {event}')
    return layout(f"{title}: {trade['symbol']}", level_lines(entry, stop_now, target), news, when=when, note=note)

def _candle_when(alert: McAlert) -> str:
    if alert.timeframe == 'daily':
        t = alert.candle_time
        return f'{WEEKDAYS_AR[t.weekday()]} {t.day}/{t.month}'
    return saudi_time(alert.candle_time)

def format_mc_digest(alerts: list[McAlert], when=None) -> str:
    candles: dict[str, list[str]] = {}
    for a in sorted(alerts, key=lambda a: (a.timeframe != 'daily', a.candle_time, a.symbol)):
        heading = f'فريم {FRAME_AR.get(a.timeframe, a.timeframe)}، شمعة {_candle_when(a)}'
        candles.setdefault(heading, []).append(a.symbol)
    return layout(f'👀 شمعة MC: {len(alerts)} سهم', *[[heading, ' · '.join(symbols)] for heading, symbols in candles.items()], ['للمتابعة بس، دي مش صفقة ومش إشارة دخول'], when=when)

def _token() -> str:
    token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not token:
        raise RuntimeError('TELEGRAM_BOT_TOKEN is not set')
    return token

class TelegramNotifier:

    def __init__(self, token: str, chat_id: str, post=requests.post):
        self._token, self._chat_id, self._post = (token, chat_id, post)

    @classmethod
    def from_env(cls, post=requests.post):
        token = _token()
        chat_id = os.environ.get('TELEGRAM_CHAT_ID')
        if not chat_id:
            raise RuntimeError('TELEGRAM_CHAT_ID is not set')
        return cls(token, chat_id, post)

    def send_text(self, text: str, reply_markup: dict | None=None) -> None:
        url = API.format(token=self._token, method='sendMessage')
        payload = {'chat_id': self._chat_id, 'text': text}
        if reply_markup:
            payload['reply_markup'] = reply_markup
        self._post(url, json=payload, timeout=10).raise_for_status()

    def send_document(self, path, caption: str='') -> None:
        url = API.format(token=self._token, method='sendDocument')
        with open(path, 'rb') as file:
            self._post(url, data={'chat_id': self._chat_id, 'caption': caption}, files={'document': (os.path.basename(path), file)}, timeout=30).raise_for_status()

    def send_photo(self, path, caption: str='') -> None:
        url = API.format(token=self._token, method='sendPhoto')
        with open(path, 'rb') as file:
            self._post(url, data={'chat_id': self._chat_id, 'caption': caption}, files={'photo': (os.path.basename(path), file)}, timeout=30).raise_for_status()

    def send_market_open(self, stocks: int, when) -> None:
        self.send_text(format_market_open(stocks, when))

    def send_signal(self, signal: Signal) -> None:
        self.send_text(format_message(signal), chart_button(signal.symbol))

    def send_mc_alert(self, alert: McAlert) -> None:
        self.send_mc_digest([alert])

    def send_mc_digest(self, alerts: list[McAlert], when=None) -> None:
        self.send_text(format_mc_digest(alerts, when))

def fetch_chat_id(get=requests.get) -> str | None:
    response = get(API.format(token=_token(), method='getUpdates'), timeout=10)
    response.raise_for_status()
    for update in reversed(response.json().get('result', [])):
        message = update.get('message')
        if message:
            return str(message['chat']['id'])
    return None
if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command == 'chat-id':
        print(fetch_chat_id() or 'no message yet: ask the user to press /start on the bot')
    elif command == 'test':
        TelegramNotifier.from_env().send_text('رادار الأسهم: رسالة تجربة')
        print('sent')
    elif command == 'send-log':
        with open(sys.argv[3], encoding='utf-8') as caption:
            TelegramNotifier.from_env().send_document(sys.argv[2], caption.read())
        print('sent')
    else:
        sys.exit('usage: python notify.py chat-id | test | send-log <file> <caption file>')
