import logging
import re
from pathlib import Path
import pandas as pd
import requests
from follow_up import open_trades
from log_page import stored_day, summary_text, todays_day
from notify import API, LOSS_LINE, layout, level_lines, saudi_time
from sharia import SHARIA_LIMITS, sharia_verdict
from sources import NY
from universe import add_stock, user_added, load_mc_on, load_range, remove_stock, save_mc_on, save_range
NUMBER = '(\\d+(?:[.,]\\d+)?)'
log = logging.getLogger('bot_commands')
TRADES_BUTTON = '📂 صفقاتي'
SUMMARY_BUTTON = '📊 ملخص اليوم'
PRICE_BUTTON = '💲 نطاق السعر'
STATUS_BUTTON = '🤖 حالة البوت'
RULES_BUTTON = '📘 القواعد'
MC_BUTTON = '🔔 رسائل MC'
KEYBOARD = [[TRADES_BUTTON, SUMMARY_BUTTON], [PRICE_BUTTON, STATUS_BUTTON], [RULES_BUTTON, MC_BUTTON]]
MENU_MARK = 'menu_v2.txt'
GUIDE_MARK = 'guide_v4.txt'
MAX_TRADES = 20
RULES = layout('📘 القواعد', ['الإشارة بتوصلك لما كل دول يحصلوا:', '1. التحيز الأسبوعي شراء', '2. السهم صاعد على فريم 4 ساعات', '3. نموذج الدخول DLS يظهر على الساعتين أو الساعة أو 30 أو 15 دقيقة', '4. شمعة ابتلاعية، أو (في الساعة والساعتين) فريم أصغر يأكد الدخول', '5. مفيش أي مانع من موانع الدخول'], ['بنشتري بس، مفيش بيع', 'الدخول بس من 10:15 الصبح لـ 7 المغرب بتوقيت السعودية (في الصيف ساعة بدري)', 'هنقولك تنقل الوقف لسعر الدخول، ولو خرجت على التعادل ممكن يجيلك دخول ثاني'], note=LOSS_LINE)
GUIDE = layout('📌 دليل رادار الأسهم', ['البوت بيفحص أسهم أمريكية شرعية وقت السوق', 'ولما سهم يحقق كل الشروط بيبعتلك إشارة شراء', 'الشراء والبيع بإيدك انت', 'إشارة الدخول بتيجي من 10:15 الصبح لـ 7 المغرب بتوقيت السعودية (في الصيف ساعة بدري)', 'ولو صفقة خرجت على التعادل، ممكن يجيلك دخول ثاني بعد التعادل في نفس اليوم'], ['معنى الكلام اللي هيوصلك:', '💵 الدخول: السعر اللي تشتري بيه', '🛑 الوقف: لو السعر نزل له تبيع، عشان الخسارة ما تكبرش', '🎯 الهدف: السعر اللي تبيع عنده وتاخد مكسبك', 'DLS: شكل من 3 شموع على الساعتين أو الساعة أو 30 أو 15 دقيقة، منه بتطلع إشارة الدخول', 'MC: شمعة نزلت تحت قاع اللي قبلها وقفلت فوق قمتها', 'للمتابعة بس، مش إشارة شراء', 'بتوصلك مرة واحدة في اليوم بالكتير لكل سهم، وتقدر تقفل رسائلها'], ['الفلتر الشرعي:', 'قايمة الأسهم متفلترة بمعيار AAOIFI: الدين والكاش اللي عليهم فايدة أقل من 30% من القيمة السوقية، ودخل الفوايد أقل من 5% من الإيرادات', 'السهم اللي بياناته ناقصة بيتشال', 'الحكم الشرعي النهائي على كل سهم بتاعك إنت', 'تشيل أي سهم: /remove AAPL', 'وتضيف سهم الفلتر شايله: /add AAPL (بيتعلّم إنك إنت اللي ضفته)'], ['الأزرار اللي تحت:', f'{TRADES_BUTTON}: الصفقات المفتوحة', f'{SUMMARY_BUTTON}: اللي حصل النهارده لحد دلوقتي', f'{PRICE_BUTTON}: تغيير أسعار الأسهم اللي بنفحصها', f'{STATUS_BUTTON}: تتأكد إن البوت شغال', f'{RULES_BUTTON}: إمتى بتطلع الإشارة', f'{MC_BUTTON}: تقفل أو تفتح رسائل شمعة MC', 'وتقدر تغير نطاق السعر بالكتابة: /price 0.5 10'], ['⏳ رد الأزرار ممكن ياخد لحد ربع ساعة', 'وبيوصلك أيام السوق بس، من 12 الضهر لـ 4:30 الفجر بتوقيت السعودية (في الصيف ساعة بدري)'], note=LOSS_LINE)
PROFILE_MARK = 'profile_v1.txt'
PROFILE = [('setMyShortDescription', {'short_description': 'إشارات شراء لأسهم أمريكية شرعية، بالدخول والوقف والهدف'}), ('setMyDescription', {'description': f'رادار الأسهم بيفحص أسهم أمريكية شرعية وقت السوق، ولما سهم يحقق الشروط بيبعتلك إشارة شراء فيها الدخول والوقف والهدف.\nالشراء والبيع بإيدك انت.\n{LOSS_LINE}'}), ('setMyName', {'name': 'رادار الأسهم'})]

def _range_text(low: float, high: float) -> str:
    return f'نطاق السعر الحالي: من {low:g} لـ {high:g} دولار'

def _price_text(settings_path: Path) -> str:
    return layout('💲 نطاق السعر', [_range_text(*load_range(settings_path))], ['اختار نطاق من الأزرار', 'أو اكتب مثلًا: /price 0.5 10'])

def _save_new_range(settings_path: Path, low: float, high: float) -> str:
    save_range(settings_path, low, high)
    return layout('✅ تم تغيير نطاق السعر', [_range_text(low, high), 'التغيير يبدأ من الفحص الجاي'])

def _toggle_mc(settings_path: Path) -> str:
    on = not load_mc_on(settings_path)
    save_mc_on(settings_path, on)
    if on:
        return layout('🔔 رسائل MC مفتوحة', ['هتوصلك رسالة لما سهم يعمل شمعة MC', 'مرة واحدة في اليوم بالكتير لكل سهم', 'اضغط الزرار تاني عشان تقفلها'])
    return layout('🔕 رسائل MC مقفولة', ['مش هتوصلك رسائل شمعة MC', 'الأسهم هتفضل ظاهرة في ملخص اليوم', 'اضغط الزرار تاني عشان تفتحها'])

def _why_dropped(settings_path: Path, symbol: str) -> list[str]:
    verdict = sharia_verdict(settings_path, symbol)
    if verdict and verdict.ratio == 'activity':
        return ['فلتر AAOIFI كان شايله: نشاط الشركة مش حلال']
    if verdict and verdict.status == 'dropped':
        label, limit = SHARIA_LIMITS[verdict.ratio]
        return [f'فلتر AAOIFI كان شايله: {label} = {verdict.percent:.1f}% (الحد {limit}%)']
    if verdict and verdict.status == 'missing':
        return ['فلتر AAOIFI كان شايله: بياناته المالية ناقصة']
    return []

def _add_or_remove(command: str, text: str, settings_path: Path) -> str:
    final = 'الحكم الشرعي النهائي عليه بتاعك إنت'
    words = text.split()[1:]
    if not words:
        added = user_added(settings_path)
        if command == '/add' and added:
            return layout('➕ الأسهم اللي إنت ضفتها', [*added], [final])
        return layout('➕ إضافة سهم' if command == '/add' else '➖ شيل سهم', [f'اكتب رمز السهم، مثلًا: {command} AAPL'])
    symbol = words[0].lstrip('$').upper()
    if not re.fullmatch('[A-Z]{1,5}', symbol):
        return layout('مش سهم', [f'{words[0]} مش رمز سهم أمريكي', f'اكتب الرمز بالحروف، مثلًا: {command} AAPL'])
    if command == '/remove':
        remove_stock(settings_path, symbol)
        return layout(f'➖ اتشال {symbol}', ['مش هيتفحص تاني', f'ترجّعه بـ /add {symbol}'])
    add_stock(settings_path, symbol)
    return layout(f'➕ إنت ضفته: {symbol}', ['هيتفحص من الفحص الجاي، وبيتعلّم إنك إنت اللي ضفته', *_why_dropped(settings_path, symbol)], [final], note=f'لو عايز تشيله: /remove {symbol}')

def _trades_text(trades_path: Path, now) -> str:
    trades = open_trades(trades_path)
    if not trades:
        return layout('📂 صفقاتك المفتوحة', ['مفيش صفقة مفتوحة دلوقتي', 'أول ما تطلع إشارة هتوصلك هنا'], when=now)
    blocks = [[t['symbol'], *level_lines(t['entry'], t['entry'] if 'move_stop' in t['sent'] else t['stop'], t['target'])] for t in trades[-MAX_TRADES:]]
    if len(trades) > MAX_TRADES:
        blocks.append([f'و{len(trades) - MAX_TRADES} صفقة أقدم'])
    return layout(f'📂 صفقاتك المفتوحة: {len(trades)}', *blocks, when=now)

def _summary_so_far(day_path: Path, now) -> str:
    day = todays_day(day_path, now)
    if day is None:
        return layout('📊 ملخص اليوم', ['لسه مفيش بيانات النهارده', 'جرّب تاني بعد أول فحص والسوق مفتوح'], when=now)
    return summary_text(day, now, note='', list_mc=True)

def _last_scan(path: Path) -> str:
    try:
        moment = pd.Timestamp(path.read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return 'لسه مفيش'
    return 'لسه مفيش' if pd.isna(moment) else saudi_time(moment)

def _status_text(settings_path: Path, now) -> str:
    state = settings_path.parent
    latest = stored_day(state / 'day.json')
    today = todays_day(state / 'day.json', now)
    low, high = load_range(settings_path)
    return layout('🤖 حالة البوت', [f"آخر فحص: {_last_scan(state / 'last_pass.txt')}", f"عدد الأسهم: {(latest['stocks'] if latest else 'لسه مش معروف')}", f'نطاق السعر: من {low:g} لـ {high:g} دولار', f"إشارات النهارده: {(len(today['signals']) if today else 0)}"])

def reply_for(text: str, settings_path: Path, now: pd.Timestamp | None=None) -> str | None:
    text = text.strip()
    now = pd.Timestamp.now(tz=NY) if now is None else now
    state = Path(settings_path).parent
    if text == TRADES_BUTTON:
        return _trades_text(state / 'trades.json', now)
    if text == SUMMARY_BUTTON:
        return _summary_so_far(state / 'day.json', now)
    if text == STATUS_BUTTON:
        return _status_text(Path(settings_path), now)
    if text == PRICE_BUTTON:
        return _price_text(settings_path)
    if text == RULES_BUTTON:
        return RULES
    if text == MC_BUTTON:
        return _toggle_mc(settings_path)
    if not text.startswith('/'):
        return None
    command = text.split()[0].split('@')[0].lower()
    if command == '/price':
        numbers = re.findall(NUMBER, text)
        if not numbers:
            return _price_text(settings_path)
        if len(numbers) != 2:
            return layout('💲 نطاق السعر', ['اكتب رقمين: أقل سعر وأعلى سعر، مثلًا:', '/price 0.5 10'])
        low, high = sorted((float(n.replace(',', '.')) for n in numbers))
        if low <= 0 or high > 100000:
            return layout('💲 نطاق السعر', ['الأسعار لازم تكون أكبر من صفر، مثلًا:', '/price 0.5 10'])
        return _save_new_range(settings_path, low, high)
    if command in ('/add', '/remove'):
        return _add_or_remove(command, text, settings_path)
    if command in ('/help', '/start'):
        return GUIDE
    return None
PRESETS = [(0.3, 10), (0.5, 10), (1, 5), (1, 10), (5, 20), (10, 50)]
MENU = [{'command': 'price', 'description': 'نطاق سعر الأسهم (اختار من الأزرار)'}, {'command': 'help', 'description': 'شرح الأزرار'}]

def keyboard() -> dict:
    return {'keyboard': [[{'text': label} for label in row] for row in KEYBOARD], 'resize_keyboard': True, 'is_persistent': True}

def price_buttons() -> dict:
    keys = [{'text': f'{low:g} – {high:g} $', 'callback_data': f'price:{low:g}:{high:g}'} for low, high in PRESETS]
    return {'inline_keyboard': [keys[i:i + 2] for i in range(0, len(keys), 2)]}

def _asks_for_range(text: str) -> bool:
    parts = text.strip().split()
    return text.strip() == PRICE_BUTTON or (len(parts) == 1 and parts[0].split('@')[0].lower() == '/price')

def _apply_button(data: str, settings_path: Path) -> str | None:
    try:
        tag, low, high = data.split(':')
        low, high = (float(low), float(high))
    except ValueError:
        return None
    if tag != 'price' or (low, high) not in [(float(a), float(b)) for a, b in PRESETS]:
        return None
    return _save_new_range(settings_path, low, high)

def _remember(path: Path, value) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(str(value), encoding='utf-8')

def _pin_guide(call, chat_id: str, mark: Path) -> None:
    try:
        state = mark.read_text(encoding='utf-8').strip()
    except OSError:
        state = ''
    if state == 'pinned':
        return
    if not state:
        response = call('sendMessage', {'chat_id': chat_id, 'text': GUIDE, 'reply_markup': keyboard()})
        state = str(response.json()['result']['message_id'])
        _remember(mark, state)
    call('pinChatMessage', {'chat_id': chat_id, 'message_id': int(state), 'disable_notification': True})
    _remember(mark, 'pinned')

def _set_profile(call, mark: Path) -> None:
    if mark.exists():
        return
    for method, payload in PROFILE:
        call(method, payload)
    _remember(mark, 'set')

def handle_commands(token: str, chat_id: str, settings_path: Path, offset_path: Path, get=requests.get, post=requests.post, now: pd.Timestamp | None=None) -> int:

    def call(method: str, payload: dict):
        response = post(API.format(token=token, method=method), json=payload, timeout=10)
        response.raise_for_status()
        return response
    try:
        offset = int(Path(offset_path).read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        offset = 0
    now = pd.Timestamp.now(tz=NY) if now is None else now
    menu_mark = Path(offset_path).with_name(MENU_MARK)
    guide_mark = Path(offset_path).with_name(GUIDE_MARK)
    if not menu_mark.exists():
        call('setMyCommands', {'commands': MENU})
        if guide_mark.exists():
            ready = layout('🔘 الأزرار جاهزة', ['اضغط أي زرار تحت', 'الرد بيوصلك مع أول فحص جاي في وقت السوق'])
            call('sendMessage', {'chat_id': chat_id, 'text': ready, 'reply_markup': keyboard()})
        _remember(menu_mark, 'set')
    try:
        _pin_guide(call, chat_id, guide_mark)
    except Exception as error:
        log.error('guide failed: %r', error)
    try:
        _set_profile(call, Path(offset_path).with_name(PROFILE_MARK))
    except Exception as error:
        log.error('bot profile failed: %r', error)
    response = get(API.format(token=token, method='getUpdates'), params={'offset': offset, 'timeout': 0, 'allowed_updates': '["message","callback_query"]'}, timeout=15)
    response.raise_for_status()
    answered = 0
    for update in response.json().get('result', []):
        offset = max(offset, update['update_id'] + 1)
        _remember(offset_path, offset)
        if 'callback_query' in update:
            press = update['callback_query']
            if str(press.get('message', {}).get('chat', {}).get('id')) != str(chat_id):
                continue
            answer = _apply_button(press.get('data') or '', settings_path)
            try:
                call('answerCallbackQuery', {'callback_query_id': press['id'], 'text': 'تم ✓' if answer else ''})
            except Exception as error:
                log.warning('button press not answered: %r', error)
            if answer:
                call('sendMessage', {'chat_id': chat_id, 'text': answer})
                answered += 1
            continue
        message = update.get('message') or {}
        if str(message.get('chat', {}).get('id')) != str(chat_id):
            continue
        text = message.get('text') or ''
        answer = reply_for(text, settings_path, now)
        if answer:
            markup = price_buttons() if _asks_for_range(text) else keyboard()
            call('sendMessage', {'chat_id': chat_id, 'text': answer, 'reply_markup': markup})
            answered += 1
    _remember(offset_path, offset)
    return answered
