import io
import json
from datetime import date, datetime, timedelta
import os
import requests
import re
import random
import time

# --- НАЛАШТУВАННЯ ПОГОДИ ---
WEATHER_API = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude=50.2699&longitude=34.3961"
    "&hourly=temperature_2m,apparent_temperature,precipitation_probability,"
    "precipitation,weathercode,windspeed_10m,winddirection_10m,cloudcover"
    "&daily=weathercode,temperature_2m_max,temperature_2m_min"
    "&timezone=Europe%2FKiev&forecast_days=3"
)

SITE_URL = "https://mixaua\\.github\\.io/Grafik"

# --- РЕЖИМ БОТА ---
# "cyclic" — Ульянівська підстанція (3 доби, 06:00–06:00), "gpv" — звичайний графік із database.json (черга 6.2)
BOT_MODE = "cyclic"
CYCLIC_QUEUE = "П3"
CYCLIC_ANCHOR_DATE = date(2026, 12, 28)  # День 1 (06:00–06:00)
CYCLIC_QUEUE_INDEX = {"П1": 0, "П2": 1, "П3": 2}
CYCLIC_LINES = {
    "П1": "ПС «Улянівка», ПЛ-35кВ Вири + ПС «ВХП» + РП-1 + РП-2",
    "П2": "ПС «Улянівка», ПЛ-35кВ Білопілля з відг. на Куянівку + ПС СХТ, Ворожба, Річки, Елеватор",
    "П3": "ПС «Улянівка», ПЛ-35кВ Луциківка, ПЛ-35кВ Озерна, ПЛ-10кВ Улянівка, Курасово, Зерносховище, Терещенки, Комплекс, Супрунівка",
}

def get_cycle_index(target_date: date) -> int:
    return (target_date - CYCLIC_ANCHOR_DATE).days % 3

def get_active_cycle_day_number(now: datetime) -> int:
    base = now.date() - timedelta(days=1) if now.hour < 6 else now.date()
    return get_cycle_index(base) + 1

def get_cyclic_day_slots(queue_name: str, target_date: date):
    q_idx = CYCLIC_QUEUE_INDEX[queue_name]
    prev_c = get_cycle_index(target_date - timedelta(days=1))
    cur_c = get_cycle_index(target_date)
    slots = []
    if q_idx == (0 + prev_c) % 3:
        slots.append("00:00-06:00")
    if q_idx == (0 + cur_c) % 3:
        slots.append("06:00-11:00")
    if q_idx == (1 + cur_c) % 3:
        slots.append("11:00-15:00")
    if q_idx == (2 + cur_c) % 3:
        slots.append("15:00-20:00")
    if q_idx == (0 + cur_c) % 3:
        slots.append("20:00-00:00")
    return slots

# --- КАСКАД МОДЕЛЕЙ (від основної до резервної) ---
GEMINI_MODELS = [
    "gemini-3.1-flash-lite",          # Основна: 15 RPM, 500 RPD
    "gemini-2.5-flash",               # Запасна 1: 5 RPM, 20 RPD
    "gemini-2.5-flash-lite",          # Запасна 2: 10 RPM, 20 RPD
    "gemini-2.0-flash-lite",          # Резерв: стабільна
]
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# --- ФОРМАТУВАННЯ ---
def escape_markdown_v2(text: str) -> str:
    escape_chars = r'_*[]()~`>#+-=|{}.!'
    text = str(text).replace('\\', '\\\\')
    return re.sub(f'([{re.escape(escape_chars)}])', r'\\\1', text)

def format_time_display(total_minutes):
    h = (int(total_minutes) // 60) % 24
    m = int(total_minutes) % 60
    return f"{h:02d}:{m:02d}"

def calculate_duration_from_min(start_m, end_m):
    total_minutes = int(end_m - start_m)
    hours = total_minutes // 60
    minutes = total_minutes % 60
    if hours > 0 and minutes > 0: return f"{hours} год. {minutes} хв."
    elif hours > 0: return f"{hours} год."
    elif minutes > 0: return f"{minutes} хв."
    return "0 хв."

def get_time_icon(total_minutes):
    hour = (int(total_minutes) // 60) % 24
    return "☀️" if 6 <= hour < 20 else "🌙"

# --- ПОРАДИ (РАНДОМ) ---
def get_legacy_tip(event_type):
    tips_off = [
        "🌗 Зараз стане трішки темніше, але це не надовго. Заряджайте пристрої!",
        "⏸️ Світло вимкнуть ненадовго. Час для теплого настрою та філіжанки кави.",
        "🔋 Перевірте павербанки! Скоро переходимо на автономний режим.",
        "🌘 Темрява — це просто відсутність світла, а не надії. Тримайтеся!",
        "⚡ Готуємось до відключення. Все буде Україна!",
        "🕯️ Час підготувати свічки та ліхтарики. Ми впораємося, ми разом!",
        "📱 Останній шанс зарядити гаджети. Блекаут вже поруч!",
        "💪 Ще одне відключення — ще один шанс почути тишу і зібратись з думками. Тримаємось!",
        "🌃 Пора перевірити автономні джерела живлення. Скоро темрява.",
        "🔦 Приготуйте ліхтарики та павербанки. Світло ненадовго піде на перепочинок.",
        "☕ Час для затишку при свічках. Все буде добре!"
    ]
    tips_on = [
        "⏳ От-от з'явиться світло! Готуйтеся вмикати улюблені прилади.",
        "🔋 Скоро буде світло. Життя повертається у звичний ритм!",
        "💡 Світло вже на підході. Блекаут тимчасово відступив!",
        "🔥 Світло повертається! Дякуємо енергетикам за працю.",
        "✨ Ще кілька хвилин — і будемо з електрикою. Гарного вам настрою!",
        "🎉 Готуйте чайники! Світло вже майже тут. А це значить час запашної кави",
        "⚡ На зв'язку гарні новини! Незабаром запалаємо лампочки і настрій.",
        "🌟 Світло повертається. Тримайтеся, ще трохи!",
        "💫 Електрика вже в дорозі. Підготуйте список справ!",
        "🔌 Розетки знову в грі! Скоро можна буде все підключити.",
        "☀️ Цей час невпинно наближається! Світло майже тут."
    ]
    return random.choice(tips_off if event_type == "off" else tips_on)

# --- ЛІТЕРАТУРНИЙ БЛОК ---
def get_literature_tip(event_type):
    lit_path = 'scripts/literature.json'
    state_path = 'scripts/state.json'
    try:
        with open(lit_path, 'r', encoding='utf-8') as f:
            lit_data = json.load(f)
    except Exception as e:
        print(f"❌ Помилка завантаження literature.json: {e}")
        return None

    key = "ON_event" if event_type == "on" else "OFF_event"
    quotes = lit_data.get(key, [])
    if not quotes: return None

    state = {"ON_event_index": 0, "OFF_event_index": 0}
    if os.path.exists(state_path):
        try:
            with open(state_path, 'r', encoding='utf-8') as f:
                state = json.load(f)
        except: pass

    idx_key = f"{key}_index"
    current_idx = state.get(idx_key, 0)
    if current_idx >= len(quotes): current_idx = 0
    
    quote = quotes[current_idx]
    print(f"📖 [LIT DEBUG] Тип: {event_type}, Взято ID: {quote.get('id')}, Автор: {quote.get('author')}")
    
    state[idx_key] = (current_idx + 1) % len(quotes)
    try:
        with open(state_path, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=4)
    except: pass
    return quote

# --- ВІДПРАВКА ---
def send_telegram_message(message_text, button_text=None, button_url=None):
    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {'chat_id': chat_id, 'text': message_text, 'parse_mode': 'MarkdownV2'}
    if button_text and button_url:
        payload['reply_markup'] = {
            'inline_keyboard': [[{'text': button_text, 'url': button_url}]]
        }
    try:
        response = requests.post(url, json=payload, timeout=15)
    except Exception as e:
        print(f"⚠️ Telegram sendMessage помилка мережі/таймауту: {e}")
        return False
    if not response.ok:
        print(f"⚠️ Telegram відповів помилкою: {response.status_code} — {response.text}")
        return False
    return True

def _delete_telegram_message(message_id):
    """Безпечно видаляє попереднє повідомлення в каналі (best-effort, без падінь при відмові)."""
    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id or not isinstance(message_id, int) or message_id <= 0:
        return False
    url = f"https://api.telegram.org/bot{bot_token}/deleteMessage"
    try:
        resp = requests.post(url, json={'chat_id': chat_id, 'message_id': message_id}, timeout=12)
        if resp.ok:
            print(f"🧹 Стару картку (msg_id={message_id}) видалено.")
            return True
        print(f"ℹ️ Не вдалося видалити стару картку (msg_id={message_id}): {resp.status_code}")
    except Exception as e:
        print(f"ℹ️ deleteMessage помилка (msg_id={message_id}): {e}")
    return False

def _send_telegram_photo_ex(png_bytes, caption=None, button_text=None, button_url=None, reply_markup=None):
    """Надсилає фото в Telegram і повертає кортеж (ok, message_id)."""
    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id:
        return (False, None)
    url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
    data = {'chat_id': chat_id}
    if caption:
        data['caption'] = caption
        data['parse_mode'] = 'MarkdownV2'
    if reply_markup is not None:
        data['reply_markup'] = json.dumps(reply_markup)
    elif button_text and button_url:
        data['reply_markup'] = json.dumps({
            'inline_keyboard': [[{'text': button_text, 'url': button_url}]]
        })
    files = {'photo': ('schedule.jpg', png_bytes, 'image/jpeg')}
    try:
        response = requests.post(url, data=data, files=files, timeout=20)
    except Exception as e:
        print(f"⚠️ Telegram sendPhoto помилка мережі/таймауту: {e}")
        return (False, None)
    if not response.ok:
        print(f"⚠️ Telegram sendPhoto відповів помилкою: {response.status_code} — {response.text}")
        return (False, None)
    msg_id = None
    try:
        msg_id = (response.json().get("result") or {}).get("message_id")
    except Exception:
        pass
    return (True, msg_id)

def send_telegram_photo(png_bytes, caption=None, button_text=None, button_url=None, reply_markup=None):
    ok, _ = _send_telegram_photo_ex(
        png_bytes, caption=caption, button_text=button_text, button_url=button_url, reply_markup=reply_markup
    )
    return ok

SCHEDULE_INACTIVE_NOTE = "На час аварійних відключень графік НЕ ДІЄ!"
OBL_GAV_QUEUE_NOTE = "Черга за графіками аварійних відключень не співпадає з чергою при погодинних, зверніть на це увагу!"
OBL_GAV_TIME_NOTE = "При ГАВ немає визначеного часу відновлення розподілу електроенергії, бо це аварійна ситуація."
DISCLAIMER_TEXT = f"{SCHEDULE_INACTIVE_NOTE} {OBL_GAV_TIME_NOTE}"

def get_gav_status():
    """Читає прапорець ГАВ із database.json (read-only). Повертає active=True лише поки не минув TTL."""
    db_path = 'database.json'
    try:
        if not os.path.exists(db_path):
            return {"active": False, "until": None, "updated_at": ""}
        with open(db_path, 'r', encoding='utf-8') as f:
            db = json.load(f)
        until = db.get("gav_active_until")
        if db.get("gav_active") and isinstance(until, (int, float)) and time.time() < until:
            return {
                "active": True,
                "until": until,
                "updated_at": str(db.get("gav_updated_at") or "").strip(),
            }
    except Exception as e:
        print(f"⚠️ Не вдалося прочитати статус ГАВ: {e}")
    return {"active": False, "until": None, "updated_at": ""}

def get_community_outages(db_path='database.json'):
    """Читає активні (не прострочені) підтверджені аварійні інтервали з database.json (read-only)."""
    try:
        if not os.path.exists(db_path):
            return []
        with open(db_path, 'r', encoding='utf-8') as f:
            db = json.load(f)
        now_ts = time.time()
        out = []
        for item in db.get("community_outages") or []:
            s_ts = item.get("start_ts")
            e_ts = item.get("end_ts")
            if isinstance(s_ts, (int, float)) and isinstance(e_ts, (int, float)) and e_ts > s_ts and e_ts > now_ts:
                out.append(item)
        return out
    except Exception as e:
        print(f"⚠️ Не вдалося прочитати community_outages: {e}")
        return []

GRID_DEFAULT_LEVEL = 66
GRID_VOTE_THRESHOLD = 10  # різниця між реакціями (👻 - ⚡ >= 10 або ⚡ - 👻 >= 10)
REACTION_ON = "⚡"
REACTION_OFF = "👻"
GRID_ACTIVE_LEGEND_LEVELS = (0, 66)  # пізніше (0, 33, 66, 100), коли буде адмін із даними
GRID_MODE_NOTES = {
    66: "Режим 48/24: підстанція зараз живить 2 із 3 черг одночасно — так система лишається стійкою без перевантаження, а кожна черга має рівний цикл за 3 доби.",
    0: "При дефіциті резерву позапланове вимкнення захищає обладнання підстанції.",
}
GRID_LEVELS = {
    0: {
        "level": 0,
        "segments": 0,
        "range": "0–33%",
        "title": "Аварійний режим",
        "legend_desc": "графік на паузі",
        "short_sub": "Поза графіком",
        "header": "АВАРІЙНИЙ РЕЖИМ",
        "badge": "Не діє",
        "accent": "#DC4C4C",
        "row_bg": "#FBE8E8",
        "row_border": "#DC4C4C",
        "pill_bg": "#FBE3E3",
        "pill_fg": "#B53030",
    },
    33: {
        "level": 33,
        "segments": 2,
        "range": "33–66%",
        "title": "Жорсткі обмеження (24/48)",
        "legend_desc": "1 черга з 3",
        "short_sub": "Режим 24/48",
        "header": "ГРАФІК ВІДКЛЮЧЕНЬ",
        "badge": "Обмеження",
        "accent": "#F59E0B",
        "row_bg": "#F7EBD2",
        "row_border": "#F59E0B",
        "pill_bg": "#FEF3C7",
        "pill_fg": "#92400E",
    },
    66: {
        "level": 66,
        "segments": 3,
        "range": "66–100%",
        "title": "Стандартний режим (48/24)",
        "legend_desc": "2 із 3 черг одночасно",
        "short_sub": "Режим 48/24",
        "header": "ГРАФІК ВІДКЛЮЧЕНЬ",
        "badge": "Сьогодні",
        "accent": "#169E60",
        "row_bg": "#D9ECE2",
        "row_border": "#169E60",
        "pill_bg": "#DCF3E5",
        "pill_fg": "#117A48",
    },
    100: {
        "level": 100,
        "segments": 4,
        "range": "100%",
        "title": "Без обмежень",
        "legend_desc": "усі 3 черги",
        "short_sub": "Без відключень",
        "header": "СТАН МЕРЕЖІ",
        "badge": "Без обмежень",
        "accent": "#169E60",
        "row_bg": "#DCE8E1",
        "row_border": "#169E60",
        "pill_bg": "#DCF3E5",
        "pill_fg": "#117A48",
    },
}

def _normalize_grid_level(value):
    try:
        iv = int(value)
    except Exception:
        return GRID_DEFAULT_LEVEL
    return iv if iv in GRID_LEVELS else GRID_DEFAULT_LEVEL

GRID_SOURCE_META = {
    "subscribers": {
        "badge": "Картку сформовано за реакцією: підписників",
        "caption": "👥 Картку сформовано за реакцією: підписників",
        "short": "За реакцією підписників",
        "bg": "#EFF6FF",
        "border": "#93C5FD",
        "fg": "#1E40AF",
    },
    "admin": {
        "badge": "Картку сформовано за реакцією: адміністратора",
        "caption": "🛠 Картку сформовано за реакцією: адміністратора",
        "short": "За реакцією адміністратора",
        "bg": "#F3E8FF",
        "border": "#C4B5FD",
        "fg": "#5B21B6",
    },
}

GRID_CARD_MAX_AGE_SEC = 22 * 3600  # запас 2 год до автовидалення повідомлень у каналі (24 год)

def get_grid_state(db_path='database.json'):
    """Читає поточний стан батарейки мережі з database.json (read-only)."""
    default_state = {
        "level": GRID_DEFAULT_LEVEL,
        "source": "default",
        "source_note": "",
        "updated_at": "",
        "slot_key": "",
        "active_message_id": 0,
        "active_message_ts": 0,
        "reactions_on": 0,
        "reactions_off": 0,
    }
    try:
        if not os.path.exists(db_path):
            return default_state
        with open(db_path, 'r', encoding='utf-8') as f:
            db = json.load(f)
        gs = db.get("grid_state")
        if not isinstance(gs, dict):
            return default_state
        amid = gs.get("active_message_id", 0)
        amts = gs.get("active_message_ts", 0)
        return {
            "level": _normalize_grid_level(gs.get("level", GRID_DEFAULT_LEVEL)),
            "source": str(gs.get("source") or "default"),
            "source_note": str(gs.get("source_note") or "").strip(),
            "updated_at": str(gs.get("updated_at") or "").strip(),
            "slot_key": str(gs.get("slot_key") or "").strip(),
            "active_message_id": int(amid) if isinstance(amid, int) else 0,
            "active_message_ts": int(amts) if isinstance(amts, (int, float)) else 0,
            "reactions_on": int(gs.get("reactions_on", 0) or 0),
            "reactions_off": int(gs.get("reactions_off", 0) or 0),
        }
    except Exception as e:
        print(f"⚠️ Не вдалося прочитати grid_state: {e}")
        return default_state

def get_latest_grid_card_info(grid_state, state, now_dt=None):
    """Повертає (message_id, sent_ts) найсвіжішої опублікованої картки з database.json і state.json."""
    db_mid = int((grid_state or {}).get("active_message_id") or 0)
    db_ts = int((grid_state or {}).get("active_message_ts") or 0)
    st_mid = int((state or {}).get("grid_card_message_id") or 0) if isinstance((state or {}).get("grid_card_message_id"), int) else 0
    st_ts = int((state or {}).get("grid_card_sent_ts") or 0) if isinstance((state or {}).get("grid_card_sent_ts"), (int, float)) else 0

    if st_mid >= db_mid and st_mid > 0:
        mid, ts = st_mid, st_ts
    elif db_mid > 0:
        mid, ts = db_mid, db_ts
    else:
        return 0, 0

    # Фолбек для старих записів, створених до появи active_message_ts / grid_card_sent_ts
    if ts <= 0 and now_dt is not None:
        upd = str((grid_state or {}).get("updated_at") or "").strip()
        if upd:
            try:
                parsed = datetime.strptime(f"{now_dt.year}.{upd}", "%Y.%d.%m %H:%M")
                kyiv_tz = ZoneInfo("Europe/Kyiv")
                ts = int(parsed.replace(tzinfo=kyiv_tz).timestamp())
            except Exception:
                ts = 0
        if ts <= 0:
            gdate = str((state or {}).get("grid_card_date") or "").strip()
            if gdate:
                try:
                    parsed = datetime.strptime(gdate, "%Y-%m-%d")
                    kyiv_tz = ZoneInfo("Europe/Kyiv")
                    ts = int(parsed.replace(tzinfo=kyiv_tz).timestamp())
                except Exception:
                    ts = 0
    return mid, ts

def is_planned_off_now(merged_events, now_m_total):
    """Перевіряє, чи зараз за плановим графіком світло має бути вимкнене."""
    for ev in merged_events or []:
        if ev['start'] <= now_m_total < ev['end']:
            return True
    return False

def build_grid_card_reply_markup(site_url):
    """Чиста inline-кнопка під карткою (голосування працює через реакції ⚡ / 👻)."""
    return {'inline_keyboard': [[{'text': 'Повний графік ↗', 'url': site_url}]]}

def merge_community_outages(base_events, day_start_dt, outages):
    """Накладає підтверджені аварійні інтервали поверх базових подій без зміни формули циклу."""
    events = [dict(ev) for ev in (base_events or [])]
    try:
        from zoneinfo import ZoneInfo
        kyiv_tz = ZoneInfo("Europe/Kiev")
    except Exception:
        kyiv_tz = None

    day_start_naive = day_start_dt.replace(tzinfo=None)
    for item in outages or []:
        s_ts = item.get("start_ts")
        e_ts = item.get("end_ts")
        if not isinstance(s_ts, (int, float)) or not isinstance(e_ts, (int, float)) or e_ts <= s_ts:
            continue
        if kyiv_tz is not None:
            s_dt = datetime.fromtimestamp(s_ts, tz=kyiv_tz).replace(tzinfo=None)
            e_dt = datetime.fromtimestamp(e_ts, tz=kyiv_tz).replace(tzinfo=None)
        else:
            s_dt = datetime.fromtimestamp(s_ts)
            e_dt = datetime.fromtimestamp(e_ts)
        st = int(round((s_dt - day_start_naive).total_seconds() / 60.0))
        et = int(round((e_dt - day_start_naive).total_seconds() / 60.0))
        if et <= 0 or st >= 3 * 1440:
            continue
        events.append({'start': max(0, st), 'end': min(3 * 1440, et)})

    events.sort(key=lambda x: (x['start'], x['end']))
    merged = []
    for ev in events:
        if merged and merged[-1]['end'] >= ev['start']:
            merged[-1]['end'] = max(merged[-1]['end'], ev['end'])
        else:
            merged.append(ev)
    return merged

def send_literature_notif(quote, event_type, event_time=None, diff=None):
    on_greetings = [
        "Тихо зазирнув у ваші плани... Світло вже на підході! Поки воно ще в дорозі, пропоную хвилинку для роздумів. Не сумуйте, скоро буде трішки світліше!",
        "Привіт! Перевірив систему — все за розкладом. До увімкнення ще є час, тож вирішив не приходити з порожніми руками. Ось вам літературна пауза від мене.",
        "Я тут на мить прокинувся... Бачу, ви теж чекаєте на вогники? Поки ми в одній команді очікування, тримайте дещо для натхнення. Повернусь, коли треба буде діяти!",
        "Мої датчики кажуть, що скоро буде світло! А поки я готуюся до старту, ось вам трохи поживи для розуму. Відпочивайте, я на зв'язку.",
        "Вітаю друзі! Провів невеликий моніторинг — світло до нас прийде незабаром. Поки ви чекаєте, ось вам дещо цікаве для душі. Я ще заскочу перед увімкненням!",
        "Привітання від вашого енергетичного помічника! Бачу, що світло вже готується до виходу. Поки воно налаштовується, тримайте літературний перекус від мене.",
        "Пробудився трохи раніше й вирішив перевірити графік. Так, світло вже майже тут! Поки ви очікуєте, ось вам щось для натхнення. До зустрічі перед ввімкненням!",
        "Привіт! Пробіг повз серверну й побачив, що світло вже на низькому старті. Поки воно готується, пропоную скоротати час за цікавою літературою.",
        "Ваш бот на зв'язку! Перевірив всі показники — увімкнення відбудеться згідно плану. А поки маємо час, тримайте невеличку цікавинку для гарного настрою!",
        "Заглянув перевірити ситуацію — все йде за планом, світло вже в дорозі! Поки ви чекаєте на електрику, ось вам дещо для роздумів. Скоро побачимось знову!"
    ]
    off_greetings = [
        "Друзі, зазирнув у графік — темрява вже готує свій вихід. Поки лампи ще світять, ловіть дещо цікаве для внутрішнього тепла. Нехай ці слова зігрівають вас у темні години очікувань.",
        "Пробігав повз і вирішив нагадати: скоро відключення електрики. Поки є можливість почитати з екрана без ліхтарика — тримайте літературну цікавинку від вашого бота!",
        "Перевірив черги... Так, скоро вимкнення. Але не варто засмучуватися! Поки маємо час, пропоную трохи зануритися в літературу. А я піду перевірю свої акумулятори.",
        "Бот на зв'язку! Бачу, що скоро за планом вимкнення але не зараз. Вирішив заздалегідь підняти вам настрій добрим словом. Тримайте, а я ще повернусь із точним часом!",
        "Привіт! Перевірив розклад і бачу, що скоро відключення. Поки світло ще освітлює ваші екрани, тримайте щось для душі. Готуйте свічки, скоро повернусь!",
        "Привіт! Заглянув у систему — вимкнення вже планується. Але не поспішаймо засмучуватися! Ось вам дещо цікаве на час очікування.",
        "Ваш електронний товариш знову тут! Бачу, що блекаут уже не за горами. Поки маємо світло, давайте проведемо час з користю — тримайте літературну хвилинку!",
        "Вітаю друзі! Моніторив графік і помітив наближення відключення. Вирішив не чекати останньої хвилини та поділитися з вами чимось особливим. Тримайтеся!",
        "Зайшов перевірити стан справ — так, вимкнення на підході. Але це не привід сумувати! Ось вам дещо для натхнення перед темрявою. Повернусь ближче до події!",
        "Вітаю! Переглянув розклад і бачу, що скоро світло піде відпочивати. Поки воно ще з нами, тримайте літературну паузу від мене. До зустрічі перед відключенням!"
    ]
    gav = get_gav_status()
    title = "💡 *Передчуття світла\\.\\.\\.*" if event_type == "on" else "🌙 *Роздуми при свічках\\.\\.\\.*"
    greeting = random.choice(on_greetings if event_type == "on" else off_greetings)
    time_line = ""
    if event_time is not None and diff is not None:
        ev_label = "Увімкнення" if event_type == "on" else "Вимкнення"
        ev_time_str = escape_markdown_v2(format_time_display(event_time))
        remain_str = escape_markdown_v2(calculate_duration_from_min(0, diff))
        time_line = f"\n⏰ *{ev_label} о {ev_time_str}* \\(через {remain_str}\\)"
    gav_line = ""
    if gav["active"]:
        gav_line = f"⚠️ *Увага\\! Діють аварійні відключення \\(ГАВ\\)\\.*\n{escape_markdown_v2(OBL_GAV_QUEUE_NOTE)}\n\n"
    disclaimer_line = f"\n\nℹ️ _{escape_markdown_v2(DISCLAIMER_TEXT)}_"
    msg = (
        f"{gav_line}{title}{time_line}\n\n"
        f"🤖 _{escape_markdown_v2(greeting)}_\n\n"
        f"📖 *«{escape_markdown_v2(quote.get('text', ''))}»*\n\n"
        f"👤 *{escape_markdown_v2(quote.get('author', ''))}*\n"
        f"{escape_markdown_v2(quote.get('about_author', ''))}\n\n"
        f"📚 *Про текст:* {escape_markdown_v2(quote.get('about_text', ''))}\n\n"
        f"✍️ _Підготував: {escape_markdown_v2(quote.get('prepared_by', ''))}_"
        f"{disclaimer_line}"
    )
    send_telegram_message(msg)
    print("✅ Літературне повідомлення надіслано.")

def _format_interval_ua(s_min, e_min, short_same_day=False):
    """Форматує інтервал з чіткими позначками доби для переходів через північ (напр. 'з 20:00 сьогодні до 06:00 завтра (10 год.)')."""
    day_names = {0: "сьогодні", 1: "завтра", 2: "післязавтра"}
    s_day = s_min // 1440
    e_day = (e_min - 1) // 1440
    s_str = format_time_display(s_min)
    e_str = "00:00" if (e_min % 1440 == 0 and e_min > s_min) else format_time_display(e_min)
    dur = calculate_duration_from_min(s_min, e_min)

    if s_day == e_day:
        if s_day == 0:
            base = f"{s_str}–{e_str}" if short_same_day else f"з {s_str} до {e_str}"
        else:
            d_lbl = day_names.get(s_day, "")
            base = f"{d_lbl} {s_str}–{e_str}" if short_same_day else f"{d_lbl} з {s_str} до {e_str}"
    else:
        sd = day_names.get(s_day, "")
        ed = day_names.get(e_day, "")
        base = f"з {s_str} {sd} до {e_str} {ed}".replace("  ", " ")

    return f"{base} ({dur})"

def _wrap_text_lines(draw, text, font, max_w, scale):
    words = text.split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        trial = f"{cur} {w}"
        bb = draw.textbbox((0, 0), trial, font=font)
        if (bb[2] - bb[0]) / scale <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines

def render_event_reminder_card(
    event_type,
    mins,
    event_time_str,
    substation_name,
    queue_name,
    main_label,
    main_interval_text,
    next_label,
    next_interval_text,
    duration_ratio,
    site_display,
    gav_status=None,
) -> bytes:
    """Генерує компактну JPEG-картку нагадування (~20 хв до події) у стилі ранкової картки П3."""
    from PIL import Image, ImageDraw

    W = 920
    PAD_OUTER = 28
    CARD_PAD_X = 42
    CARD_PAD_TOP = 38
    CARD_PAD_BOTTOM = 38
    CONTENT_W = W - 2 * PAD_OUTER - 2 * CARD_PAD_X
    CX0 = PAD_OUTER + CARD_PAD_X
    CX1 = W - PAD_OUTER - CARD_PAD_X

    gav_active = bool(gav_status and gav_status.get("active"))

    BG_OUTER = "#F2F4F7"
    BG_CARD = "#FFFFFF"
    BORDER_CARD = "#E2E5EA"
    BG_SUB = "#F2F4F7"
    TEXT_DARK = "#14171A"
    TEXT_SEC = "#4B5563"
    TEXT_MUTED = "#6B7280"
    GREEN_SOLID = "#169E60"
    GREEN_PILL_BG = "#DCF3E5"
    GREEN_PILL_TEXT = "#117A48"
    RED_SOLID = "#DC4C4C"
    RED_PILL_BG = "#FBE3E3"
    RED_PILL_TEXT = "#B53030"
    AMBER_BG = "#FEF3C7"
    AMBER_BORDER = "#F59E0B"
    AMBER_TEXT = "#92400E"
    BOLT_COLOR = "#E5A11A"

    accent_solid = GREEN_SOLID if event_type == "on" else RED_SOLID
    accent_bg = GREEN_PILL_BG if event_type == "on" else RED_PILL_BG
    accent_fg = GREEN_PILL_TEXT if event_type == "on" else RED_PILL_TEXT
    badge_text = "Увімкнення" if event_type == "on" else "Вимкнення"
    next_color = RED_SOLID if event_type == "on" else GREEN_SOLID

    S = 2
    def sc(v):
        return int(round(v * S))

    fe = _load_card_font(sc(25), bold=True)
    fb = _load_card_font(sc(22), bold=True)
    fd = _load_card_font(sc(48), bold=True)
    fs = _load_card_font(sc(27), bold=True)
    fmain = _load_card_font(sc(30), bold=True)
    fsub = _load_card_font(sc(25), bold=False)
    fwarn_t = _load_card_font(sc(24), bold=True)
    fwarn_b = _load_card_font(sc(21), bold=False)
    fdisc = _load_card_font(sc(21), bold=False)
    flu = _load_card_font(sc(25), bold=False)

    # Попередній розрахунок висоти з урахуванням переносу рядків
    tmp_img = Image.new("RGB", (W * S, 100), BG_OUTER)
    tmp_draw = ImageDraw.Draw(tmp_img)
    disc_lines = _wrap_text_lines(tmp_draw, DISCLAIMER_TEXT, fdisc, CONTENT_W - 44, S)
    disc_h = 28 + len(disc_lines) * 30

    gav_body_text = OBL_GAV_QUEUE_NOTE
    gav_body_lines = _wrap_text_lines(tmp_draw, gav_body_text, fwarn_b, CONTENT_W - 48, S) if gav_active else []
    gav_box_h = (52 + len(gav_body_lines) * 28 + 14) if gav_active else 0
    gav_gap = 20 if gav_active else 0
    has_next = bool(next_interval_text)
    next_h = 62 if has_next else 0
    next_gap = 18 if has_next else 0
    sub_box_h = 166
    link_h = 68

    total_h = (
        PAD_OUTER
        + CARD_PAD_TOP
        + 44   # header
        + 26
        + 60   # big time headline
        + 10
        + 36   # substation + queue line
        + 24
        + gav_box_h + gav_gap
        + sub_box_h
        + 20
        + next_h + next_gap
        + disc_h
        + 24
        + link_h
        + CARD_PAD_BOTTOM
        + PAD_OUTER
    )

    img = Image.new("RGB", (W * S, total_h * S), BG_OUTER)
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [sc(PAD_OUTER), sc(PAD_OUTER), sc(W - PAD_OUTER), sc(total_h - PAD_OUTER)],
        radius=sc(32), fill=BG_CARD, outline=BORDER_CARD, width=sc(2)
    )

    y = PAD_OUTER + CARD_PAD_TOP

    # 1. Блок ГАВ у самому верху (коли діють аварійні відключення)
    if gav_active:
        draw.rounded_rectangle(
            [sc(CX0), sc(y), sc(CX1), sc(y + gav_box_h)],
            radius=sc(18), fill=AMBER_BG, outline=AMBER_BORDER, width=sc(2)
        )
        draw.text((sc(CX0 + 24), sc(y + 28)), "Увага! Діють аварійні відключення (ГАВ)", font=fwarn_t, fill=AMBER_TEXT, anchor="lm")
        gy = y + 58
        for gline in gav_body_lines:
            draw.text((sc(CX0 + 24), sc(gy)), gline, font=fwarn_b, fill=AMBER_TEXT, anchor="lm")
            gy += 28
        y += gav_box_h + gav_gap

    # 2. Шапка
    _draw_bolt_icon(draw, sc(CX0), sc(y + 4), sc(30), BOLT_COLOR)
    draw.text((sc(CX0 + 38), sc(y + 20)), f"ЧЕРЕЗ {mins} ХВ", font=fe, fill="#2A2F36", anchor="lm")

    bb = draw.textbbox((0, 0), badge_text, font=fb)
    bw = (bb[2] - bb[0]) / S + 34
    bh = 40
    draw.rounded_rectangle(
        [sc(CX1 - bw), sc(y + 1), sc(CX1), sc(y + 1 + bh)],
        radius=sc(bh / 2), fill=accent_bg
    )
    draw.text((sc(CX1 - bw / 2), sc(y + 1 + bh / 2)), badge_text, font=fb, fill=accent_fg, anchor="mm")
    y += 44 + 26

    # 3. Великий час події + підстанція/черга
    headline_word = "Увімкнення" if event_type == "on" else "Вимкнення"
    draw.text((sc(CX0), sc(y + 28)), f"{headline_word} · {event_time_str}", font=fd, fill=TEXT_DARK, anchor="lm")
    y += 60 + 10
    draw.text((sc(CX0), sc(y + 16)), f"{substation_name} · {queue_name}", font=fs, fill=TEXT_SEC, anchor="lm")
    y += 36 + 24

    # 4. Головний блок планованого інтервалу + візуальна шкала
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + sub_box_h)],
        radius=sc(22), fill=BG_SUB
    )
    dot_r = 11
    draw.rounded_rectangle(
        [sc(CX0 + 26), sc(y + 26), sc(CX0 + 26 + dot_r * 2), sc(y + 26 + dot_r * 2)],
        radius=sc(7), fill=accent_solid
    )
    draw.text((sc(CX0 + 60), sc(y + 37)), main_label, font=fmain, fill=TEXT_DARK, anchor="lm")
    draw.text((sc(CX0 + 26), sc(y + 82)), main_interval_text, font=fsub, fill=TEXT_SEC, anchor="lm")

    # Компактна двосегментна шкала: найближчий інтервал -> наступний
    bar_x0 = CX0 + 26
    bar_x1 = CX1 - 26
    bar_y = y + 118
    bar_h = 22
    bar_w = bar_x1 - bar_x0
    if has_next:
        gap = 6
        ratio = max(0.2, min(0.8, duration_ratio))
        mid = bar_x0 + ratio * bar_w
        draw.rounded_rectangle([sc(bar_x0), sc(bar_y), sc(mid - gap / 2), sc(bar_y + bar_h)], radius=sc(10), fill=accent_solid)
        draw.rounded_rectangle([sc(mid + gap / 2), sc(bar_y), sc(bar_x1), sc(bar_y + bar_h)], radius=sc(10), fill=next_color)
    else:
        draw.rounded_rectangle([sc(bar_x0), sc(bar_y), sc(bar_x1), sc(bar_y + bar_h)], radius=sc(10), fill=accent_solid)

    y += sub_box_h + 20

    # 5. Наступна подія
    if has_next:
        draw.rounded_rectangle(
            [sc(CX0), sc(y), sc(CX1), sc(y + next_h)],
            radius=sc(18), fill="#FAFAFB", outline=BORDER_CARD, width=sc(2)
        )
        draw.rounded_rectangle(
            [sc(CX0 + 24), sc(y + 21), sc(CX0 + 44), sc(y + 41)],
            radius=sc(6), fill=next_color
        )
        draw.text((sc(CX0 + 58), sc(y + next_h / 2)), f"{next_label}: {next_interval_text}", font=fsub, fill=TEXT_SEC, anchor="lm")
        y += next_h + next_gap

    # 6. Обов'язкове застереження
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + disc_h)],
        radius=sc(16), fill="#F8F9FA", outline=BORDER_CARD, width=sc(1)
    )
    ly = y + 14 + 15
    for line in disc_lines:
        draw.text((sc(CX0 + 22), sc(ly)), line, font=fdisc, fill=TEXT_MUTED, anchor="lm")
        ly += 30
    y += disc_h + 24

    # 7. Футер з адресою сайту
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + link_h)],
        radius=sc(18), fill=BG_SUB
    )
    draw.text((sc((CX0 + CX1) / 2), sc(y + link_h / 2)), site_display, font=flu, fill=TEXT_MUTED, anchor="mm")

    img_final = img.resize((W, total_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img_final.save(buf, format="JPEG", quality=92, optimize=True, progressive=True, subsampling=0)
    return buf.getvalue()

def send_notif(cur_time, day, start, end, diff, type, future_events, cycle_day=None):
    queue_short = CYCLIC_QUEUE if BOT_MODE == "cyclic" else "6.2"
    substation_name = "Ульянівська підстанція" if BOT_MODE == "cyclic" else "Графік погодинних відключень"
    queue_name = f"Черга {queue_short}"
    site_plain_url = "https://mixaua.github.io/Grafik"
    site_display = "mixaua.github.io/Grafik"
    mins = int(diff)
    event_time_str = format_time_display(start)
    gav = get_gav_status()

    next_label = ""
    next_text = ""
    dur_ratio = 0.5

    if type == "on":
        main_label = "Світло буде"
        if end is None:
            main_text = "до кінця доби"
        else:
            main_text = _format_interval_ua(start, end, short_same_day=True)
            if future_events:
                nxt = future_events[0]
                next_label = "Потім вимкнення"
                next_text = _format_interval_ua(nxt['start'], nxt['end'])
                main_dur = max(1, end - start)
                nxt_dur = max(1, nxt['end'] - nxt['start'])
                dur_ratio = main_dur / (main_dur + nxt_dur)
        headline = f"💡 *Через {mins} хв увімкнуть світло · {escape_markdown_v2(queue_short)}*"
        main_prefix = "Світло буде"
    else:
        main_label = "Без світла"
        main_text = _format_interval_ua(start, end, short_same_day=True)
        if future_events:
            nxt_off = future_events[0]
            if nxt_off['start'] > end:
                next_label = "Потім світло"
                next_text = _format_interval_ua(end, nxt_off['start'])
                main_dur = max(1, end - start)
                nxt_dur = max(1, nxt_off['start'] - end)
                dur_ratio = main_dur / (main_dur + nxt_dur)
        headline = f"⚡ *Через {mins} хв вимкнуть світло · {escape_markdown_v2(queue_short)}*"
        main_prefix = "Без світла"

    event_label = "Увімкнення" if type == "on" else "Вимкнення"
    gav_caption = ""
    if gav["active"]:
        gav_caption = f"⚠️ *Увага\\! Діють аварійні відключення \\(ГАВ\\)\\.*\n{escape_markdown_v2(OBL_GAV_QUEUE_NOTE)}\n\n"
    disclaimer_caption = f"\n\nℹ️ _{escape_markdown_v2(DISCLAIMER_TEXT)}_"

    sent_ok = False
    try:
        img_bytes = render_event_reminder_card(
            event_type=type,
            mins=mins,
            event_time_str=event_time_str,
            substation_name=substation_name,
            queue_name=queue_name,
            main_label=main_label,
            main_interval_text=main_text,
            next_label=next_label,
            next_interval_text=next_text,
            duration_ratio=dur_ratio,
            site_display=site_display,
            gav_status=gav,
        )
        caption = f"{gav_caption}{headline}{disclaimer_caption}"
        sent_ok = send_telegram_photo(
            img_bytes,
            caption=caption,
            button_text="Повний графік ↗",
            button_url=site_plain_url,
        )
    except Exception as e:
        print(f"⚠️ Не вдалося згенерувати/надіслати картку-нагадування: {e}")

    # Текстовий фолбек, якщо Pillow недоступний або sendPhoto не пройшов
    if not sent_ok:
        next_line = f"\n{next_label}: {escape_markdown_v2(next_text)}" if next_text else ""
        msg = (
            f"{gav_caption}{headline}\n"
            f"{main_prefix}: {escape_markdown_v2(main_text)}"
            f"{next_line}"
            f"{disclaimer_caption}"
        )
        send_telegram_message(
            msg,
            button_text="Повний графік ↗",
            button_url=site_plain_url,
        )
    print(f"✅ Повідомлення-нагадування ({event_label}) надіслано.")

def _load_card_font(size: int, bold: bool = False):
    from PIL import ImageFont
    candidates = (
        [
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()

def format_duration_words_ua(start_m, end_m):
    total = end_m - start_m
    h, m = divmod(total, 60)
    if m == 0:
        if 11 <= (h % 100) <= 14:
            return f"{h} годин"
        last = h % 10
        if last == 1:
            return f"{h} година"
        if 2 <= last <= 4:
            return f"{h} години"
        return f"{h} годин"
    if h == 0:
        return f"{m} хв"
    return f"{h} год {m} хв"

def format_date_card_ua(dt):
    months = {
        1: "січня", 2: "лютого", 3: "березня", 4: "квітня",
        5: "травня", 6: "червня", 7: "липня", 8: "серпня",
        9: "вересня", 10: "жовтня", 11: "листопада", 12: "грудня",
    }
    days = {
        0: "понеділок", 1: "вівторок", 2: "середа", 3: "четвер",
        4: "п'ятниця", 5: "субота", 6: "неділя",
    }
    return f"{dt.day} {months[dt.month]}, {days[dt.weekday()]}"

def _draw_bolt_icon(draw, x, y, s, color):
    # s = icon height
    pts = [
        (x + 0.54 * s, y + 0.04 * s),
        (x + 0.16 * s, y + 0.54 * s),
        (x + 0.45 * s, y + 0.54 * s),
        (x + 0.34 * s, y + 0.96 * s),
        (x + 0.78 * s, y + 0.42 * s),
        (x + 0.49 * s, y + 0.42 * s),
    ]
    draw.polygon(pts, fill=color)

def _draw_plug_icon(draw, x, y, s, color):
    w = max(2, int(round(s * 0.11)))
    # prongs
    draw.line([(x + 0.34 * s, y + 0.08 * s), (x + 0.34 * s, y + 0.30 * s)], fill=color, width=w)
    draw.line([(x + 0.66 * s, y + 0.08 * s), (x + 0.66 * s, y + 0.30 * s)], fill=color, width=w)
    # plug body
    draw.rounded_rectangle(
        [x + 0.20 * s, y + 0.28 * s, x + 0.80 * s, y + 0.60 * s],
        radius=int(s * 0.10), fill=color
    )
    # tapered bottom
    draw.pieslice([x + 0.24 * s, y + 0.34 * s, x + 0.76 * s, y + 0.76 * s], start=0, end=180, fill=color)
    # cord
    draw.line([(x + 0.50 * s, y + 0.72 * s), (x + 0.50 * s, y + 0.95 * s)], fill=color, width=w)

def _draw_warning_triangle_icon(draw, x, y, s, color):
    """Малює червоний трикутник попередження з білим знаком оклику."""
    pts = [
        (x + 0.50 * s, y + 0.08 * s),
        (x + 0.94 * s, y + 0.88 * s),
        (x + 0.06 * s, y + 0.88 * s),
    ]
    draw.polygon(pts, fill=color)
    draw.line(pts + [pts[0]], fill=color, width=max(2, int(round(s * 0.08))), joint="curve")
    bar_w = max(2, int(round(s * 0.11)))
    draw.line([(x + 0.50 * s, y + 0.34 * s), (x + 0.50 * s, y + 0.62 * s)], fill="#FFFFFF", width=bar_w)
    r = max(2, int(round(s * 0.065)))
    cx, cy = x + 0.50 * s, y + 0.75 * s
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill="#FFFFFF")

def _draw_battery_widget(draw, x, y, w, h, level, border_w=4, big_zero_font=None):
    """Малює 4-сегментну горизонтальну батарейку (стани 0 / 33 / 66 / 100%)."""
    lvl = _normalize_grid_level(level)
    meta = GRID_LEVELS[lvl]
    segments = meta["segments"]

    nub_w = max(6, int(round(w * 0.065)))
    nub_h = int(round(h * 0.42))
    body_w = w - nub_w
    outer_color = "#DC4C4C" if lvl == 0 else "#6B7280"
    outer_r = int(round(h * 0.22))
    body_bg = "#FDF2F2" if lvl == 0 else "#FFFFFF"

    # Основний корпус
    draw.rounded_rectangle(
        [x, y, x + body_w, y + h],
        radius=outer_r, fill=body_bg, outline=outer_color, width=border_w
    )
    # Правий контакт (плюс)
    nub_y0 = y + (h - nub_h) / 2
    draw.rounded_rectangle(
        [x + body_w - border_w, nub_y0, x + w, nub_y0 + nub_h],
        radius=max(3, int(round(nub_w * 0.45))), fill=outer_color
    )

    # 4 внутрішні сегменти
    pad = max(6, int(round(h * 0.16)))
    gap = max(5, int(round(body_w * 0.025)))
    inner_w = body_w - 2 * pad - 3 * gap
    seg_w = inner_w / 4.0
    seg_h = h - 2 * pad
    seg_r = max(4, int(round(seg_h * 0.18)))

    for idx in range(4):
        sx0 = x + pad + idx * (seg_w + gap)
        sy0 = y + pad
        sx1 = sx0 + seg_w
        sy1 = sy0 + seg_h
        if lvl == 0:
            if idx == 0:
                s_fill = "#FBE8E8"
                s_outline = "#DC4C4C"
                s_bw = max(2, int(round(border_w * 0.45)))
            else:
                s_fill = "#FFFFFF"
                s_outline = "#F2CACA"
                s_bw = max(2, int(round(border_w * 0.40)))
            draw.rounded_rectangle(
                [sx0, sy0, sx1, sy1],
                radius=seg_r, fill=s_fill, outline=s_outline, width=s_bw
            )
            if idx == 0 and big_zero_font is not None:
                draw.text(((sx0 + sx1) / 2, (sy0 + sy1) / 2), "0%", font=big_zero_font, fill="#B53030", anchor="mm")
        else:
            s_fill = meta["accent"] if idx < segments else "#E2E5EA"
            draw.rounded_rectangle([sx0, sy0, sx1, sy1], radius=seg_r, fill=s_fill)

def _fmt_bar_dur(start_m, end_m):
    total = end_m - start_m
    h, m = divmod(total, 60)
    if m == 0:
        return f"{h} год"
    if h == 0:
        return f"{m} хв"
    if m == 30:
        return f"{h},5 год"
    return f"{h}г {m}хв"

def render_grid_emergency_card(
    now: datetime,
    substation_name: str,
    queue_name: str,
    site_display: str,
    grid_level: int = 0,
    source_note: str = "",
    grid_source: str = "",
    timeline=None,
    ghost_ack_count: int = 0,
) -> bytes:
    """Генерує картку аварійного стану (0%): батарейка на своєму місці в шапці, живе повідомлення підписникам і легенда міні-батарейками."""
    from PIL import Image, ImageDraw

    lvl = _normalize_grid_level(grid_level)
    meta = GRID_LEVELS[lvl]

    W = 920
    PAD_OUTER = 28
    CARD_PAD_X = 42
    CARD_PAD_TOP = 38
    CARD_PAD_BOTTOM = 38
    CONTENT_W = W - 2 * PAD_OUTER - 2 * CARD_PAD_X
    CX0 = PAD_OUTER + CARD_PAD_X
    CX1 = W - PAD_OUTER - CARD_PAD_X

    BG_OUTER = "#F2F4F7"
    BG_CARD = "#FFFFFF"
    BORDER_CARD = "#E2E5EA"
    BG_SUB = "#F2F4F7"
    TEXT_DARK = "#14171A"
    TEXT_SEC = "#4B5563"
    TEXT_MUTED = "#6B7280"
    PANEL_BG = "#FDF2F2" if lvl == 0 else "#F8FAFC"
    PANEL_BORDER = "#F5C2C2" if lvl == 0 else "#E2E5EA"

    S = 2
    def sc(v):
        return int(round(v * S))

    fe = _load_card_font(sc(25), bold=True)
    fb = _load_card_font(sc(22), bold=True)
    fd = _load_card_font(sc(44), bold=True)
    fs = _load_card_font(sc(28), bold=True)
    fq = _load_card_font(sc(38), bold=True)
    f_bpct = _load_card_font(sc(28), bold=True)
    f_bsub = _load_card_font(sc(18), bold=False)
    fmsg_title = _load_card_font(sc(36), bold=True)
    fmsg_body = _load_card_font(sc(26), bold=False)
    fmsg_hint = _load_card_font(sc(23), bold=False)
    fleg_t = _load_card_font(sc(27), bold=True)
    fleg_b = _load_card_font(sc(23), bold=True)
    fleg = _load_card_font(sc(22), bold=False)
    fsrc = _load_card_font(sc(21), bold=False)
    flu = _load_card_font(sc(25), bold=False)
    fnote = _load_card_font(sc(21), bold=True)

    tmp_img = Image.new("RGB", (W * S, 100), BG_OUTER)
    tmp_draw = ImageDraw.Draw(tmp_img)

    if lvl == 0:
        if ghost_ack_count and ghost_ack_count > 0:
            msg_title = "Аварія триває"
            msg_body = (
                f"Дякую за ваші «привиди» ({int(ghost_ack_count)})! Бачу, що світла досі немає — "
                "оновив картку й знову чекаю на вашу активність. "
                "Щойно години знову збігатимуться з реальністю, запускайте графік «блискавками» (10+) "
                "— або чекаємо на команду адміністратора."
            )
        else:
            msg_title = "Графік тимчасово на паузі"
            msg_body = (
                "Друзі! Я ваш невтомний помічник — сам не бачу, коли повертається світло, "
                "тому покладаюся на вас або на команду адміністратора. "
                "Зараз аварія: «привиди» (10+) підтверджують, що нічого не змінилося, "
                "а «блискавки» (10+) перезапускають графік, коли години знову збігаються з реальністю."
            )
        msg_hint = ""
        footer_note_text = GRID_MODE_NOTES[0]
    else:
        msg_title = meta["title"]
        msg_body = f"Поточний орієнтовний режим: {meta['title']} ({meta['legend_desc']})."
        msg_hint = ""
        footer_note_text = "Як тільки світло повернеться відповідно до графіку,\nя поверну базовий цикл."

    body_lines = _wrap_text_lines(tmp_draw, msg_body, fmsg_body, CONTENT_W - 88, S)
    hint_lines = _wrap_text_lines(tmp_draw, msg_hint, fmsg_hint, CONTENT_W - 88, S) if msg_hint else []
    footer_note_lines = []
    for raw_part in footer_note_text.split("\n"):
        footer_note_lines.extend(_wrap_text_lines(tmp_draw, raw_part, fnote, CONTENT_W - 40, S))

    legend_levels = GRID_ACTIVE_LEGEND_LEVELS if lvl in GRID_ACTIVE_LEGEND_LEVELS else (0, 33, 66, 100)

    src_meta = GRID_SOURCE_META.get((grid_source or "").strip().lower())
    fsrc_b = _load_card_font(sc(20), bold=True)
    fsrc_n = _load_card_font(sc(19), bold=False)
    src_note_clean = source_note.strip().rstrip(".") if (src_meta and source_note) else ""
    src_note_lines = _wrap_text_lines(tmp_draw, src_note_clean, fsrc_n, CONTENT_W - 44, S) if src_note_clean else []
    src_box_h = (16 + 26 + (len(src_note_lines) * 24 + 4 if src_note_lines else 0) + 14) if src_meta else 0
    src_box_gap = 20 if src_meta else 0

    sub_h = 128
    msg_panel_h = (
        34
        + 46
        + 20
        + len(body_lines) * 36
        + ((22 + 2 + 20 + len(hint_lines) * 32) if hint_lines else 0)
        + 34
    )
    ref_timeline = list(timeline) if (lvl == 0 and timeline) else []
    ref_row_h = 44
    ref_box_h = (22 + 30 + 16 + 36 + 18 + len(ref_timeline) * ref_row_h + 20) if ref_timeline else 0
    ref_box_gap = 26 if ref_timeline else 0

    leg_row_h = 74
    leg_row_gap = 14
    leg_block_h = 44 + len(legend_levels) * leg_row_h + (len(legend_levels) - 1) * leg_row_gap
    show_bottom_source = bool(source_note and lvl != 0)
    src_block_h = (28 + 18) if show_bottom_source else 0
    link_h = 68
    footer_note_h = len(footer_note_lines) * 28

    total_h = (
        PAD_OUTER
        + CARD_PAD_TOP
        + 44          # header
        + 26
        + 56          # date
        + 28
        + sub_h       # substation box (same anchor battery)
        + src_box_gap
        + src_box_h   # separate source block (admin / subscribers)
        + 24
        + msg_panel_h # human-friendly notice panel
        + ref_box_gap
        + ref_box_h   # dimmed reference schedule for comparison
        + 30
        + leg_block_h # active states with mini batteries
        + 24
        + src_block_h
        + link_h
        + 18
        + footer_note_h
        + CARD_PAD_BOTTOM
        + PAD_OUTER
    )

    img = Image.new("RGB", (W * S, total_h * S), BG_OUTER)
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [sc(PAD_OUTER), sc(PAD_OUTER), sc(W - PAD_OUTER), sc(total_h - PAD_OUTER)],
        radius=sc(32), fill=BG_CARD, outline=BORDER_CARD, width=sc(2)
    )

    y = PAD_OUTER + CARD_PAD_TOP

    # 1. Шапка
    if lvl == 0:
        _draw_warning_triangle_icon(draw, sc(CX0), sc(y + 4), sc(34), meta["accent"])
    else:
        _draw_bolt_icon(draw, sc(CX0), sc(y + 4), sc(30), "#E5A11A")
    draw.text((sc(CX0 + 44), sc(y + 21)), meta["header"], font=fe, fill="#2A2F36", anchor="lm")

    bb = draw.textbbox((0, 0), meta["badge"], font=fb)
    bw = (bb[2] - bb[0]) / S + 40
    bh = 40
    draw.rounded_rectangle(
        [sc(CX1 - bw), sc(y + 1), sc(CX1), sc(y + 1 + bh)],
        radius=sc(bh / 2), fill=meta["pill_bg"]
    )
    draw.text((sc(CX1 - bw / 2), sc(y + 1 + bh / 2)), meta["badge"], font=fb, fill=meta["pill_fg"], anchor="mm")
    y += 44 + 26

    # 2. Дата
    draw.text((sc(CX0), sc(y + 28)), format_date_card_ua(now), font=fd, fill=TEXT_DARK, anchor="lm")
    y += 56 + 28

    # 3. Блок підстанції + батарейка НА ТОМУ Ж МІСЦІ, що й на головній картці
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + sub_h)],
        radius=sc(22), fill=BG_SUB
    )
    _draw_plug_icon(draw, sc(CX0 + 26), sc(y + 24), sc(30), "#374151")
    draw.text((sc(CX0 + 68), sc(y + 40)), substation_name, font=fs, fill=TEXT_DARK, anchor="lm")
    draw.text((sc(CX0 + 28), sc(y + 90)), queue_name, font=fq, fill=TEXT_DARK, anchor="lm")

    mb_w, mb_h = 200, 44
    mb_x1 = CX1 - 28
    mb_x0 = mb_x1 - mb_w
    mb_cx = (mb_x0 + mb_x1) / 2
    draw.text((sc(mb_cx), sc(y + 25)), f"{lvl}%", font=f_bpct, fill=meta["accent"] if lvl == 0 else TEXT_DARK, anchor="mm")
    _draw_battery_widget(draw, sc(mb_x0), sc(y + 42), sc(mb_w), sc(mb_h), level=lvl, border_w=sc(3))
    draw.text((sc(mb_cx), sc(y + 104)), meta["short_sub"], font=f_bsub, fill=TEXT_SEC, anchor="mm")
    y += sub_h

    # 3.5. Окремий блок джерела формування картки (адміністратор / підписники)
    if src_meta:
        y += src_box_gap
        draw.rounded_rectangle(
            [sc(CX0), sc(y), sc(CX1), sc(y + src_box_h)],
            radius=sc(16), fill=src_meta["bg"], outline=src_meta["border"], width=sc(2)
        )
        sy = y + 16 + 13
        draw.text((sc(CX0 + 22), sc(sy)), src_meta["badge"], font=fsrc_b, fill=src_meta["fg"], anchor="lm")
        sy += 26
        if src_note_lines:
            sy += 4
            for sline in src_note_lines:
                draw.text((sc(CX0 + 22), sc(sy)), sline, font=fsrc_n, fill=src_meta["fg"], anchor="lm")
                sy += 24
        y += src_box_h

    y += 24

    # 4. Блок живого звернення до підписників (без технічних міток)
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + msg_panel_h)],
        radius=sc(24), fill=PANEL_BG, outline=PANEL_BORDER, width=sc(2)
    )
    my = y + 34
    draw.text((sc(W / 2), sc(my + 22)), msg_title, font=fmsg_title, fill=TEXT_DARK, anchor="mm")
    my += 46 + 20
    for bline in body_lines:
        draw.text((sc(W / 2), sc(my + 16)), bline, font=fmsg_body, fill=TEXT_DARK, anchor="mm")
        my += 36
    if hint_lines:
        my += 22
        draw.line([(sc(CX0 + 44), sc(my)), (sc(CX1 - 44), sc(my))], fill=PANEL_BORDER, width=sc(2))
        my += 2 + 20
        for hline in hint_lines:
            draw.text((sc(W / 2), sc(my + 14)), hline, font=fmsg_hint, fill=TEXT_SEC, anchor="mm")
            my += 32
    y += msg_panel_h

    # 4.5. Приглушений (затемнений) довідковий графік на сьогодні для порівняння
    if ref_timeline:
        y += ref_box_gap
        fref_t = _load_card_font(sc(22), bold=True)
        fref_tag = _load_card_font(sc(17), bold=True)
        fref_bar = _load_card_font(sc(18), bold=True)
        fref_pill = _load_card_font(sc(20), bold=True)
        fref_row = _load_card_font(sc(21), bold=False)

        draw.rounded_rectangle(
            [sc(CX0), sc(y), sc(CX1), sc(y + ref_box_h)],
            radius=sc(22), fill="#F4F5F7", outline="#E2E5EA", width=sc(2)
        )
        ry = y + 22
        rx0 = CX0 + 24
        rx1 = CX1 - 24
        draw.text((sc(rx0), sc(ry + 15)), "Поточний графік", font=fref_t, fill="#6B7280", anchor="lm")
        rtag = "Аварія!"
        rtb = draw.textbbox((0, 0), rtag, font=fref_tag)
        rtw = (rtb[2] - rtb[0]) / S + 32
        rth = 28
        draw.rounded_rectangle(
            [sc(rx1 - rtw), sc(ry + 1), sc(rx1), sc(ry + 1 + rth)],
            radius=sc(rth / 2), fill="#FBE3E3"
        )
        draw.text((sc(rx1 - rtw / 2), sc(ry + 1 + rth / 2)), rtag, font=fref_tag, fill="#B53030", anchor="mm")
        ry += 30 + 16

        # Приглушена 24-годинна шкала
        rbar_w = rx1 - rx0
        rbar_h = 36
        rgap = 5
        for idx, slot in enumerate(ref_timeline):
            sx0 = rx0 + (slot['start'] / 1440.0) * rbar_w
            sx1 = rx0 + (slot['end'] / 1440.0) * rbar_w
            if idx > 0:
                sx0 += rgap / 2
            if idx < len(ref_timeline) - 1:
                sx1 -= rgap / 2
            seg_fill = "#B5CFC3" if slot['type'] == 'on' else "#DEC1C1"
            rr = min(10, max(2, (sx1 - sx0) / 2))
            draw.rounded_rectangle([sc(sx0), sc(ry), sc(sx1), sc(ry + rbar_h)], radius=sc(rr), fill=seg_fill)
            lbl = _fmt_bar_dur(slot['start'], slot['end'])
            ltb = draw.textbbox((0, 0), lbl, font=fref_bar)
            ltw = (ltb[2] - ltb[0]) / S
            if ltw <= (sx1 - sx0) - 12:
                draw.text((sc((sx0 + sx1) / 2), sc(ry + rbar_h / 2)), lbl, font=fref_bar, fill="#4B5563", anchor="mm")
        ry += rbar_h + 18

        # Компактні приглушені інтервали
        for slot in ref_timeline:
            is_on = (slot['type'] == 'on')
            s_lbl = format_time_display(slot['start'])
            e_lbl = "00:00" if slot['end'] == 1440 else format_time_display(slot['end'])
            t_range = f"{s_lbl} – {e_lbl}"
            dur_w = calculate_duration_from_min(slot['start'], slot['end']).rstrip(".")
            st_w = "зі світлом" if is_on else "без світла"
            p_bg = "#E6EEEA" if is_on else "#EFE4E4"
            p_fg = "#4B6B5C" if is_on else "#7A5252"
            pw, ph = 176, 32
            py = ry + (ref_row_h - ph) / 2
            draw.rounded_rectangle([sc(rx0), sc(py), sc(rx0 + pw), sc(py + ph)], radius=sc(ph / 2), fill=p_bg)
            draw.text((sc(rx0 + pw / 2), sc(py + ph / 2)), t_range, font=fref_pill, fill=p_fg, anchor="mm")
            draw.text((sc(rx0 + pw + 20), sc(ry + ref_row_h / 2)), f"{dur_w} · {st_w}", font=fref_row, fill="#6B7280", anchor="lm")
            ry += ref_row_h
        y += ref_box_h

    y += 30

    # 5. Шкала доступності мережі (активні стани — міні-батарейками зліва)
    draw.text((sc(CX0 + 6), sc(y + 16)), "Як читати індикатор стану", font=fleg_t, fill=TEXT_DARK, anchor="lm")
    y += 44
    for row_lvl in legend_levels:
        rm = GRID_LEVELS[row_lvl]
        is_active = (row_lvl == lvl)
        draw.rounded_rectangle(
            [sc(CX0), sc(y), sc(CX1), sc(y + leg_row_h)],
            radius=sc(20),
            fill=rm["row_bg"] if is_active else "#F4F6F8",
            outline=rm["row_border"] if is_active else "#E2E5EA",
            width=sc(3) if is_active else sc(1),
        )
        # Міні-батарейка зліва
        mini_w, mini_h = 118, 34
        mini_x = CX0 + 22
        mini_y = y + (leg_row_h - mini_h) / 2
        _draw_battery_widget(draw, sc(mini_x), sc(mini_y), sc(mini_w), sc(mini_h), level=row_lvl, border_w=sc(2))

        # Текст праворуч від міні-батарейки (у 2 акуратні рядки)
        tx = mini_x + mini_w + 22
        draw.text((sc(tx), sc(y + 24)), f"{row_lvl}% · {rm['title']}", font=fleg_b, fill=TEXT_DARK, anchor="lm")
        draw.text((sc(tx), sc(y + 52)), rm["legend_desc"], font=fleg, fill=TEXT_SEC, anchor="lm")

        if is_active:
            tag = "Зараз"
            tb = draw.textbbox((0, 0), tag, font=f_bsub)
            tw = (tb[2] - tb[0]) / S + 28
            th = 32
            tx1 = CX1 - 20
            ty0 = y + (leg_row_h - th) / 2
            draw.rounded_rectangle([sc(tx1 - tw), sc(ty0), sc(tx1), sc(ty0 + th)], radius=sc(th / 2), fill=rm["accent"])
            draw.text((sc(tx1 - tw / 2), sc(ty0 + th / 2)), tag, font=f_bsub, fill="#FFFFFF", anchor="mm")
        y += leg_row_h + leg_row_gap
    y = y - leg_row_gap + 24

    # 6. Джерело оновлення (для lvl == 0 воно вже всередині звернення — не дублюємо)
    if show_bottom_source:
        draw.text((sc(W / 2), sc(y + 12)), source_note, font=fsrc, fill=TEXT_SEC, anchor="mm")
        y += src_block_h

    # 7. Нижня плашка сайту
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + link_h)],
        radius=sc(18), fill=BG_SUB
    )
    draw.text((sc(W / 2), sc(y + link_h / 2)), site_display, font=flu, fill=TEXT_MUTED, anchor="mm")
    y += link_h + 18

    # 8. Коротке пояснення відновлення
    for fline in footer_note_lines:
        draw.text((sc(W / 2), sc(y + 13)), fline, font=fnote, fill=TEXT_DARK, anchor="mm")
        y += 28

    img_final = img.resize((W, total_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img_final.save(buf, format="JPEG", quality=92, optimize=True, progressive=True, subsampling=0)
    return buf.getvalue()

def render_daily_schedule_card(
    now: datetime,
    timeline,
    substation_name: str,
    queue_name: str,
    site_display: str,
    preview_days=None,
    header_title: str = "ГРАФІК ВІДКЛЮЧЕНЬ",
    badge_text: str = "Сьогодні",
    badge_bg: str = None,
    badge_fg: str = None,
    extra_note: str = "",
    grid_level: int = 66,
    grid_source: str = "",
    grid_source_note: str = "",
) -> bytes:
    """Генерує легку JPEG-картку графіка в пам'яті (BytesIO), не зберігаючи файли на диск."""
    from PIL import Image, ImageDraw

    W = 920
    PAD_OUTER = 28
    CARD_PAD_X = 42
    CARD_PAD_TOP = 38
    CARD_PAD_BOTTOM = 38
    CONTENT_W = W - 2 * PAD_OUTER - 2 * CARD_PAD_X
    CX0 = PAD_OUTER + CARD_PAD_X
    CX1 = W - PAD_OUTER - CARD_PAD_X

    preview_days = preview_days or []
    has_preview = len(preview_days) > 0

    # Кольори
    BG_OUTER = "#F2F4F7"
    BG_CARD = "#FFFFFF"
    BORDER_CARD = "#E2E5EA"
    BG_SUB = "#F2F4F7"
    TEXT_DARK = "#14171A"
    TEXT_SEC = "#4B5563"
    TEXT_MUTED = "#6B7280"
    DIVIDER = "#E5E7EB"
    GREEN_SOLID = "#169E60"
    GREEN_PILL_BG = "#DCF3E5"
    GREEN_PILL_TEXT = "#117A48"
    RED_SOLID = "#DC4C4C"
    RED_PILL_BG = "#FBE3E3"
    RED_PILL_TEXT = "#B53030"
    AMBER_BG = "#FEF3C7"
    AMBER_BORDER = "#F59E0B"
    AMBER_TEXT = "#92400E"
    BOLT_COLOR = "#E5A11A"

    # Розрахунок висоти картки
    row_h = 62
    link_h = 68
    preview_item_h = 34 + 12 + 44  # date line + gap + bar
    preview_gap_h = 24
    preview_block_h = (
        24 + 2 + 24
        + len(preview_days) * preview_item_h
        + (len(preview_days) - 1) * preview_gap_h
        + 6
        if has_preview
        else 10
    )
    # Малюємо у 2x масштабі для бездоганного згладжування ікон та кутів
    S = 2
    def sc(v):
        return int(round(v * S))

    fe = _load_card_font(sc(25), bold=True)
    fb = _load_card_font(sc(22), bold=True)
    fd = _load_card_font(sc(44), bold=True)
    fs = _load_card_font(sc(28), bold=True)
    fq = _load_card_font(sc(38), bold=True)
    ftl = _load_card_font(sc(29), bold=True)
    ftv = _load_card_font(sc(34), bold=True)
    fp = _load_card_font(sc(24), bold=True)
    fr = _load_card_font(sc(28), bold=False)
    fpd = _load_card_font(sc(26), bold=True)
    fbar = _load_card_font(sc(21), bold=True)
    flu = _load_card_font(sc(25), bold=False)
    fdisc_b = _load_card_font(sc(21), bold=True)
    fdisc = _load_card_font(sc(20), bold=False)

    tmp_img = Image.new("RGB", (W * S, 100), BG_OUTER)
    tmp_draw = ImageDraw.Draw(tmp_img)
    disc_lines = _wrap_text_lines(tmp_draw, OBL_GAV_TIME_NOTE, fdisc, CONTENT_W - 24, S)
    disc_gap = 16
    disc_title_h = 28
    disc_line_h = 26
    disc_h = disc_title_h + 4 + len(disc_lines) * disc_line_h

    src_meta = GRID_SOURCE_META.get((grid_source or "").strip().lower())
    clean_src_note = (grid_source_note or "").strip().rstrip(".")
    src_note_lines = (
        _wrap_text_lines(tmp_draw, clean_src_note, fdisc, CONTENT_W - 44, S)
        if (src_meta and clean_src_note)
        else []
    )
    src_box_h = (22 + 26 + (len(src_note_lines) * 24 + 4 if src_note_lines else 0)) if src_meta else 0
    src_box_gap = 18 if src_meta else 0

    note_lines = _wrap_text_lines(tmp_draw, extra_note, fdisc_b, CONTENT_W - 44, S) if extra_note else []
    note_h = (26 + len(note_lines) * 28) if note_lines else 0
    note_gap = 20 if note_lines else 0

    total_h = (
        PAD_OUTER
        + CARD_PAD_TOP
        + 44   # header row
        + 26
        + 56   # date
        + 28
        + 128  # substation box
        + src_box_gap
        + src_box_h
        + note_gap
        + note_h
        + 30
        + 46   # total ON summary
        + 10
        + 46   # total OFF summary
        + 22
        + 24   # proportional timeline bar
        + 28
        + len(timeline) * row_h
        + preview_block_h
        + 24
        + link_h  # simple footer with site URL only
        + disc_gap
        + disc_h
        + CARD_PAD_BOTTOM
        + PAD_OUTER
    )

    img = Image.new("RGB", (W * S, total_h * S), BG_OUTER)
    draw = ImageDraw.Draw(img)

    # Головна біла картка
    draw.rounded_rectangle(
        [sc(PAD_OUTER), sc(PAD_OUTER), sc(W - PAD_OUTER), sc(total_h - PAD_OUTER)],
        radius=sc(32), fill=BG_CARD, outline=BORDER_CARD, width=sc(2)
    )

    y = PAD_OUTER + CARD_PAD_TOP

    # 1. Верхній рядок: блискавка + заголовок + бейдж
    _draw_bolt_icon(draw, sc(CX0), sc(y + 4), sc(30), BOLT_COLOR)
    draw.text((sc(CX0 + 38), sc(y + 20)), header_title, font=fe, fill="#2A2F36", anchor="lm")

    bb = draw.textbbox((0, 0), badge_text, font=fb)
    bw = (bb[2] - bb[0]) / S + 34
    bh = 40
    draw.rounded_rectangle(
        [sc(CX1 - bw), sc(y + 1), sc(CX1), sc(y + 1 + bh)],
        radius=sc(bh / 2), fill=(badge_bg or GREEN_PILL_BG)
    )
    draw.text((sc(CX1 - bw / 2), sc(y + 1 + bh / 2)), badge_text, font=fb, fill=(badge_fg or GREEN_PILL_TEXT), anchor="mm")
    y += 44 + 26

    # 2. Дата
    draw.text((sc(CX0), sc(y + 28)), format_date_card_ua(now), font=fd, fill=TEXT_DARK, anchor="lm")
    y += 56 + 28

    # 3. Блок підстанції та черги + компактна 4-сегментна батарейка справа
    sub_h = 128
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + sub_h)],
        radius=sc(22), fill=BG_SUB
    )
    _draw_plug_icon(draw, sc(CX0 + 26), sc(y + 24), sc(30), "#374151")
    draw.text((sc(CX0 + 68), sc(y + 40)), substation_name, font=fs, fill=TEXT_DARK, anchor="lm")
    draw.text((sc(CX0 + 28), sc(y + 90)), queue_name, font=fq, fill=TEXT_DARK, anchor="lm")

    lvl = _normalize_grid_level(grid_level)
    lmeta = GRID_LEVELS[lvl]
    f_bpct = _load_card_font(sc(28), bold=True)
    f_bsub = _load_card_font(sc(18), bold=False)
    mb_w, mb_h = 200, 44
    mb_x1 = CX1 - 28
    mb_x0 = mb_x1 - mb_w
    mb_cx = (mb_x0 + mb_x1) / 2
    draw.text((sc(mb_cx), sc(y + 25)), f"{lvl}%", font=f_bpct, fill=TEXT_DARK, anchor="mm")
    _draw_battery_widget(draw, sc(mb_x0), sc(y + 42), sc(mb_w), sc(mb_h), level=lvl, border_w=sc(3))
    draw.text((sc(mb_cx), sc(y + 104)), lmeta["short_sub"], font=f_bsub, fill=TEXT_SEC, anchor="mm")
    y += sub_h

    if src_meta:
        y += src_box_gap
        draw.rounded_rectangle(
            [sc(CX0), sc(y), sc(CX1), sc(y + src_box_h)],
            radius=sc(16), fill=src_meta["bg"], outline=src_meta["border"], width=sc(2)
        )
        sy = y + 11 + 13
        draw.text((sc(CX0 + 22), sc(sy)), src_meta["badge"], font=fdisc_b, fill=src_meta["fg"], anchor="lm")
        sy += 24
        for sline in src_note_lines:
            draw.text((sc(CX0 + 22), sc(sy)), sline, font=fdisc, fill=src_meta["fg"], anchor="lm")
            sy += 24
        y += src_box_h

    if note_lines:
        y += note_gap
        draw.rounded_rectangle(
            [sc(CX0), sc(y), sc(CX1), sc(y + note_h)],
            radius=sc(16), fill=AMBER_BG, outline=AMBER_BORDER, width=sc(2)
        )
        ny = y + 13 + 14
        for nline in note_lines:
            draw.text((sc(CX0 + 22), sc(ny)), nline, font=fdisc_b, fill=AMBER_TEXT, anchor="lm")
            ny += 28
        y += note_h
    y += 30

    # 4. Підсумок годин зі світлом та без світла
    on_minutes = sum((s['end'] - s['start']) for s in timeline if s['type'] == 'on')
    off_minutes = 1440 - on_minutes

    def _fmt_total(total_m):
        hh, mm = divmod(total_m, 60)
        if mm == 0:
            return f"{hh} год"
        if hh == 0:
            return f"{mm} хв"
        return f"{hh} год {mm} хв"

    dot_r = 11
    # Рядок: Є світло
    draw.rounded_rectangle(
        [sc(CX0), sc(y + 12), sc(CX0 + dot_r * 2), sc(y + 12 + dot_r * 2)],
        radius=sc(7), fill=GREEN_SOLID
    )
    draw.text((sc(CX0 + 34), sc(y + 23)), "Є світло", font=ftl, fill=TEXT_DARK, anchor="lm")
    draw.text((sc(CX1), sc(y + 23)), _fmt_total(on_minutes), font=ftv, fill=GREEN_SOLID, anchor="rm")
    y += 46 + 10

    # Рядок: Немає світла
    draw.rounded_rectangle(
        [sc(CX0), sc(y + 12), sc(CX0 + dot_r * 2), sc(y + 12 + dot_r * 2)],
        radius=sc(7), fill=RED_SOLID
    )
    draw.text((sc(CX0 + 34), sc(y + 23)), "Немає світла", font=ftl, fill=TEXT_DARK, anchor="lm")
    draw.text((sc(CX1), sc(y + 23)), _fmt_total(off_minutes), font=ftv, fill=RED_SOLID, anchor="rm")
    y += 46 + 22

    # 5. Пропорційна 24-годинна шкала
    bar_h = 24
    gap = 6
    total_bar_w = CONTENT_W
    for idx, slot in enumerate(timeline):
        x0 = CX0 + (slot['start'] / 1440.0) * total_bar_w
        x1 = CX0 + (slot['end'] / 1440.0) * total_bar_w
        if idx > 0:
            x0 += gap / 2
        if idx < len(timeline) - 1:
            x1 -= gap / 2
        seg_color = GREEN_SOLID if slot['type'] == 'on' else RED_SOLID
        r = min(10, (x1 - x0) / 2)
        draw.rounded_rectangle([sc(x0), sc(y), sc(x1), sc(y + bar_h)], radius=sc(r), fill=seg_color)
    y += bar_h + 28

    # 6. Рядки розкладу з пілюлями часу
    pill_w = 204
    pill_h = 44
    for slot in timeline:
        s_str = format_time_display(slot['start'])
        e_str = "00:00" if slot['end'] == 1440 else format_time_display(slot['end'])
        time_range = f"{s_str}–{e_str}"
        dur_words = format_duration_words_ua(slot['start'], slot['end'])
        status_word = "Увімкнено" if slot['type'] == 'on' else "Вимкнено"
        p_bg = GREEN_PILL_BG if slot['type'] == 'on' else RED_PILL_BG
        p_fg = GREEN_PILL_TEXT if slot['type'] == 'on' else RED_PILL_TEXT

        py = y + (row_h - pill_h) / 2
        draw.rounded_rectangle(
            [sc(CX0), sc(py), sc(CX0 + pill_w), sc(py + pill_h)],
            radius=sc(pill_h / 2), fill=p_bg
        )
        draw.text((sc(CX0 + pill_w / 2), sc(py + pill_h / 2)), time_range, font=fp, fill=p_fg, anchor="mm")
        draw.text((sc(CX0 + pill_w + 26), sc(y + row_h / 2)), f"{dur_words} · {status_word}", font=fr, fill=TEXT_SEC, anchor="lm")
        y += row_h

    # 7. Анонс наступних 2 днів (дата + кольорова шкала з годинами всередині)
    if has_preview:
        y += 24
        draw.line([(sc(CX0), sc(y)), (sc(CX1), sc(y))], fill=DIVIDER, width=sc(2))
        y += 2 + 24

        p_bar_h = 44
        for p_idx, (p_dt, p_timeline) in enumerate(preview_days):
            draw.text((sc(CX0), sc(y + 17)), format_date_card_ua(p_dt), font=fpd, fill=TEXT_DARK, anchor="lm")
            y += 34 + 12

            for idx, slot in enumerate(p_timeline):
                x0 = CX0 + (slot['start'] / 1440.0) * total_bar_w
                x1 = CX0 + (slot['end'] / 1440.0) * total_bar_w
                if idx > 0:
                    x0 += gap / 2
                if idx < len(p_timeline) - 1:
                    x1 -= gap / 2
                seg_color = GREEN_SOLID if slot['type'] == 'on' else RED_SOLID
                r = min(12, (x1 - x0) / 2)
                draw.rounded_rectangle([sc(x0), sc(y), sc(x1), sc(y + p_bar_h)], radius=sc(r), fill=seg_color)

                label = _fmt_bar_dur(slot['start'], slot['end'])
                tb = draw.textbbox((0, 0), label, font=fbar)
                tw = (tb[2] - tb[0]) / S
                if tw <= (x1 - x0) - 14:
                    draw.text((sc((x0 + x1) / 2), sc(y + p_bar_h / 2)), label, font=fbar, fill="#FFFFFF", anchor="mm")

            y += p_bar_h
            if p_idx < len(preview_days) - 1:
                y += preview_gap_h
        y += 6
    else:
        y += 10

    # 8. Нижня плашка — лише адреса сайту (клікабельна кнопка під фото в Telegram)
    y += 24
    draw.rounded_rectangle(
        [sc(CX0), sc(y), sc(CX1), sc(y + link_h)],
        radius=sc(18), fill=BG_SUB
    )
    draw.text((sc((CX0 + CX1) / 2), sc(y + link_h / 2)), site_display, font=flu, fill=TEXT_MUTED, anchor="mm")

    # 9. Коротке застереження під блоком сайту
    y += link_h + disc_gap
    draw.text((sc((CX0 + CX1) / 2), sc(y + disc_title_h / 2)), SCHEDULE_INACTIVE_NOTE, font=fdisc_b, fill=TEXT_SEC, anchor="mm")
    y += disc_title_h + 4
    for dline in disc_lines:
        draw.text((sc((CX0 + CX1) / 2), sc(y + disc_line_h / 2)), dline, font=fdisc, fill=TEXT_MUTED, anchor="mm")
        y += disc_line_h

    # Даунсемплінг LANCZOS + легкий прогресивний JPEG (subsampling=0 для чіткого кольорового тексту)
    img_final = img.resize((W, total_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img_final.save(buf, format="JPEG", quality=92, optimize=True, progressive=True, subsampling=0)
    return buf.getvalue()

def _build_day_timeline(merged_events, day_offset=0):
    """Будує суцільну 24-годинну шкалу вкл/викл для доби day_offset (0 = сьогодні, 1 = завтра, ...)."""
    win_start = day_offset * 1440
    win_end = win_start + 1440
    day_off = []
    for ev in merged_events:
        if ev['start'] < win_end and ev['end'] > win_start:
            day_off.append({
                'start': max(win_start, ev['start']) - win_start,
                'end': min(win_end, ev['end']) - win_start,
                'continues_to': (ev['end'] - win_start) if ev['end'] > win_end else None,
            })
    day_off.sort(key=lambda x: x['start'])

    tl = []
    last = 0
    for off in day_off:
        if off['start'] > last:
            tl.append({'start': last, 'end': off['start'], 'type': 'on', 'continues_to': None})
        tl.append({'start': off['start'], 'end': off['end'], 'type': 'off', 'continues_to': off['continues_to']})
        last = off['end']
    if last < 1440:
        tl.append({'start': last, 'end': 1440, 'type': 'on', 'continues_to': None})
    return tl

def send_daily_schedule_summary(now: datetime, merged_events, force_refresh: bool = False, replace_msg_id: int = 0):
    """Надсилає картку графіка (раз на добу 00:00–08:00 або примусове оновлення перед 24-год автовидаленням каналу)."""
    today_key = f"daily_schedule_{now.strftime('%Y-%m-%d')}"
    state = load_weather_state()
    if not force_refresh and state.get(today_key):
        return

    timeline = _build_day_timeline(merged_events, 0)
    preview_offsets = (1, 2) if BOT_MODE == "cyclic" else (1,)
    preview_days = [
        (now + timedelta(days=d_off), _build_day_timeline(merged_events, d_off))
        for d_off in preview_offsets
    ]

    substation_name = "Ульянівська підстанція" if BOT_MODE == "cyclic" else "Графік погодинних відключень"
    queue_name = f"Черга {CYCLIC_QUEUE}" if BOT_MODE == "cyclic" else "Черга 6.2"
    site_plain_url = "https://mixaua.github.io/Grafik"
    site_display = "mixaua.github.io/Grafik"

    sent_ok = False
    sent_msg_id = None
    community_outages = get_community_outages()
    grid_state = get_grid_state()
    grid_level = grid_state["level"]
    grid_source = grid_state["source"]
    grid_source_note = grid_state["source_note"]
    src_meta = GRID_SOURCE_META.get((grid_source or "").strip().lower())
    src_cap_line = f"\n{src_meta['caption']}" if src_meta else ""
    reply_markup = build_grid_card_reply_markup(site_plain_url)

    card_kwargs = {
        "grid_level": grid_level,
        "grid_source": grid_source,
        "grid_source_note": grid_source_note,
    }
    if community_outages:
        ranges_str = ", ".join(f"{o.get('start_str', '')}–{o.get('end_str', '')}" for o in community_outages if o.get('start_str') and o.get('end_str'))
        card_kwargs.update({
            "header_title": "НАРОДНИЙ ГРАФІК",
            "badge_text": "Оновлено",
            "badge_bg": "#FEF3C7",
            "badge_fg": "#92400E",
            "extra_note": f"Аварійне відключення: {ranges_str}" if ranges_str else "",
        })
    try:
        prev_on = int(grid_state.get("reactions_on", 0) or 0)
        prev_off = int(grid_state.get("reactions_off", 0) or 0)
        if force_refresh and (prev_on > 0 or prev_off > 0) and grid_level == 0:
            refresh_line = (
                f"\nДякую за ваші реакції під попередньою карткою ({REACTION_OFF}: {prev_off}, {REACTION_ON}: {prev_on})! "
                "Я прибрав стару й виставив свіжу, щоб ніхто не плутався, тому попередні реакції обнулилися. "
                "Знову чекаю на вашу активність під цією карткою!"
            )
        else:
            refresh_line = (
                "\nЯ прибрав стару картку й виставив свіжу, щоб вона не зникла через автовидалення дописів у каналі."
                if force_refresh
                else ""
            )
        if grid_level == 0:
            vote_prompt = (
                f"\n\n{REACTION_OFF} ({GRID_VOTE_THRESHOLD}+) — підтвердити, що світла досі немає "
                f"(оновлю картку не частіше ніж раз на 6 год).\n"
                f"{REACTION_ON} ({GRID_VOTE_THRESHOLD}+) — перезапустити графік, коли години знову збігаються з реальністю.\n"
                f"Лише для абонентів: {queue_name}."
            )
            img_bytes = render_grid_emergency_card(
                now, substation_name, queue_name, site_display,
                grid_level=0,
                source_note=grid_source_note,
                grid_source=grid_source,
                timeline=timeline,
            )
            caption = (
                f"🚨 *{escape_markdown_v2(format_date_card_ua(now))}* · {escape_markdown_v2(queue_name)} · Аварійний режим"
                f"{escape_markdown_v2(src_cap_line)}"
                f"{escape_markdown_v2(refresh_line)}"
                f"{escape_markdown_v2(vote_prompt)}"
            )
        else:
            mode_note = GRID_MODE_NOTES.get(grid_level, "")
            note_line = f"\n\n{mode_note}" if mode_note else ""
            morning_line = (
                refresh_line
                if force_refresh
                else "\nПідготував для вас актуальний графік на сьогодні — тримайте!"
            )
            vote_prompt = (
                f"\n\nЯкщо світло зникло й графік перестав відповідати ситуації — ставте під цією (останньою) карткою {REACTION_OFF} "
                f"(потрібно {GRID_VOTE_THRESHOLD}+ «привидів», щоб перевести в аварійний режим).\n"
                f"Лише для абонентів: {queue_name}. Інші емоджі теж можна ставити."
            )
            img_bytes = render_daily_schedule_card(
                now, timeline, substation_name, queue_name, site_display, preview_days=preview_days, **card_kwargs
            )
            caption = (
                f"📅 *{escape_markdown_v2(format_date_card_ua(now))}* · {escape_markdown_v2(queue_name)}"
                f"{escape_markdown_v2(src_cap_line)}"
                f"{escape_markdown_v2(morning_line)}"
                f"{escape_markdown_v2(note_line)}"
                f"{escape_markdown_v2(vote_prompt)}"
            )
        sent_ok, sent_msg_id = _send_telegram_photo_ex(
            img_bytes,
            caption=caption,
            reply_markup=reply_markup,
        )
    except Exception as e:
        print(f"⚠️ Не вдалося згенерувати/надіслати картку: {e}")

    # Текстовий фолбек, якщо Pillow недоступний або sendPhoto не пройшов
    if not sent_ok:
        date_label = format_date_ua(now)
        header = (
            f"⚡ *Ульянівська підстанція · Черга {escape_markdown_v2(CYCLIC_QUEUE)}*"
            if BOT_MODE == "cyclic"
            else "⚡ *Черга 6\\.2*"
        )
        lines = []
        for slot in timeline:
            s_str = format_time_display(slot['start'])
            e_str = "00:00" if slot['end'] == 1440 else format_time_display(slot['end'])
            dur = calculate_duration_from_min(slot['start'], slot['end'])
            icon = "⬜" if slot['type'] == 'on' else "⬛"
            status_label = "увімкнено" if slot['type'] == 'on' else "вимкнено"
            lines.append(
                f"{icon} {escape_markdown_v2(s_str)} \\- {escape_markdown_v2(e_str)} "
                f"\\({escape_markdown_v2(dur)}\\) — {escape_markdown_v2(status_label)}"
            )
            if slot['continues_to']:
                cont_end_min = min(slot['continues_to'], 2880)
                cont_end_str = "00:00" if cont_end_min == 2880 else format_time_display(cont_end_min)
                cont_dur = calculate_duration_from_min(1440, cont_end_min)
                lines.append(
                    f"↪ завтра: 00:00 \\- {escape_markdown_v2(cont_end_str)} "
                    f"\\({escape_markdown_v2(cont_dur)}\\) — вимкнено"
                )
        body = "\n".join(lines)
        msg = f"📅 *Графік на сьогодні — {date_label}*\n{header}\n\n{body}\n\n📊 *Графік:* {SITE_URL}"
        sent_ok = send_telegram_message(msg)

    if sent_ok:
        if grid_level != 0:
            state[today_key] = True
        if isinstance(sent_msg_id, int) and sent_msg_id > 0:
            if force_refresh and isinstance(replace_msg_id, int) and replace_msg_id > 0 and replace_msg_id != sent_msg_id:
                _delete_telegram_message(replace_msg_id)
            state["grid_card_message_id"] = sent_msg_id
            state["grid_card_date"] = now.strftime('%Y-%m-%d')
            state["grid_card_sent_ts"] = int(time.time())
        save_weather_state(state)
        kind = "Оновлена (keep-alive)" if force_refresh else "Короткий графік"
        print(f"✅ {kind} на {now.strftime('%Y-%m-%d')} надіслано.")

# ============================================================
# --- ПОГОДА ---
# ============================================================

def get_wind_description(speed_kmh):
    if speed_kmh < 5:
        return "повний штиль"
    elif speed_kmh < 15:
        return "легкий вітерець"
    elif speed_kmh < 25:
        return "помірний вітер"
    elif speed_kmh < 40:
        return "вітряно"
    elif speed_kmh < 60:
        return "сильний вітер"
    else:
        return "шторм"

def get_weather_period_data(hourly_data, hours_range):
    start_idx, end_idx = hours_range
    temps = hourly_data['temperature_2m'][start_idx:end_idx]
    precip_prob = hourly_data['precipitation_probability'][start_idx:end_idx]
    precip = hourly_data['precipitation'][start_idx:end_idx]
    wind = hourly_data['windspeed_10m'][start_idx:end_idx]
    cloud = hourly_data['cloudcover'][start_idx:end_idx]
    codes = hourly_data['weathercode'][start_idx:end_idx]

    avg_temp = round(sum(temps) / len(temps)) if temps else 0
    avg_precip_prob = round(sum(precip_prob) / len(precip_prob)) if precip_prob else 0
    total_precip = round(sum(precip), 1) if precip else 0
    avg_wind = round(sum(wind) / len(wind)) if wind else 0
    avg_cloud = round(sum(cloud) / len(cloud)) if cloud else 0
    dominant_code = max(set(codes), key=codes.count) if codes else 0

    return {
        'temp': avg_temp,
        'precip_prob': avg_precip_prob,
        'precip_mm': total_precip,
        'wind_kmh': avg_wind,
        'wind_desc': get_wind_description(avg_wind),
        'cloudcover': avg_cloud,
        'weathercode': dominant_code,
    }

def get_weather_label(weathercode):
    if weathercode == 0: return "ясно"
    elif weathercode == 1: return "переважно ясно"
    elif weathercode == 2: return "мінлива хмарність"
    elif weathercode == 3: return "хмарно"
    elif weathercode in (45, 48): return "туман"
    elif weathercode in (51, 53, 55): return "мряка"
    elif weathercode in (56, 57): return "крижана мряка"
    elif weathercode in (61, 80): return "невеликий дощ"
    elif weathercode in (63, 81): return "дощ"
    elif weathercode in (65, 82): return "сильний дощ"
    elif weathercode in (71, 85): return "невеликий сніг"
    elif weathercode in (73, 86): return "сніг"
    elif weathercode == 75: return "сильний сніг"
    elif weathercode == 77: return "снігова крупа"
    elif weathercode == 95: return "гроза"
    elif weathercode in (96, 99): return "гроза з градом"
    else: return "мінлива погода"

def fetch_weather_data():
    print("🌤️ [WEATHER] Завантажуємо дані з Open-Meteo...")
    try:
        response = requests.get(WEATHER_API, timeout=15)
        if not response.ok:
            print(f"❌ [WEATHER] Open-Meteo відповів: {response.status_code}")
            return None
        data = response.json()
        print(f"✅ [WEATHER] Дані отримано. Доступно годин: {len(data.get('hourly', {}).get('temperature_2m', []))}")
        return data
    except Exception as e:
        print(f"❌ [WEATHER] Помилка запиту: {e}")
        return None

def get_hourly_index(day_offset, hour):
    return day_offset * 24 + hour

# ============================================================
# --- ВИКЛИК GEMINI З КАСКАДОМ МОДЕЛЕЙ ---
# ============================================================

def call_gemini_for_weather(prompt_text):
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        print("⚠️ [WEATHER] GEMINI_API_KEY не знайдено, використовуємо заглушку.")
        return None

    # ПАТЧ 1: збільшено maxOutputTokens до 2500
    payload = {
        "contents": [{"parts": [{"text": prompt_text}]}],
        "generationConfig": {
            "temperature": 0.9,
            "maxOutputTokens": 2500,
        }
    }

    for model_id in GEMINI_MODELS:
        url = f"{GEMINI_API_BASE.format(model=model_id)}?key={api_key}"
        print(f"🔄 [WEATHER] Спроба моделі: {model_id}")

        for attempt in range(1, 4):
            try:
                response = requests.post(url, json=payload, timeout=30)

                if response.status_code == 200:
                    result = response.json()
                    text = (result.get('candidates', [{}])[0]
                                  .get('content', {})
                                  .get('parts', [{}])[0]
                                  .get('text', '').strip())
                    if text:
                        print(f"✅ [WEATHER] {model_id} — спроба {attempt} успішна ({len(text)} символів)")
                        return text
                    else:
                        print(f"⚠️ [WEATHER] {model_id} — порожня відповідь на спробі {attempt}")

                elif response.status_code in (429, 503):
                    wait = 5 * attempt
                    print(f"⏳ [WEATHER] {model_id} — {response.status_code}, чекаю {wait}s (спроба {attempt}/3)")
                    if attempt < 3:
                        time.sleep(wait)

                else:
                    print(f"❌ [WEATHER] {model_id} — HTTP {response.status_code}, переходимо до наступної моделі")
                    break

            except Exception as e:
                print(f"❌ [WEATHER] {model_id} — помилка спроби {attempt}: {e}")
                if attempt < 3:
                    time.sleep(5)

        print(f"⚠️ [WEATHER] {model_id} вичерпала спроби — перемикаємось...")

    print("🚨 [WEATHER] Всі моделі недоступні, повертаємо None.")
    return None

# ============================================================
# --- СТАН ---
# ============================================================

def load_weather_state():
    state_path = 'scripts/state.json'
    if os.path.exists(state_path):
        try:
            with open(state_path, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            if not content:
                print("⚠️ [WEATHER] state.json порожній, починаємо з нуля.")
                return {}
            return json.loads(content)
        except Exception as e:
            print(f"⚠️ [WEATHER] Не вдалось прочитати state.json: {e}, починаємо з нуля.")
    return {}

def save_weather_state(state):
    """
    ПАТЧ 2: Зберігаємо state.json з автоматичним очищенням старих ключів.
    Тримаємо тільки:
      - forecast_YYYY-MM-DD за останні 2 дні
      - weather_*_YYYY-MM-DD за сьогодні
      - last_weather_texts (антиповтор)
      - індекси літератури (ON_event_index, OFF_event_index)
    """
    state_path = 'scripts/state.json'
    try:
        existing = {}
        if os.path.exists(state_path):
            try:
                with open(state_path, 'r', encoding='utf-8') as f:
                    existing = json.load(f)
            except:
                pass
        existing.update(state)

        # Очищення: залишаємо тільки актуальні ключі
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        keep_dates = {today, yesterday, tomorrow}

        cleaned = {}
        for k, v in existing.items():
            # Зберігаємо індекси літератури
            if k in ('ON_event_index', 'OFF_event_index'):
                cleaned[k] = v
                continue
            # Зберігаємо антиповтор
            if k == 'last_weather_texts':
                cleaned[k] = v
                continue
            # Зберігаємо forecast тільки за актуальні дати
            if k.startswith('forecast_'):
                date_part = k.replace('forecast_', '')
                if date_part in keep_dates:
                    cleaned[k] = v
                else:
                    print(f"🗑️ [STATE] Видаляємо старий ключ: {k}")
                continue
            # Зберігаємо weather_* та daily_schedule_* тільки за сьогодні
            if k.startswith('weather_') or k.startswith('daily_schedule_'):
                if today in k:
                    cleaned[k] = v
                else:
                    print(f"🗑️ [STATE] Видаляємо старий ключ: {k}")
                continue
            # Інші ключі — зберігаємо
            cleaned[k] = v

        with open(state_path, 'w', encoding='utf-8') as f:
            json.dump(cleaned, f, ensure_ascii=False, indent=4)
        print("💾 [WEATHER] Стан збережено в state.json (старі ключі очищено)")
    except Exception as e:
        print(f"❌ [WEATHER] Помилка збереження стану: {e}")

def is_weather_sent(state, key):
    today = datetime.now().strftime("%Y-%m-%d")
    full_key = f"weather_{key}_{today}"
    sent = state.get(full_key, False)
    if sent:
        print(f"⏭️ [WEATHER] Повідомлення '{key}' вже відправлено сьогодні ({today}), пропускаємо.")
    return sent

def mark_weather_sent(state, key):
    today = datetime.now().strftime("%Y-%m-%d")
    full_key = f"weather_{key}_{today}"
    state[full_key] = True
    print(f"🔖 [WEATHER] Позначено як відправлено: '{key}' за {today}")
    return state

def format_date_ua(dt):
    months = {1:"січня",2:"лютого",3:"березня",4:"квітня",5:"травня",
              6:"червня",7:"липня",8:"серпня",9:"вересня",10:"жовтня",
              11:"листопада",12:"грудня"}
    days = {0:"понеділок",1:"вівторок",2:"середа",3:"четвер",
            4:"п'ятниця",5:"субота",6:"неділя"}
    return f"{dt.day:02d} {months[dt.month]} \\({escape_markdown_v2(days[dt.weekday()])}\\)"

# ============================================================
# --- АНТИПОВТОР: збереження та завантаження текстів ---
# ============================================================

def load_last_weather_texts():
    """Повертає dict з 'today' та 'tomorrow' або порожній dict."""
    state = load_weather_state()
    texts = state.get('last_weather_texts', {})
    if texts:
        print(f"📚 [ANTIREPEAT] Завантажено попередні тексти: today={len(texts.get('today',''))}с, tomorrow={len(texts.get('tomorrow',''))}с")
    else:
        print("📚 [ANTIREPEAT] Попередніх текстів немає.")
    return texts

def save_last_weather_texts(today_text, tomorrow_text):
    """Зберігає два тексти вранішнього прогнозу для антиповтору."""
    state = load_weather_state()
    state['last_weather_texts'] = {
        'today': today_text,
        'tomorrow': tomorrow_text,
    }
    save_weather_state(state)
    print(f"💾 [ANTIREPEAT] Збережено тексти для антиповтору.")

def build_antirepeat_block(last_texts):
    """Формує блок для промпту з проханням не повторювати стиль."""
    if not last_texts:
        return ""
    parts = []
    if last_texts.get('today'):
        parts.append(f"Текст 1:\n{last_texts['today']}")
    if last_texts.get('tomorrow'):
        parts.append(f"Текст 2:\n{last_texts['tomorrow']}")
    if not parts:
        return ""
    joined = "\n\n".join(parts)
    return (
        f"\n\nПОПЕРЕДНІ ТЕКСТИ (уникай повторення стилю, зворотів, структури речень):\n"
        f"{joined}\n"
        f"Пиши інакше — інший ритм, інші початки речень, інший кут зору на ту саму погоду."
    )

# ============================================================
# --- ПРОМПТИ ---
# ============================================================

def build_weather_summary_prompt(morning, afternoon, evening, date_str, day_word,
                                  temp_min=None, temp_max=None, changes=None,
                                  last_texts=None):
    def pd(d):
        s = "+" if d['temp'] > 0 else ""
        cloud = "ясно" if d['cloudcover'] < 30 else ("хмарно" if d['cloudcover'] > 70 else "мінлива хмарність")
        rain = ", можливий дощ" if d['precip_prob'] > 40 else ""
        return f"{s}{d['temp']}°, {cloud}, {d['wind_desc']}{rain}"

    temp_changes = []
    if abs(morning['temp'] - afternoon['temp']) >= 4:
        diff = afternoon['temp'] - morning['temp']
        temp_changes.append(f"вдень {'потепліє' if diff > 0 else 'похолодає'} на {abs(diff)}°")
    if abs(afternoon['temp'] - evening['temp']) >= 4:
        diff = evening['temp'] - afternoon['temp']
        temp_changes.append(f"ввечері {'потепліє' if diff > 0 else 'похолодає'} на {abs(diff)}°")

    temp_note = f"\nУВАГА — різка зміна: {'; '.join(temp_changes)}!" if temp_changes else ""

    if changes:
        changes_list = "\n".join(
            f"- {c['time']}: було {c['old']} → стало {c['new']}" for c in changes
        )
        changes_note = (
            f"\n\nПорівняно з ранковим прогнозом є зміни:\n{changes_list}\n"
            f"В кінці тексту додай одне невимушене речення про ці зміни — "
            f"тепло і по-сусідськи, без паніки."
        )
    else:
        changes_note = (
            "\n\nПорівняно з ранковим прогнозом змін немає. "
            "В кінці тексту додай одне коротке речення що прогноз підтверджується — "
            "тепло і по-сусідськи, як між знайомими."
        )

    # ПАТЧ 3: антиповтор
    antirepeat_block = build_antirepeat_block(last_texts)

    return f"""Ти — погодний помічник для українського села Миколаївка.
Напиши прогноз погоди {day_word} ({date_str}) — 2-3 повних завершених речення.

Дані:
- Ранок: {pd(morning)}
- День: {pd(afternoon)}
- Вечір: {pd(evening)}{temp_note}{changes_note}{antirepeat_block}

Правила:
- Пиши живою українською, як сусід розповідає
- Обов'язково дай практичну пораду (парасолька, куртка, прогулянка тощо)
- Якщо є різкі зміни між частинами дня — згадай словами ("вдень потепліє", "ввечері похолодає")
- НЕ називай конкретні температури в градусах — описуй словами (тепло, прохолодно, холодно)
- Кожне речення має бути повністю завершеним, закінчуватись крапкою
- Одразу текст без вступних фраз ("Ось прогноз", "Звісно", "Будь ласка" тощо)
- Без Markdown та емодзі всередині тексту

Напиши прогноз:"""


def _fallback_summary(morning, afternoon, evening):
    has_rain = any(d['precip_prob'] > 40 for d in [morning, afternoon, evening])
    avg_cloud = round((morning['cloudcover'] + afternoon['cloudcover'] + evening['cloudcover']) / 3)
    avg_temp = round((morning['temp'] + afternoon['temp'] + evening['temp']) / 3)
    t = f"+{avg_temp}°" if avg_temp > 0 else f"{avg_temp}°"
    if has_rain:
        return f"День дощовий, середня температура {t}. Варто взяти парасольку та одягнутися тепліше."
    elif avg_cloud < 30:
        return f"День очікується ясний і сонячний, близько {t}. Гарна погода для прогулянки."
    elif avg_cloud < 70:
        return f"Хмарно, але без опадів, близько {t}. Можна сміливо планувати справи надворі."
    else:
        return f"Похмурий день без суттєвих опадів, близько {t}. Тепло одягайтеся."

# ============================================================
def get_weather_icon(weathercode, cloudcover=50):
    if weathercode == 0: return "☀️"
    elif weathercode in (1, 2): return "🌤️" if cloudcover < 50 else "⛅"
    elif weathercode == 3: return "☁️"
    elif weathercode in (45, 48): return "🌫️"
    elif weathercode in (51, 53, 55, 56, 57): return "🌦️"
    elif weathercode in (61, 63, 65, 80, 81, 82): return "🌧️"
    elif weathercode in (71, 73, 75, 77, 85, 86): return "🌨️"
    elif weathercode in (95, 96, 99): return "⛈️"
    else: return "🌡️"

# ============================================================
# --- ЗБЕРЕЖЕННЯ ТА ПОРІВНЯННЯ ПРОГНОЗІВ ---
# ============================================================

def save_forecast_snapshot(date_str, timeline_groups):
    state = load_weather_state()
    key   = f"forecast_{date_str}"
    state[key] = timeline_groups
    save_weather_state(state)
    print(f"💾 [FORECAST] Збережено прогноз для {date_str} ({len(timeline_groups)} груп)")

def load_forecast_snapshot(date_str):
    state = load_weather_state()
    return state.get(f"forecast_{date_str}")

def build_timeline_groups(hourly_data, day_offset, hour_from, hour_to):
    hours = list(range(hour_from, hour_to))
    raw = []
    for h in hours:
        idx   = get_hourly_index(day_offset, h)
        raw.append({
            'hour':  h,
            'code':  hourly_data['weathercode'][idx],
            'temp':  round(hourly_data['temperature_2m'][idx]),
            'wind':  round(hourly_data['windspeed_10m'][idx]),
            'cloud': round(hourly_data['cloudcover'][idx]),
        })

    if not raw: return []

    groups = []
    cur = dict(raw[0])
    cur['hour_end'] = cur['hour'] + 1
    for r in raw[1:]:
        if r['code'] == cur['code']:
            cur['temp']     = round((cur['temp']  + r['temp'])  / 2)
            cur['wind']     = round((cur['wind']  + r['wind'])  / 2)
            cur['cloud']    = round((cur['cloud'] + r['cloud']) / 2)
            cur['hour_end'] = r['hour'] + 1
        else:
            groups.append(cur)
            cur = dict(r)
            cur['hour_end'] = cur['hour'] + 1
    groups.append(cur)
    return groups

def compare_forecasts(old_groups, new_groups):
    changes = []
    def expand(groups):
        hours = {}
        for g in groups:
            for h in range(g['hour'], g['hour_end']):
                hours[h] = g
        return hours

    old_map = expand(old_groups)
    new_map = expand(new_groups)
    all_hours = sorted(set(old_map) | set(new_map))
    processed = set()

    for h in all_hours:
        if h in processed: continue
        og = old_map.get(h)
        ng = new_map.get(h)
        if not og or not ng: continue

        code_changed = og['code'] != ng['code']
        temp_changed = abs(og['temp'] - ng['temp']) >= 3

        if code_changed or temp_changed:
            h_end = h + 1
            while h_end in all_hours:
                og2 = old_map.get(h_end)
                ng2 = new_map.get(h_end)
                if not og2 or not ng2: break
                if og2['code'] == og['code'] and ng2['code'] == ng['code']:
                    h_end += 1
                else:
                    break

            for hh in range(h, h_end): processed.add(hh)

            time_str = f"{h:02d}:00–{h_end % 24:02d}:00"
            old_t = f"+{og['temp']}°" if og['temp'] > 0 else f"{og['temp']}°"
            new_t = f"+{ng['temp']}°" if ng['temp'] > 0 else f"{ng['temp']}°"
            old_icon = get_weather_icon(og['code'], og['cloud'])
            new_icon = get_weather_icon(ng['code'], ng['cloud'])
            old_label = get_weather_label(og['code'])
            new_label = get_weather_label(ng['code'])

            changes.append({
                'time': time_str,
                'old':  f"{old_icon} {old_label}, {old_t}",
                'new':  f"{new_icon} {new_label}, {new_t}",
            })
    return changes

# ============================================================
# --- ВАЛІДАЦІЯ ТЕКСТУ GEMINI ---
# ============================================================

def _validate_gemini_text(text, fallback_fn, min_words=15):
    """
    ПАТЧ 4: Якщо текст обрізаний посередині речення — відрізаємо
    до останнього завершеного речення (крапка, знак оклику, знак питання).
    """
    if not text:
        return fallback_fn(), True

    text = text.strip()
    text = re.sub(
        r'^(ось|звісно|тримайте|будь ласка|пропоную|відповідь|результат|готово|тримай|на\s)[:\s]+',
        '', text, flags=re.IGNORECASE
    ).strip()

    # Обрізаємо до останнього завершеного речення
    end_chars = ('.', '!', '?')
    last_end = -1
    for i, ch in enumerate(text):
        if ch in end_chars:
            last_end = i

    if last_end == -1:
        # Жодного завершеного речення — fallback
        print(f"⚠️ [WEATHER] Текст не має завершених речень, fallback")
        return fallback_fn(), True

    if last_end < len(text) - 1:
        trimmed = text[:last_end + 1]
        print(f"✂️ [WEATHER] Обрізано незавершений хвіст: '{text[last_end+1:].strip()[:50]}...'")
        text = trimmed

    word_count = len(text.split())
    if word_count < min_words:
        print(f"⚠️ [WEATHER] Текст занадто короткий ({word_count} слів < {min_words}), fallback")
        return fallback_fn(), True

    return text, False

# ============================================================
# --- КОМПАКТНИЙ БЛОК ПОГОДИ ---
# ============================================================

def build_weather_compact_block(dominant_code, dominant_cloud, avg_wind_kmh,
                                 temp_min, temp_max, all_codes, all_winds):
    weather_icon = get_weather_icon(dominant_code, dominant_cloud)
    weather_label = get_weather_label(dominant_code)
    line1 = f"{weather_icon} {escape_markdown_v2(weather_label)}"

    def fmt_t(t):
        return f"+{t}°" if t > 0 else f"{t}°"

    if temp_min == temp_max:
        temp_range = escape_markdown_v2(fmt_t(temp_min))
    else:
        temp_range = f"{escape_markdown_v2(fmt_t(temp_min))}\\.\\.\\. {escape_markdown_v2(fmt_t(temp_max))}"
    line2 = f"🌡️ {temp_range}"

    wind_desc = get_wind_description(avg_wind_kmh)
    line3 = f"💨 {escape_markdown_v2(wind_desc)}"

    anomalies = []
    if any(c in (95, 96, 99) for c in all_codes):
        anomalies.append("Гроза")
    if any(c in (45, 48) for c in all_codes):
        anomalies.append("Туман")
    max_wind = max(all_winds) if all_winds else avg_wind_kmh
    if max_wind >= 40:
        anomalies.append("Сильний вітер")
    if temp_max >= 35:
        anomalies.append("Екстремальна спека")
    if temp_min <= -15:
        anomalies.append("Екстремальний мороз")

    line4 = ""
    if anomalies:
        anomaly_str = " ".join(f"{escape_markdown_v2(a)}\\!" for a in anomalies)
        line4 = f"\n⚠️ {anomaly_str}"

    return f"{line1}\n{line2}\n{line3}{line4}"

# ============================================================
# --- ПРОМПТ: два дні одним запитом ---
# ============================================================

def build_weather_summary_prompt_two_days(
    today_morning, today_afternoon, today_evening,
    tmrw_morning,  tmrw_afternoon,  tmrw_evening,
    today_str, tomorrow_str,
    today_temp_min=None, today_temp_max=None,
    tmrw_temp_min=None,  tmrw_temp_max=None,
    changes=None,
    last_texts=None,
):
    def pd(d):
        s = "+" if d['temp'] > 0 else ""
        cloud = "ясно" if d['cloudcover'] < 30 else ("хмарно" if d['cloudcover'] > 70 else "мінлива хмарність")
        rain = ", можливий дощ" if d['precip_prob'] > 40 else ""
        return f"{s}{d['temp']}°, {cloud}, {d['wind_desc']}{rain}"

    changes_note = ""
    if changes:
        changes_list = "\n".join(
            f"- {c['time']}: було {c['old']} → стало {c['new']}" for c in changes
        )
        changes_note = (
            f"\n\nУВАГА — порівняно з вчорашнім прогнозом є зміни на сьогодні:\n"
            f"{changes_list}\n"
            f"Якщо зміни суттєві — згадай про це в описі сьогодні коротко і спокійно."
        )

    # ПАТЧ 3: антиповтор
    antirepeat_block = build_antirepeat_block(last_texts)

    return f"""Ти — погодний помічник для українського села Миколаївка.
Напиши два окремих прогнози: спочатку на сьогодні ({today_str}), потім на завтра ({tomorrow_str}).

=== СЬОГОДНІ ({today_str}) ===
- Ранок: {pd(today_morning)}
- День:  {pd(today_afternoon)}
- Вечір: {pd(today_evening)}{changes_note}

=== ЗАВТРА ({tomorrow_str}) ===
- Ранок: {pd(tmrw_morning)}
- День:  {pd(tmrw_afternoon)}
- Вечір: {pd(tmrw_evening)}{antirepeat_block}

Правила:
- Для сьогодні — 3-4 повних завершених речення
- Для завтра — 2-3 повних завершених речення
- Пиши живою українською, як сусід розповідає — щоразу інакше, різний ритм і кут зору
- Обов'язково дай практичну пораду (парасолька, куртка, прогулянка тощо)
- Якщо є різкі зміни між частинами дня — згадай словами ("вдень потепліє", "ввечері похолодає")
- НЕ називай конкретні температури в градусах — описуй словами (тепло, прохолодно, холодно)
- Кожне речення закінчується крапкою
- Без вступних фраз, без Markdown, без емодзі

ВАЖЛИВО: відповідай СТРОГО у форматі нижче, мітки обов'язкові, без змін:
###СЬОГОДНІ###
(текст про сьогодні)
###ЗАВТРА###
(текст про завтра)"""


def _parse_two_day_sections(ai_text):
    """Розбирає відповідь Gemini за мітками ###СЬОГОДНІ### і ###ЗАВТРА###."""
    ai_text = ai_text.strip()
    ai_text = re.sub(
        r'^(ось|звісно|тримайте|будь ласка|пропоную|відповідь|результат|готово|тримай|на\s)[:\s]+',
        '', ai_text, flags=re.IGNORECASE
    ).strip()

    def extract(text, marker):
        pattern = rf'###{marker}###\s*(.*?)(?=###|\Z)'
        match = re.search(pattern, text, re.DOTALL)
        return match.group(1).strip() if match else ""

    today_text    = extract(ai_text, "СЬОГОДНІ")
    tomorrow_text = extract(ai_text, "ЗАВТРА")

    print(f"📝 [WEATHER] Розібрано two-day: сьогодні={len(today_text)}с, завтра={len(tomorrow_text)}с")

    if not today_text and not tomorrow_text:
        print("⚠️ [WEATHER] Мітки не знайдено, fallback на абзаци")
        paragraphs = [p.strip() for p in ai_text.strip().split('\n\n') if p.strip()]
        today_text    = paragraphs[0] if len(paragraphs) > 0 else ""
        tomorrow_text = paragraphs[1] if len(paragraphs) > 1 else ""

    return today_text, tomorrow_text

# ============================================================
# --- send_weather_today ---
# ============================================================

def send_weather_today(weather_data):
    """Денне повідомлення: два компактні блоки — сьогодні і завтра."""
    print(f"\n🌅 [WEATHER] Формуємо прогноз на сьогодні+завтра...")

    state = load_weather_state()
    if is_weather_sent(state, "day_report"):
        return

    hourly   = weather_data.get('hourly', {})
    daily    = weather_data.get('daily', {})
    now      = datetime.now()
    tomorrow = now + timedelta(days=1)
    today_str = now.strftime("%Y-%m-%d")
    tmrw_str  = tomorrow.strftime("%Y-%m-%d")

    try:
        today_temp_max = round(daily['temperature_2m_max'][0])
        today_temp_min = round(daily['temperature_2m_min'][0])
    except (KeyError, IndexError, TypeError) as e:
        print(f"⚠️ [WEATHER] daily сьогодні недоступний: {e}")
        today_temp_min = today_temp_max = None

    try:
        tmrw_temp_max = round(daily['temperature_2m_max'][1])
        tmrw_temp_min = round(daily['temperature_2m_min'][1])
    except (KeyError, IndexError, TypeError) as e:
        print(f"⚠️ [WEATHER] daily завтра недоступний: {e}")
        tmrw_temp_min = tmrw_temp_max = None

    # Компактний блок СЬОГОДНІ
    today_start = get_hourly_index(0, 6)
    today_end   = get_hourly_index(0, 22)
    today_codes  = hourly['weathercode'][today_start:today_end]
    today_clouds = hourly['cloudcover'][today_start:today_end]
    today_winds  = hourly['windspeed_10m'][today_start:today_end]
    today_dominant_code = max(set(today_codes),  key=today_codes.count)  if today_codes  else 0
    today_avg_cloud     = round(sum(today_clouds) / len(today_clouds))    if today_clouds else 50
    today_avg_wind      = round(sum(today_winds)  / len(today_winds))     if today_winds  else 0

    if today_temp_min is None or today_temp_max is None:
        today_temps = hourly['temperature_2m'][today_start:today_end]
        today_temp_min = round(min(today_temps)) if today_temps else 0
        today_temp_max = round(max(today_temps)) if today_temps else 0

    today_compact = build_weather_compact_block(
        dominant_code=today_dominant_code, dominant_cloud=today_avg_cloud,
        avg_wind_kmh=today_avg_wind, temp_min=today_temp_min, temp_max=today_temp_max,
        all_codes=today_codes, all_winds=today_winds,
    )

    # Компактний блок ЗАВТРА
    tmrw_start = get_hourly_index(1, 6)
    tmrw_end   = get_hourly_index(1, 22)
    tmrw_codes  = hourly['weathercode'][tmrw_start:tmrw_end]
    tmrw_clouds = hourly['cloudcover'][tmrw_start:tmrw_end]
    tmrw_winds  = hourly['windspeed_10m'][tmrw_start:tmrw_end]
    tmrw_dominant_code = max(set(tmrw_codes),  key=tmrw_codes.count)  if tmrw_codes  else 0
    tmrw_avg_cloud     = round(sum(tmrw_clouds) / len(tmrw_clouds))    if tmrw_clouds else 50
    tmrw_avg_wind      = round(sum(tmrw_winds)  / len(tmrw_winds))     if tmrw_winds  else 0

    if tmrw_temp_min is None or tmrw_temp_max is None:
        tmrw_temps = hourly['temperature_2m'][tmrw_start:tmrw_end]
        tmrw_temp_min = round(min(tmrw_temps)) if tmrw_temps else 0
        tmrw_temp_max = round(max(tmrw_temps)) if tmrw_temps else 0

    tmrw_compact = build_weather_compact_block(
        dominant_code=tmrw_dominant_code, dominant_cloud=tmrw_avg_cloud,
        avg_wind_kmh=tmrw_avg_wind, temp_min=tmrw_temp_min, temp_max=tmrw_temp_max,
        all_codes=tmrw_codes, all_winds=tmrw_winds,
    )

    # Дані по частинах дня
    today_morning   = get_weather_period_data(hourly, (get_hourly_index(0, 6),  get_hourly_index(0, 10)))
    today_afternoon = get_weather_period_data(hourly, (get_hourly_index(0, 11), get_hourly_index(0, 16)))
    today_evening   = get_weather_period_data(hourly, (get_hourly_index(0, 17), get_hourly_index(0, 21)))
    tmrw_morning    = get_weather_period_data(hourly, (get_hourly_index(1, 6),  get_hourly_index(1, 10)))
    tmrw_afternoon  = get_weather_period_data(hourly, (get_hourly_index(1, 11), get_hourly_index(1, 16)))
    tmrw_evening    = get_weather_period_data(hourly, (get_hourly_index(1, 17), get_hourly_index(1, 21)))

    # Порівняння з вчорашнім прогнозом
    today_groups = build_timeline_groups(hourly, 0, 6, 22)
    old_groups   = load_forecast_snapshot(today_str)
    changes      = compare_forecasts(old_groups, today_groups) if old_groups else []

    # ПАТЧ 3: завантажуємо попередні тексти для антиповтору
    last_texts = load_last_weather_texts()

    raw_ai = call_gemini_for_weather(
        build_weather_summary_prompt_two_days(
            today_morning, today_afternoon, today_evening,
            tmrw_morning,  tmrw_afternoon,  tmrw_evening,
            now.strftime("%d.%m"), tomorrow.strftime("%d.%m"),
            today_temp_min=today_temp_min, today_temp_max=today_temp_max,
            tmrw_temp_min=tmrw_temp_min,   tmrw_temp_max=tmrw_temp_max,
            changes=changes if changes else None,
            last_texts=last_texts,
        )
    )

    today_ai, tmrw_ai = _parse_two_day_sections(raw_ai) if raw_ai else ("", "")

    today_summary, _ = _validate_gemini_text(
        today_ai,
        fallback_fn=lambda: _fallback_summary(today_morning, today_afternoon, today_evening)
    )
    tmrw_summary, _ = _validate_gemini_text(
        tmrw_ai,
        fallback_fn=lambda: _fallback_summary(tmrw_morning, tmrw_afternoon, tmrw_evening)
    )

    # ПАТЧ 3: зберігаємо нові тексти для наступного циклу
    save_last_weather_texts(today_summary, tmrw_summary)

    # Зберігаємо snapshot завтра
    tmrw_groups = build_timeline_groups(hourly, 1, 6, 22)
    save_forecast_snapshot(tmrw_str, tmrw_groups)

    # Формуємо повідомлення
    date_today_ua = format_date_ua(now)
    date_tmrw_ua  = format_date_ua(tomorrow)
    time_str      = escape_markdown_v2(now.strftime("%H:%M"))

    lines = [
        f"🌤️ *{escape_markdown_v2('Погода в Миколаївці')}*\n\n",
        f"📅 {date_today_ua} — {escape_markdown_v2('сьогодні')}\n",
        f"🕙 {time_str}\n\n",
        f"{today_compact}\n\n",
        f"_{escape_markdown_v2(today_summary)}_\n\n",
        f"📅 {date_tmrw_ua} — {escape_markdown_v2('завтра')}\n\n",
        f"{tmrw_compact}\n\n",
        f"_{escape_markdown_v2(tmrw_summary)}_\n\n",
        f"📊 *Сайт:* https://mixaua\\.github\\.io/Grafik",
    ]

    send_telegram_message("".join(lines))
    print(f"✅ [WEATHER] Денний прогноз (сьогодні+завтра) відправлено.")

    state = mark_weather_sent(state, "day_report")
    save_weather_state(state)


# ============================================================
# --- send_weather_tomorrow ---
# ============================================================

def send_weather_tomorrow(weather_data):
    """Вечірнє повідомлення: компактний прогноз на завтра."""
    print(f"\n🔮 [WEATHER] Формуємо прогноз на завтра...")

    state = load_weather_state()
    if is_weather_sent(state, "night_report"):
        return

    hourly   = weather_data.get('hourly', {})
    daily    = weather_data.get('daily', {})
    now      = datetime.now()
    tomorrow = now + timedelta(days=1)
    tmrw_str = tomorrow.strftime("%Y-%m-%d")

    try:
        temp_max = round(daily['temperature_2m_max'][1])
        temp_min = round(daily['temperature_2m_min'][1])
    except (KeyError, IndexError, TypeError) as e:
        print(f"⚠️ [WEATHER] Не вдалось взяти daily діапазон: {e}, рахуємо з hourly")
        period = get_weather_period_data(hourly, (get_hourly_index(1, 6), get_hourly_index(1, 22)))
        temp_min = temp_max = period['temp']

    start_idx = get_hourly_index(1, 6)
    end_idx   = get_hourly_index(1, 22)
    day_codes  = hourly['weathercode'][start_idx:end_idx]
    day_clouds = hourly['cloudcover'][start_idx:end_idx]
    day_winds  = hourly['windspeed_10m'][start_idx:end_idx]
    dominant_code = max(set(day_codes),  key=day_codes.count) if day_codes  else 0
    avg_cloud     = round(sum(day_clouds) / len(day_clouds))   if day_clouds else 50
    avg_wind_kmh  = round(sum(day_winds)  / len(day_winds))    if day_winds  else 0

    compact_block = build_weather_compact_block(
        dominant_code=dominant_code, dominant_cloud=avg_cloud,
        avg_wind_kmh=avg_wind_kmh, temp_min=temp_min, temp_max=temp_max,
        all_codes=day_codes, all_winds=day_winds,
    )

    morning_data   = get_weather_period_data(hourly, (get_hourly_index(1, 6),  get_hourly_index(1, 10)))
    afternoon_data = get_weather_period_data(hourly, (get_hourly_index(1, 11), get_hourly_index(1, 16)))
    evening_data   = get_weather_period_data(hourly, (get_hourly_index(1, 17), get_hourly_index(1, 21)))

    new_groups = build_timeline_groups(hourly, 1, 6, 22)
    old_groups = load_forecast_snapshot(tmrw_str)
    changes    = compare_forecasts(old_groups, new_groups) if old_groups else []

    # ПАТЧ 3: антиповтор у вечірньому промпті
    last_texts = load_last_weather_texts()

    raw_summary = call_gemini_for_weather(
        build_weather_summary_prompt(
            morning_data, afternoon_data, evening_data,
            tomorrow.strftime("%d.%m"), "завтра",
            temp_min=temp_min, temp_max=temp_max,
            changes=changes if changes else None,
            last_texts=last_texts,
        )
    )
    final_summary, used_fallback = _validate_gemini_text(
        raw_summary,
        fallback_fn=lambda: _fallback_summary(morning_data, afternoon_data, evening_data)
    )
    if not used_fallback:
        print(f"✅ [WEATHER] Прийнято summary ({len(final_summary)} символів)")

    save_forecast_snapshot(tmrw_str, new_groups)

    date_tmrw_ua = format_date_ua(tomorrow)
    lines = [
        f"🌤️ *{escape_markdown_v2('Погода в Миколаївці')}*\n\n",
        f"📅 {date_tmrw_ua} — {escape_markdown_v2('завтра')}\n\n",
        f"{compact_block}\n\n",
        f"_{escape_markdown_v2(final_summary)}_\n\n",
        f"📊 *Сайт:* https://mixaua\\.github\\.io/Grafik",
    ]

    send_telegram_message("".join(lines))
    print(f"✅ [WEATHER] Прогноз на завтра відправлено.")

    state = mark_weather_sent(state, "night_report")
    save_weather_state(state)


# ============================================================
# --- ГОЛОВНИЙ ПОГОДНИЙ ДИСПЕТЧЕР ---
# ============================================================

def run_weather_bot(now_h, now_m):
    print(f"\n{'='*40}")
    print(f"🌤️ [WEATHER] Перевірка погодного блоку. Час: {now_h:02d}:{now_m:02d}")
    print(f"{'='*40}")

    state = load_weather_state()

    if 4 <= now_h < 18:
        if is_weather_sent(state, "day_report"):
            print("✅ [WEATHER] day_report вже відправлено сьогодні.")
            return
        print("🌅 [WEATHER] Вікно day_report. Прогноз на СЬОГОДНІ + ЗАВТРА.")
        weather_data = fetch_weather_data()
        if not weather_data:
            print("❌ [WEATHER] Не вдалося отримати дані погоди. Пропускаємо.")
            return
        send_weather_today(weather_data)

    elif 18 <= now_h < 24:
        if is_weather_sent(state, "night_report"):
            print("✅ [WEATHER] night_report вже відправлено.")
            return
        print("🌙 [WEATHER] Вікно night_report. Прогноз на ЗАВТРА (повний день).")
        weather_data = fetch_weather_data()
        if not weather_data:
            print("❌ [WEATHER] Не вдалося отримати дані погоди. Пропускаємо.")
            return
        send_weather_tomorrow(weather_data)

    else:
        print(f"😴 [WEATHER] Година {now_h} — поза вікнами (00-04 тиша).")


# ============================================================
# --- ЛОГІКА ЗАПУСКУ ---
# ============================================================

def run_bot():
    now = datetime.now()
    now_h = now.hour
    now_m = now.minute
    now_m_total = now_h * 60 + now_m

    current_time_str = now.strftime("%H:%M")
    days_ukr_cap = {0: "Понеділок", 1: "Вівторок", 2: "Середа", 3: "Четвер", 4: "П'ятниця", 5: "Субота", 6: "Неділя"}
    days_ukr = {k: v.lower() for k, v in days_ukr_cap.items()}
    today_dow = now.weekday()

    print(f"🕒 [START] {current_time_str} ({days_ukr_cap[today_dow]}) | Режим: {BOT_MODE} | Хвилина дня: {now_m_total}")

    all_events = []
    cycle_day = None
    if BOT_MODE == "cyclic":
        cycle_day = get_active_cycle_day_number(now)
        print(f"🔁 [CYCLIC] Ульянівська підстанція · {CYCLIC_QUEUE} | День {cycle_day}/3")
        for day_offset in range(3):
            target_date = now.date() + timedelta(days=day_offset)
            schedule = get_cyclic_day_slots(CYCLIC_QUEUE, target_date)
            for val in schedule:
                s_str, e_str = val.split('-')
                sh, sm = map(int, s_str.strip().split(':'))
                eh, em = map(int, e_str.strip().split(':'))
                st = sh * 60 + sm + (day_offset * 1440)
                et = (1440 if (eh == 0 and em == 0) or eh == 24 else eh * 60 + em) + (day_offset * 1440)
                all_events.append({'start': st, 'end': et})
    else:
        try:
            with open('database.json', 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return
        for day_offset in range(2):
            target_dow = (today_dow + day_offset) % 7
            schedule = data.get('queues', {}).get('6.2', {}).get(days_ukr[target_dow], [])
            for val in schedule:
                s_str, e_str = val.split('-')
                sh, sm = map(int, s_str.strip().split(':'))
                eh, em = map(int, e_str.strip().split(':'))
                st = sh * 60 + sm + (day_offset * 1440)
                et = (1440 if (eh == 0 and em == 0) or eh == 24 else eh * 60 + em) + (day_offset * 1440)
                all_events.append({'start': st, 'end': et})

    day_start_for_merge = now.replace(hour=0, minute=0, second=0, microsecond=0)
    community_outages = get_community_outages()
    merged = merge_community_outages(all_events, day_start_for_merge, community_outages)
    if community_outages:
        print(f"👥 Накладено активні аварійні інтервали ({len(community_outages)} шт.).")

    print("--- Події в графіку (merged) ---")
    for ev in merged:
        print(f"  - {format_time_display(ev['start'])} -> {format_time_display(ev['end'])}")
    print("--------------------------------")

    grid_state = get_grid_state()
    current_grid_level = grid_state["level"]

    if current_grid_level == 0:
        state_now = load_weather_state()
        latest_mid, latest_ts = get_latest_grid_card_info(grid_state, state_now, now_dt=now)
        card_age_sec = (time.time() - latest_ts) if latest_ts > 0 else GRID_CARD_MAX_AGE_SEC
        if latest_mid == 0 or card_age_sec >= GRID_CARD_MAX_AGE_SEC:
            print(f"♻️ Аварійній картці вже {int(card_age_sec // 3600)} год — замінюю її новою перед автовидаленням каналу (24 год).")
            send_daily_schedule_summary(now, merged, force_refresh=True, replace_msg_id=latest_mid)
        else:
            print("❄️ Аварійний режим (0%) — усі розсилки заморожено (картка, нагадування, література, погода), щоб аварійна картка залишалась останньою.")
        return

    if 0 <= now_h < 8:
        send_daily_schedule_summary(now, merged)

    gav_status = get_gav_status()
    sent = False
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for i, ev in enumerate(merged):
        if ev['start'] <= now_m_total < ev['end']:
            diff = ev['end'] - now_m_total
            if 0 < diff <= 30:
                ev_cycle_day = get_active_cycle_day_number(day_start + timedelta(minutes=ev['end'])) if BOT_MODE == "cyclic" else None
                send_notif(current_time_str, days_ukr_cap[today_dow], ev['end'], (merged[i+1]['start'] if i+1 < len(merged) else None), diff, "on", merged[i+1:], cycle_day=ev_cycle_day)
                sent = True
                break
            elif 70 < diff <= 90:
                if gav_status["active"]:
                    print("ℹ️ Діють ГАВ — літературне повідомлення перед увімкненням пропущено.")
                    break
                quote = get_literature_tip("on")
                if quote:
                    send_literature_notif(quote, "on", event_time=ev['end'], diff=diff)
                    sent = True
                    break
        elif ev['start'] > now_m_total:
            diff = ev['start'] - now_m_total
            if 0 < diff <= 30:
                ev_cycle_day = get_active_cycle_day_number(day_start + timedelta(minutes=ev['start'])) if BOT_MODE == "cyclic" else None
                send_notif(current_time_str, days_ukr_cap[today_dow], ev['start'], ev['end'], diff, "off", merged[i+1:], cycle_day=ev_cycle_day)
                sent = True
                break
            elif 70 < diff <= 90:
                if gav_status["active"]:
                    print("ℹ️ Діють ГАВ — літературне повідомлення перед вимкненням пропущено.")
                    break
                quote = get_literature_tip("off")
                if quote:
                    send_literature_notif(quote, "off", event_time=ev['start'], diff=diff)
                    sent = True
                    break

    if not sent:
        print("😴 Умов для відправки графіка зараз немає.")

    run_weather_bot(now_h, now_m)

if __name__ == "__main__":
    run_bot()
