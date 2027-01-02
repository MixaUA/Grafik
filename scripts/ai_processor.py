import os
import json
import requests
import re
import time
import random
import hashlib
import difflib
import html as html_lib
from google import genai
from google.genai import types
from bs4 import BeautifulSoup, NavigableString, Tag
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# Конфігурація моделі та часового поясу
MODEL_NAME = 'gemini-2.5-flash' 
GAV_TTL_SECONDS = 24 * 3600
MAX_NEWS_HISTORY = 20
NEWS_SIMILARITY_THRESHOLD = 0.80
COMMUNITY_OUTAGE_MODE = "admin_only"  # "admin_only" | пізніше "subscribers" (2 підтвердження)
COMMUNITY_CONSENSUS_THRESHOLD = 2
COMMUNITY_TOLERANCE_MIN = 30
GRID_DEFAULT_LEVEL = 66
GRID_VOTE_THRESHOLD = 10  # різниця між реакціями (👻 - ⚡ >= 10 або ⚡ - 👻 >= 10)
GHOST_ACK_COOLDOWN_SEC = 6 * 3600  # пауза між повторними 0%-картками за реакціями 👻
REACTION_ON = "⚡"
REACTION_OFF = "👻"
SITE_PLAIN_URL = "https://mixaua.github.io/Grafik"
SITE_DISPLAY = "mixaua.github.io/Grafik"
kyiv_tz = ZoneInfo("Europe/Kiev")
client = genai.Client(api_key=os.getenv('GEMINI_API_KEY'))

def get_ua_date(date_str):
    """Перетворює дату DD.MM.YYYY у формат '9 лютого'"""
    months = {"01":"січня","02":"лютого","03":"березня","04":"квітня","05":"травня","06":"червня","07":"липня","08":"серпня","09":"вересня","10":"жовтня","11":"листопада","12":"грудня"}
    try:
        day, month, _ = date_str.split('.')
        return f"{int(day)} {months.get(month, month)}"
    except: return date_str

def check_text_keywords(text):
    """Перевіряє важливі новини енергетики: термінові/зміни графіків, потім відсіює рутинні ГПВ, потім загальні новини"""
    if not text:
        return False
    text_lower = text.lower()

    # 1. Термінові повідомлення та зміни графіків (пропускаємо, навіть якщо є слова "гпв"/"графік"/"черги")
    urgent_patterns = [
        r"аварійн\w*\s+відключ",
        r"аварійн\w*\s+знеструмл",
        r"графік\w*\s+аварійн",
        r"\bгав\b",
        r"\bсгав\b",
        r"\bгоп\b",
        r"екстрен\w*\s+відключ",
        r"змін(?:а|и|или|ено|ився|ились|илися|юється|юються)\s+(?:у\s+|в\s+)?(?:графік|гпв)",
        r"(?:графік\w*|гпв)\s+змін(?:ено|ився|ились|илися)",
        r"онов(?:или|лено)\s+(?:графік|гпв)",
        r"скас(?:ували|овано)\s+.{0,25}(?:графік|гпв)",
        r"(?:графік\w*|гпв).{0,40}скасов",
        r"не\s+діятим\w*\s+(?:графік|гпв)",
        r"пошкодж\w*\s+енерг",
        r"відсутн\w*\s+електропостач",
        r"відсутн\w*\s+світл",
        r"знеструмл",
        r"обстріл.*(?:світл|енерг|підстанц|мереж|електро)",
        r"(?:світл|енерг|підстанц|мереж|електро).*обстріл",
    ]
    if any(re.search(p, text_lower, re.DOTALL) for p in urgent_patterns):
        return True

    # 2. Рутинні дописи з графіками ігноруємо тут — вони йдуть в Блок 2
    if any(g_word in text_lower for g_word in ["гпв", "графік", "черги"]):
        return False

    # 3. Загальні оперативні новини енергетики
    general_patterns = [
        r"сумиобленерго",
        r"обленерго",
        r"укренерго",
        r"робот\w*\s+(?:на\s+)?електромереж",
        r"віднов(?:и|л|ю)\w*\s+електропостач",
        r"віднов(?:и|л|ю)\w*\s+світл",
    ]
    return any(re.search(p, text_lower) for p in general_patterns)

def extract_post_id(msg_url):
    """Витягує числовий ID допису з URL виду https://t.me/suspilnesumy/50106."""
    if not msg_url:
        return None
    m = re.search(r'/(\d+)(?:\?.*)?$', str(msg_url))
    return int(m.group(1)) if m else None

def normalize_news_text(text):
    """Нормалізує текст новини для антидублювання (прибирає лінки, підписи, пунктуацію)."""
    if not text:
        return ""
    s = text.lower()
    s = re.sub(r'https?://\S+', ' ', s)
    s = re.sub(r'джерело:\s*(?:суспільне\s+суми|нек\s+«?укренерго»?)', ' ', s)
    s = re.sub(r'підписуйтесь\s+на\s+\S+', ' ', s)
    s = re.sub(r'[^\w\s]', ' ', s, flags=re.UNICODE)
    s = re.sub(r'\s+', ' ', s).strip()
    return s

def news_fingerprint(norm_text):
    return hashlib.sha1(norm_text.encode('utf-8')).hexdigest()[:16]

def is_duplicate_news(text, history, post_id=None, source="suspilne"):
    """Перевіряє, чи схожа новина вже надсилалась раніше (за джерелом+ID, хешем, схожістю або включенням цитати)."""
    norm = normalize_news_text(text)
    if not norm:
        return True
    fp = news_fingerprint(norm)
    now_ts = time.time()
    for item in history or []:
        item_src = item.get("src", "suspilne")
        if post_id is not None and item_src == source and item.get("id") == post_id:
            return True
        if item.get("ts") and (now_ts - item["ts"]) > 7 * 86400:
            continue
        if item.get("fp") == fp:
            return True
        prev = item.get("text", "")
        if not prev:
            continue
        if len(norm) >= 25 and len(prev) >= 25:
            if difflib.SequenceMatcher(None, norm[:400], prev[:400]).ratio() >= NEWS_SIMILARITY_THRESHOLD:
                return True
        shorter, longer = (norm, prev) if len(norm) <= len(prev) else (prev, norm)
        if len(shorter) >= 60 and shorter in longer:
            return True
    return False

def record_sent_news(db, text, post_id=None, source="suspilne"):
    """Зберігає нормалізований відбиток надісланої новини в історію (до MAX_NEWS_HISTORY записів)."""
    norm = normalize_news_text(text)
    if not norm:
        return
    history = list(db.get("sent_news_history", []))
    history.append({
        "src": source,
        "id": post_id,
        "fp": news_fingerprint(norm),
        "text": norm[:400],
        "ts": int(time.time()),
    })
    db["sent_news_history"] = history[-MAX_NEWS_HISTORY:]

def is_ukrenergo_relevant(text):
    """Фільтрує пости НЕК «Укренерго»: лише Сумщина або загальноукраїнські оперативні сповіщення."""
    if not text:
        return False
    t = text.lower()
    region_patterns = [
        r"сумськ",
        r"сумщин",
        r"\bсумах\b",
        r"сумиобленерго",
        r"по\s+всій\s+україн",
        r"в\s+усіх\s+регіонах",
        r"в\s+усіх\s+областях",
        r"у\s+більшості\s+областей",
    ]
    return any(re.search(p, t) for p in region_patterns) and check_text_keywords(text)

def detect_gav_signal(text):
    """Визначає, чи новина запроваджує ('set') або скасовує ('clear') ГАВ/аварійні обмеження."""
    if not text:
        return None
    t = text.lower()
    clear_patterns = [
        r"скас(?:увал\w*|ован\w*)\s+.{0,35}(?:\bгав\b|\bсгав\b|\bгоп\b|аварійн|екстрен)",
        r"(?:\bгав\b|\bсгав\b|\bгоп\b|аварійн\w*\s+(?:відключ|обмеж|графік)).{0,35}(?:скасов|відмін|заверш)",
        r"відмін(?:ил\w*|ен\w*)\s+.{0,35}(?:\bгав\b|\bсгав\b|\bгоп\b|аварійн|екстрен)",
        r"відбій\s+(?:\bгав\b|\bсгав\b|аварійн)",
        r"повернул\w*\s+(?:до\s+)?гпв",
        r"ді\w*\s+лише\s+гпв",
        r"віднов(?:и|л|ю)\w*\s+(?:електропостач|світл)",
        r"(?:електропостач|світл)\w*.{0,25}віднов(?:и|л|ен)",
    ]
    if any(re.search(p, t, re.DOTALL) for p in clear_patterns):
        return "clear"

    set_patterns = [
        r"\bгав\b",
        r"\bсгав\b",
        r"\bгоп\b",
        r"графік\w*\s+аварійн",
        r"аварійн\w*\s+(?:відключ|знеструмл)",
        r"екстрен\w*\s+(?:відключ|знеструмл)",
        r"спец\w*\s+графік\w*\s+аварійн",
    ]
    if any(re.search(p, t, re.DOTALL) for p in set_patterns):
        return "set"
    return None

def apply_gav_signal(db, signal, kyiv_now, reason="", cleared_by=""):
    """Оновлює прапорець ГАВ у database.json (TTL 24 год або скидання за тригером)."""
    changed = False
    if signal == "set":
        db["gav_active"] = True
        db["gav_active_until"] = int(time.time() + GAV_TTL_SECONDS)
        db["gav_updated_at"] = kyiv_now.strftime("%d.%m %H:%M")
        if reason:
            db["gav_reason"] = re.sub(r'\s+', ' ', reason).strip()[:160]
        changed = True
        print("🚨 Піднято прапорець ГАВ (TTL 24 год).")
    elif signal == "clear":
        if db.get("gav_active") or db.get("gav_active_until"):
            changed = True
        db.pop("gav_active", None)
        db.pop("gav_active_until", None)
        db.pop("gav_reason", None)
        db["gav_cleared_at"] = kyiv_now.strftime("%d.%m %H:%M")
        if cleared_by:
            db["gav_cleared_by"] = cleared_by
        print("✅ Прапорець ГАВ скинуто.")
    return changed

def _render_tg_html_node(node):
    """Конвертує HTML-вузол з t.me/s/ у чистий Telegram HTML без розривів після емодзі та inline-тегів."""
    if isinstance(node, NavigableString):
        return html_lib.escape(str(node), quote=False)
    if not isinstance(node, Tag):
        return ""

    name = (node.name or "").lower()
    if name == "br":
        return "\n"

    classes = node.get("class") or []
    if "emoji" in classes or name == "tg-emoji":
        return html_lib.escape(node.get_text(separator=""), quote=False)

    inner = "".join(_render_tg_html_node(child) for child in node.children)
    if name in ("b", "strong"):
        return f"<b>{inner}</b>" if inner.strip() else inner
    if name in ("i", "em"):
        return f"<i>{inner}</i>" if inner.strip() else inner
    if name in ("u", "ins"):
        return f"<u>{inner}</u>" if inner.strip() else inner
    if name in ("s", "del"):
        return f"<s>{inner}</s>" if inner.strip() else inner
    if name == "code":
        return f"<code>{inner}</code>" if inner.strip() else inner
    if name == "pre":
        return f"<pre>{inner}</pre>" if inner.strip() else inner
    # Для <a>, <span>, <div> тощо просто повертаємо вміст без примусових \n
    return inner

def _cleanup_formatted_text(s):
    """Нормалізує переноси рядків та прибирає зайві пробіли по краях рядків, зберігаючи абзаци."""
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r'[ \t]+\n', '\n', s)
    s = re.sub(r'\n[ \t]+', '\n', s)
    s = re.sub(r'\n{3,}', '\n\n', s)
    return s.strip()

def extract_data_from_msg(msg):
    """Витягує власний текст (без reply-цитат), чистий Telegram HTML, URL фото та URL повідомлення. Відео — ігнорує."""
    raw_text_area = None
    for candidate in msg.find_all('div', class_='tgme_widget_message_text'):
        if candidate.find_parent(class_='tgme_widget_message_reply') is None:
            raw_text_area = candidate
            break

    photo_wrap = None
    for candidate in msg.find_all('a', class_='tgme_widget_message_photo_wrap'):
        if candidate.find_parent(class_='tgme_widget_message_reply') is None:
            photo_wrap = candidate
            break

    link_area = msg.find('a', class_='tgme_widget_message_date')
    
    # ПЕРЕВІРКА НА ВІДЕО: якщо всередині повідомлення є відео, медіа не чіпаємо
    is_video = msg.find('video') is not None or msg.find('div', class_='tgme_widget_message_video_wrap') is not None
    
    msg_url = link_area.get('href') if link_area else None
    text = ""
    html_text = ""
    if raw_text_area is not None:
        # Працюємо з копією HTML-вузла та вирізаємо цитати/відповіді на старі дописи
        text_clone = BeautifulSoup(str(raw_text_area), 'html.parser')
        for quoted in text_clone.select('.tgme_widget_message_reply, blockquote, q'):
            quoted.decompose()
        root_div = text_clone.find('div', class_='tgme_widget_message_text') or text_clone
        html_text = _cleanup_formatted_text(_render_tg_html_node(root_div))
        # Чистий текст для ключових слів, дедуплікації та fallback (без розриву емодзі!)
        for br in root_div.find_all('br'):
            br.replace_with('\n')
        text = _cleanup_formatted_text(root_div.get_text(separator=''))
    img_url = None

    # Завантажуємо картинку тільки якщо це не відео
    if photo_wrap and not is_video:
        style = photo_wrap.get('style', '')
        match = re.search(r'url\(["\']?(.*?)["\']?\)', style)
        if match:
            img_url = match.group(1)
            if img_url.startswith('//'): img_url = 'https:' + img_url

    return {
        "url": img_url,
        "text": text,
        "html_text": html_text,
        "msg_url": msg_url,
        "post_id": extract_post_id(msg_url),
    }

def get_latest_messages(channel_url="https://t.me/s/suspilnesumy"):
    """Збирає останні повідомлення з Telegram-каналу для аналізу новин та графіків"""
    headers = {'User-Agent': 'Mozilla/5.0'}
    try:
        response = requests.get(channel_url, headers=headers, timeout=20)
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # Шукаємо всі повідомлення в стрічці
        messages = soup.find_all('div', class_='tgme_widget_message_wrap')
        extracted_msgs = []
        for msg in messages:
            if 'tgme_widget_message_user_not_supported' in msg.get('class', []):
                continue
            data = extract_data_from_msg(msg)
            if data and (data["text"] or data["url"]):
                extracted_msgs.append(data)
        return extracted_msgs
    except Exception: return []

NEWS_INTROS = [
    "Бігав мережею і знайшов для вас свіже оновлення:",
    "Пробігав повз офіційні канали — тримайте важливу інформацію:",
    "Зазирнув у стрічку новин, а там нове повідомлення по світлу:",
    "Перевірив офіційні джерела — ось що важливо знати зараз:",
    "Щойно натрапив на свіжу новину про енергетику. Ділюся з вами:",
    "Трохи помоніторив мережу, щоб ви не пропустили головного:",
    "Ваш бот на зв'язку — приніс свіже повідомлення з офіційних каналів:",
    "Швидко переглянув новини — з'явилася актуальна інформація:",
    "Забіг перевірити, як справи зі світлом, і знайшов ось це:",
    "Тримайте коротке оновлення, яке щойно з'явилося в мережі:",
]

GAV_REMINDER_HTML = (
    "⚠️ <b>Нагадування на час ГАВ</b>\n\n"
    "Бот показує <b>базовий циклічний графік</b>. Під час аварійних відключень енергетики можуть додавати "
    "позапланові «дірки» через перевантаження або ліміти — і про них ніде не попереджають заздалегідь.\n\n"
    "Графік тут для орієнтиру, не як гарантія. Точних причин і часу відновлення під час ГАВ не знає ніхто, "
    "окрім диспетчера обленерго. Дякую за розуміння 🙏"
)
GAV_REMINDER_PLAIN = (
    "⚠️ Нагадування на час ГАВ\n\n"
    "Бот показує базовий циклічний графік. Під час аварійних відключень енергетики можуть додавати "
    "позапланові «дірки» через перевантаження або ліміти — і про них ніде не попереджають заздалегідь.\n\n"
    "Графік тут для орієнтиру, не як гарантія. Точних причин і часу відновлення під час ГАВ не знає ніхто, "
    "окрім диспетчера обленерго. Дякую за розуміння 🙏"
)

def send_gav_reminder():
    """Відправляє окреме коротке нагадування про роботу графіка при активації ГАВ."""
    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id:
        print("⚠️ Не знайдено TELEGRAM_TOKEN або TELEGRAM_CHAT_ID в оточенні.")
        return False

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        payload = {'chat_id': chat_id, 'text': GAV_REMINDER_HTML, 'parse_mode': 'HTML'}
        response = requests.post(url, json=payload, timeout=15)
        if response.ok:
            print("📢 Окреме нагадування на час ГАВ надіслано.")
            return True
        print(f"⚠️ Telegram помилка нагадування ГАВ (HTML): {response.status_code} — пробую plain text")
        payload = {'chat_id': chat_id, 'text': GAV_REMINDER_PLAIN}
        response = requests.post(url, json=payload, timeout=15)
        if response.ok:
            print("📢 Окреме нагадування на час ГАВ надіслано (plain text).")
            return True
        print(f"⚠️ Telegram помилка відправки нагадування ГАВ: {response.status_code} — {response.text}")
        return False
    except Exception as e:
        print(f"❌ Помилка під час відправки нагадування ГАВ: {e}")
        return False

def send_to_telegram(text, img_url=None, source_label="Суспільне Суми", html_text=None):
    """Відправляє текстову новину або новину з фото в телеграм канал (зі збереженням HTML-розмітки і plain-фолбеком)."""
    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id:
        print("⚠️ Не знайдено TELEGRAM_TOKEN або TELEGRAM_CHAT_ID в оточенні.")
        return False

    # Дружнє вступне повідомлення від бота + обов'язкове джерело (без посилання)
    intro = random.choice(NEWS_INTROS)
    prefix_plain = f"🤖 {intro}\n\n"
    prefix_html = f"<i>🤖 {html_lib.escape(intro, quote=False)}</i>\n\n"
    suffix_plain = f"\n\nДжерело: {source_label}"
    suffix_html = f"\n\nДжерело: {html_lib.escape(source_label, quote=False)}"
    full_plain = f"{prefix_plain}{text}{suffix_plain}"
    use_html = bool(html_text)
    full_html = f"{prefix_html}{html_text}{suffix_html}" if use_html else ""

    try:
        # Telegram обмежує caption до фото 1024 символами — довгі пости шлемо текстом
        if img_url and len(full_plain) <= 1024:
            img_resp = requests.get(img_url, timeout=15)
            if img_resp.ok:
                url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
                if use_html and len(full_html) <= 1024:
                    payload = {'chat_id': chat_id, 'caption': full_html, 'parse_mode': 'HTML'}
                    files = {'photo': ('image.jpg', img_resp.content, 'image/jpeg')}
                    response = requests.post(url, data=payload, files=files, timeout=20)
                    if response.ok:
                        return True
                    print(f"⚠️ Telegram помилка sendPhoto (HTML): {response.status_code} — пробую plain text")
                payload = {'chat_id': chat_id, 'caption': full_plain}
                files = {'photo': ('image.jpg', img_resp.content, 'image/jpeg')}
                response = requests.post(url, data=payload, files=files, timeout=20)
                if response.ok:
                    return True
                print(f"⚠️ Telegram помилка sendPhoto: {response.status_code} — {response.text}")
                # Резервна спроба текстом, якщо фото не пройшло
            else:
                print(f"⚠️ Не вдалося завантажити фото ({img_resp.status_code}), надсилаю текстом.")

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        if use_html and len(full_html) <= 4096:
            payload = {'chat_id': chat_id, 'text': full_html, 'parse_mode': 'HTML'}
            response = requests.post(url, json=payload, timeout=15)
            if response.ok:
                return True
            print(f"⚠️ Telegram помилка sendMessage (HTML): {response.status_code} — пробую plain text")

        if len(full_plain) > 4096:
            max_body = 4096 - len(prefix_plain) - len(suffix_plain) - 3
            full_plain = f"{prefix_plain}{text[:max_body]}...{suffix_plain}"

        payload = {'chat_id': chat_id, 'text': full_plain}
        response = requests.post(url, json=payload, timeout=15)

        if not response.ok:
            print(f"⚠️ Telegram помилка відправки новини: {response.status_code} — {response.text}")
            return False
        return True
    except Exception as e:
        print(f"❌ Помилка під час відправки в Telegram: {e}")
        return False

# ============================================================
# НАРОДНИЙ ГРАФІК — ВВІД АВАРІЙНИХ ІНТЕРВАЛІВ (ЗАРАЗ: ADMIN-ONLY)
# ============================================================
ADMIN_TEMPLATE_HINT = (
    "🔢 Вводьте лише числа (хвилини округлюються вниз до години):\n"
    "• 06381138 → 06:00–11:00\n"
    "• 0638 1138 → 06:00–11:00\n"
    "• 06:38-11:38 → 06:00–11:00\n"
    "• 6 11 → 06:00–11:00\n"
    "• 0 → аварійний режим (0%, графік на паузі)\n"
    "• 66 → відновити базовий графік (66%, 48/24)\n"
    "• відбій → очистити ручні аварійні вікна"
)

def parse_outage_input(text):
    """Парсить числовий шаблон інтервалу. Повертає ('set', (sh, sm, eh, em)), ('clear', None) або (None, None)."""
    if not text:
        return (None, None)
    s = str(text).strip().lower()
    if s in ("відбій", "скасувати", "очистити", "/clear", "clear", "reset"):
        return ("clear", None)

    sh = sm = eh = em = None
    m = re.fullmatch(r'(\d{2})(\d{2})(\d{2})(\d{2})', s)
    if m:
        sh, sm, eh, em = map(int, m.groups())
    else:
        m = re.fullmatch(r'(\d{2})(\d{2})\s*[-–—/\s]\s*(\d{2})(\d{2})', s)
        if m:
            sh, sm, eh, em = map(int, m.groups())
        else:
            m = re.fullmatch(r'(\d{1,2})[:.](\d{2})\s*[-–—/\s]\s*(\d{1,2})[:.](\d{2})', s)
            if m:
                sh, sm, eh, em = map(int, m.groups())
            else:
                m = re.fullmatch(r'(\d{1,2})\s*[-–—/\s]\s*(\d{1,2})', s)
                if m:
                    sh, sm, eh, em = int(m.group(1)), 0, int(m.group(2)), 0

    if sh is None:
        return (None, None)
    if not (0 <= sh <= 23 and 0 <= sm <= 59):
        return (None, None)
    if not ((0 <= eh <= 23 and 0 <= em <= 59) or (eh == 24 and em == 0)):
        return (None, None)

    # Округлюємо початок і кінець вниз до цілої години (прибираємо хвилини інерції запису в кабінеті)
    sm = 0
    em = 0

    start_m = sh * 60 + sm
    end_m = 1440 if eh == 24 else (eh * 60 + em)
    if end_m == start_m:
        return (None, None)
    if end_m < start_m:
        end_m += 1440
    dur = end_m - start_m
    if dur < 60 or dur >= 1440:
        return (None, None)
    return ("set", (sh, sm, 0 if eh == 24 else eh, em))

def intervals_match(a_start_ts, a_end_ts, b_start_ts, b_end_ts, tolerance_min=COMMUNITY_TOLERANCE_MIN):
    """Перевіряє збіг двох аварійних інтервалів із допуском ±tolerance_min хв (для режиму 3 підписників)."""
    tol = tolerance_min * 60
    return abs(a_start_ts - b_start_ts) <= tol and abs(a_end_ts - b_end_ts) <= tol

def _build_outage_timestamps(kyiv_now, sh, sm, eh, em):
    """Перетворює (sh, sm, eh, em) у UTC timestamp лише для сьогодні (або з явним переходом через північ)."""
    day_base = kyiv_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_dt = day_base + timedelta(hours=sh, minutes=sm)
    end_dt = day_base + timedelta(hours=eh, minutes=em)
    if end_dt <= start_dt:
        end_dt += timedelta(days=1)
    return start_dt, end_dt

def _send_dm_reply(bot_token, chat_id, text):
    try:
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={'chat_id': chat_id, 'text': text},
            timeout=15,
        )
    except Exception as e:
        print(f"⚠️ Не вдалося відповісти у приват: {e}")

def is_telegram_admin(user_id, bot_token, chat_id):
    """Перевіряє адміна: спочатку ADMIN_USER_ID (якщо заданий), інакше creator каналу через getChatMember."""
    if user_id is None:
        return False
    admin_env = os.environ.get("ADMIN_USER_ID", "").strip()
    if admin_env:
        allowed = {x.strip() for x in admin_env.split(",") if x.strip()}
        return str(user_id) in allowed
    try:
        resp = requests.get(
            f"https://api.telegram.org/bot{bot_token}/getChatMember",
            params={'chat_id': chat_id, 'user_id': user_id},
            timeout=15,
        )
        if not resp.ok:
            print(f"⚠️ getChatMember повернув {resp.status_code}: {resp.text}")
            return False
        data = resp.json()
        status = (data.get("result") or {}).get("status", "")
        return status == "creator"
    except Exception as e:
        print(f"⚠️ Помилка перевірки адміна (getChatMember): {e}")
        return False

def publish_community_card(db, kyiv_now, note_text="", cleared=False):
    """Перегенеровує й публікує картку «Народний графік» у канал (з HTML-фолбеком, якщо Pillow недоступний)."""
    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id:
        return False

    active = db.get("community_outages") or []
    site_plain_url = "https://mixaua.github.io/Grafik"
    site_display = "mixaua.github.io/Grafik"

    try:
        try:
            import notification_bot as nb
        except ImportError:
            from scripts import notification_bot as nb

        now_naive = kyiv_now.replace(tzinfo=None)
        day_start = now_naive.replace(hour=0, minute=0, second=0, microsecond=0)
        all_events = []
        if nb.BOT_MODE == "cyclic":
            substation_name = "Ульянівська підстанція"
            queue_name = f"Черга {nb.CYCLIC_QUEUE}"
            for d_off in range(3):
                t_date = now_naive.date() + timedelta(days=d_off)
                for val in nb.get_cyclic_day_slots(nb.CYCLIC_QUEUE, t_date):
                    s_p, e_p = val.split('-')
                    sh, sm = map(int, s_p.strip().split(':'))
                    eh, em = map(int, e_p.strip().split(':'))
                    st = sh * 60 + sm + d_off * 1440
                    et = (1440 if (eh == 0 and em == 0) or eh == 24 else eh * 60 + em) + d_off * 1440
                    all_events.append({'start': st, 'end': et})
            preview_offsets = (1, 2)
        else:
            substation_name = "Графік погодинних відключень"
            queue_name = "Черга 6.2"
            ua_days = ["понеділок", "вівторок", "середа", "четвер", "п'ятниця", "субота", "неділя"]
            for d_off in range(2):
                d_name = ua_days[(now_naive.weekday() + d_off) % 7]
                for val in db.get('queues', {}).get('6.2', {}).get(d_name, []):
                    s_p, e_p = val.split('-')
                    sh, sm = map(int, s_p.strip().split(':'))
                    eh, em = map(int, e_p.strip().split(':'))
                    st = sh * 60 + sm + d_off * 1440
                    et = (1440 if (eh == 0 and em == 0) or eh == 24 else eh * 60 + em) + d_off * 1440
                    all_events.append({'start': st, 'end': et})
            preview_offsets = (1,)

        merged = nb.merge_community_outages(all_events, day_start, active)
        timeline = nb._build_day_timeline(merged, 0)
        preview_days = [(now_naive + timedelta(days=d_off), nb._build_day_timeline(merged, d_off)) for d_off in preview_offsets]

        if cleared:
            header_title = "ГРАФІК ВІДКЛЮЧЕНЬ"
            badge_text = "Відновлено"
            badge_bg = "#DCF3E5"
            badge_fg = "#117A48"
            clear_intros = [
                "Дякую за сигнал про відбій! Повернув для вас базовий графік 🙂",
                "Аварійні вікна позаду — ось чистий базовий цикл. Дякую, що тримаєте в курсі!",
                "Отримав відбій і прибрав зайві дірки — знову працюємо за базовим графіком.",
                "Дякую за оновлення! Аварійні правки знято, базова картка повернулась.",
            ]
            caption = (
                f"🤖 <i>{html_lib.escape(random.choice(clear_intros), quote=False)}</i>\n\n"
                "✅ <b>Базовий графік відновлено</b> — аварійні вікна знято."
            )
        else:
            header_title = "НАРОДНИЙ ГРАФІК"
            badge_text = "Оновлено"
            badge_bg = "#FEF3C7"
            badge_fg = "#92400E"
            update_intros = [
                "Дякую за уточнені дані! Сформував для вас свіжий «Народний графік», друзі 🙂",
                "Отримав підказку й усе перерахував — тримайте оновлений «Народний графік»!",
                "Спасибі за оперативність! Ось актуальна картина в нашому «Народному графіку».",
                "Дякую, що ділитеся даними! Перемалював картку — тепер усе наочно перед очима.",
                "Прийняв свіжі цифри й оновив «Народний графік» для всієї громади 🙌",
                "Ось так сила спільноти! Зібрав усе докупи й підготував нову картку.",
                "Дякую за сигнал! Швидко підправив розклад і приніс вам оновлену картку.",
                "З новими даними жити легше — ось ваш свіженький «Народний графік», друзі!",
            ]
            ranges_txt = ", ".join(f"{o['start_str']}–{o['end_str']}" for o in active if o.get('start_str') and o.get('end_str'))
            caption = (
                f"🤖 <i>{html_lib.escape(random.choice(update_intros), quote=False)}</i>\n\n"
                f"⚠️ <b>Народний графік оновлено</b> · {html_lib.escape(ranges_txt, quote=False)}"
            )

        raw_gs = db.get("grid_state") if isinstance(db.get("grid_state"), dict) else {}
        grid_level = raw_gs.get("level", GRID_DEFAULT_LEVEL)
        img_bytes = nb.render_daily_schedule_card(
            now_naive,
            timeline,
            substation_name,
            queue_name,
            site_display,
            preview_days=preview_days,
            header_title=header_title,
            badge_text=badge_text,
            badge_bg=badge_bg,
            badge_fg=badge_fg,
            extra_note=note_text,
            grid_level=grid_level,
        )
        data = {
            'chat_id': chat_id,
            'caption': caption,
            'parse_mode': 'HTML',
            'reply_markup': json.dumps({'inline_keyboard': [[{'text': 'Повний графік ↗', 'url': site_plain_url}]]}),
        }
        resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendPhoto",
            data=data,
            files={'photo': ('schedule.jpg', img_bytes, 'image/jpeg')},
            timeout=20,
        )
        if resp.ok:
            print("🖼️ Картку «Народний графік» опубліковано в каналі.")
            return True
        print(f"⚠️ Помилка sendPhoto «Народний графік»: {resp.status_code} — {resp.text}")
    except Exception as e:
        print(f"⚠️ Не вдалося згенерувати картку «Народний графік»: {e}")

    # Текстовий фолбек
    fallback_text = (
        "✅ <b>Базовий графік відновлено</b>\nАварійні вікна скасовано — діє базовий цикл."
        if cleared
        else f"⚠️ <b>Народний графік оновлено</b>\n{html_lib.escape(note_text, quote=False)}"
    )
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={'chat_id': chat_id, 'text': fallback_text, 'parse_mode': 'HTML'},
            timeout=15,
        )
        return resp.ok
    except Exception as e:
        print(f"❌ Помилка текстового фолбеку «Народний графік»: {e}")
        return False

def _load_nb_module():
    try:
        import notification_bot as nb
        return nb
    except ImportError:
        from scripts import notification_bot as nb
        return nb

def _read_state_card_info(state_path="scripts/state.json"):
    """Читає (grid_card_message_id, grid_card_sent_ts) із scripts/state.json (read-only)."""
    try:
        if not os.path.exists(state_path):
            return 0, 0
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
        mid = st.get("grid_card_message_id", 0)
        ts = st.get("grid_card_sent_ts", 0)
        return (
            int(mid) if isinstance(mid, int) and mid > 0 else 0,
            int(ts) if isinstance(ts, (int, float)) and ts > 0 else 0,
        )
    except Exception:
        return 0, 0

def _compute_grid_slot_info(db, kyiv_now):
    """Обчислює поточний слот, таймлайн і статус планового вимкнення за тими самими правилами, що й notification_bot."""
    nb = _load_nb_module()
    now_naive = kyiv_now.replace(tzinfo=None)
    day_start = now_naive.replace(hour=0, minute=0, second=0, microsecond=0)
    now_m = now_naive.hour * 60 + now_naive.minute
    active = db.get("community_outages") or []
    all_events = []

    if nb.BOT_MODE == "cyclic":
        substation_name = "Ульянівська підстанція"
        queue_name = f"Черга {nb.CYCLIC_QUEUE}"
        for d_off in range(3):
            t_date = now_naive.date() + timedelta(days=d_off)
            for val in nb.get_cyclic_day_slots(nb.CYCLIC_QUEUE, t_date):
                s_p, e_p = val.split('-')
                sh, sm = map(int, s_p.strip().split(':'))
                eh, em = map(int, e_p.strip().split(':'))
                st = sh * 60 + sm + d_off * 1440
                et = (1440 if (eh == 0 and em == 0) or eh == 24 else eh * 60 + em) + d_off * 1440
                all_events.append({'start': st, 'end': et})
        preview_offsets = (1, 2)
    else:
        substation_name = "Графік погодинних відключень"
        queue_name = "Черга 6.2"
        ua_days = ["понеділок", "вівторок", "середа", "четвер", "п'ятниця", "субота", "неділя"]
        for d_off in range(2):
            d_name = ua_days[(now_naive.weekday() + d_off) % 7]
            for val in db.get('queues', {}).get('6.2', {}).get(d_name, []):
                s_p, e_p = val.split('-')
                sh, sm = map(int, s_p.strip().split(':'))
                eh, em = map(int, e_p.strip().split(':'))
                st = sh * 60 + sm + d_off * 1440
                et = (1440 if (eh == 0 and em == 0) or eh == 24 else eh * 60 + em) + d_off * 1440
                all_events.append({'start': st, 'end': et})
        preview_offsets = (1,)

    merged = nb.merge_community_outages(all_events, day_start, active)
    timeline = nb._build_day_timeline(merged, 0)
    preview_days = [(now_naive + timedelta(days=d_off), nb._build_day_timeline(merged, d_off)) for d_off in preview_offsets]

    planned_off = nb.is_planned_off_now(merged, now_m)
    date_part = now_naive.strftime("%Y-%m-%d")
    slot_label = "all"
    for slot in timeline:
        if slot['start'] <= now_m < slot['end']:
            slot_label = f"{slot['start']}-{slot['end']}-{slot['type']}"
            break
    slot_key = f"{date_part}_{slot_label}"

    return {
        "nb": nb,
        "now_naive": now_naive,
        "substation_name": substation_name,
        "queue_name": queue_name,
        "timeline": timeline,
        "preview_days": preview_days,
        "planned_off": planned_off,
        "slot_key": slot_key,
    }

def _ensure_grid_state(db, slot_key):
    """Ініціалізує grid_state та синхронізує active_message_id з найсвіжішою карткою."""
    gs = db.get("grid_state")
    if not isinstance(gs, dict):
        gs = {
            "level": GRID_DEFAULT_LEVEL,
            "source": "default",
            "source_note": "",
            "updated_at": "",
            "slot_key": slot_key,
            "active_message_id": 0,
            "active_message_ts": 0,
            "reactions_on": 0,
            "reactions_off": 0,
        }
        db["grid_state"] = gs
        changed = True
    else:
        changed = False
        if gs.get("slot_key") != slot_key:
            gs["slot_key"] = slot_key
            changed = True
        if gs.get("level") not in (0, 33, 66, 100):
            gs["level"] = GRID_DEFAULT_LEVEL
            changed = True
        for k in ("active_message_id", "active_message_ts", "reactions_on", "reactions_off"):
            if not isinstance(gs.get(k), int):
                gs[k] = 0
                changed = True
        # Прибираємо застарілі поля від кнопок голосування
        for old_k in ("votes_on", "votes_off"):
            if old_k in gs:
                gs.pop(old_k, None)
                changed = True

    state_mid, state_ts = _read_state_card_info()
    if state_mid > gs.get("active_message_id", 0):
        gs["active_message_id"] = state_mid
        gs["active_message_ts"] = state_ts
        gs["reactions_on"] = 0
        gs["reactions_off"] = 0
        changed = True
    return gs, changed

def _extract_reaction_counts(reactions_list):
    """Витягує кількість лише потрібних реакцій (⚡ і 👻), ігноруючи всі інші емоджі."""
    bolt_cnt = 0
    ghost_cnt = 0
    for item in reactions_list or []:
        rtype = item.get("type") or {}
        if rtype.get("type") != "emoji":
            continue
        em = str(rtype.get("emoji") or "")
        cnt = item.get("total_count")
        if not isinstance(cnt, int) or cnt < 0:
            continue
        if em in (REACTION_ON, "⚡️"):
            bolt_cnt += cnt
        elif em == REACTION_OFF:
            ghost_cnt += cnt
    return bolt_cnt, ghost_cnt

def _render_and_publish_grid_card(
    db,
    kyiv_now,
    slot_info,
    intro_text="",
    ghost_ack_count=0,
    replace_msg_id=0,
):
    """Публікує НОВУ картку стану мережі (0% або 66%) із чистими реакціями 0/0, за потреби видаляє стару і повертає message_id."""
    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id:
        return None

    nb = slot_info["nb"]
    gs = db.get("grid_state") or {}
    lvl = nb._normalize_grid_level(gs.get("level", GRID_DEFAULT_LEVEL))
    reply_markup = nb.build_grid_card_reply_markup(SITE_PLAIN_URL)

    date_str = html_lib.escape(nb.format_date_card_ua(slot_info["now_naive"]), quote=False)
    queue_str = html_lib.escape(slot_info["queue_name"], quote=False)
    grid_source = str(gs.get("source") or "").strip().lower()
    grid_source_note = str(gs.get("source_note") or "").strip()
    src_meta = getattr(nb, "GRID_SOURCE_META", {}).get(grid_source)
    src_cap_html = f"\n{html_lib.escape(src_meta['caption'], quote=False)}" if src_meta else ""
    intro_html = f"\n<i>{html_lib.escape(intro_text, quote=False)}</i>" if intro_text else ""

    if lvl == 0:
        img_bytes = nb.render_grid_emergency_card(
            slot_info["now_naive"],
            slot_info["substation_name"],
            slot_info["queue_name"],
            SITE_DISPLAY,
            grid_level=0,
            source_note=grid_source_note,
            grid_source=grid_source,
            timeline=slot_info["timeline"],
            ghost_ack_count=ghost_ack_count,
        )
        caption = (
            f"🚨 <b>{date_str}</b> · {queue_str} · Аварійний режим{src_cap_html}{intro_html}\n\n"
            f"{REACTION_OFF} ({GRID_VOTE_THRESHOLD}+) — підтвердити, що світла досі немає "
            f"(оновлю картку не частіше ніж раз на 6 год).\n"
            f"{REACTION_ON} ({GRID_VOTE_THRESHOLD}+) — перезапустити графік, коли години знову збігаються з реальністю.\n"
            f"Лише для абонентів: {queue_str}."
        )
    else:
        mode_note = nb.GRID_MODE_NOTES.get(lvl, "")
        note_html = f"\n\n{html_lib.escape(mode_note, quote=False)}" if mode_note else ""
        img_bytes = nb.render_daily_schedule_card(
            slot_info["now_naive"],
            slot_info["timeline"],
            slot_info["substation_name"],
            slot_info["queue_name"],
            SITE_DISPLAY,
            preview_days=slot_info["preview_days"],
            grid_level=lvl,
            grid_source=grid_source,
            grid_source_note=grid_source_note,
        )
        caption = (
            f"📅 <b>{date_str}</b> · {queue_str}{src_cap_html}{intro_html}{note_html}\n\n"
            f"Якщо світло зникло й графік перестав відповідати ситуації — ставте під цією (останньою) карткою {REACTION_OFF} "
            f"(потрібно {GRID_VOTE_THRESHOLD}+ «привидів», щоб перевести в аварійний режим).\n"
            f"Лише для абонентів: {queue_str}. Інші емоджі теж можна ставити."
        )

    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendPhoto",
            data={
                'chat_id': chat_id,
                'caption': caption,
                'parse_mode': 'HTML',
                'reply_markup': json.dumps(reply_markup),
            },
            files={'photo': ('schedule.jpg', img_bytes, 'image/jpeg')},
            timeout=20,
        )
        if resp.ok:
            new_mid = (resp.json().get("result") or {}).get("message_id")
            new_mid_int = int(new_mid) if isinstance(new_mid, int) else None
            print(f"🖼️ Опубліковано нову картку стану мережі ({lvl}%), msg_id={new_mid_int}.")
            if new_mid_int and isinstance(replace_msg_id, int) and replace_msg_id > 0 and replace_msg_id != new_mid_int:
                nb._delete_telegram_message(replace_msg_id)
            return new_mid_int
        print(f"⚠️ sendPhoto картки стану повернув {resp.status_code}: {resp.text}")
    except Exception as e:
        print(f"⚠️ sendPhoto картки стану помилка: {e}")
    return None

def process_community_outage_updates(db, kyiv_now):
    """Єдиний власник getUpdates: обробляє реакції ⚡/👻 під активною карткою та приватні тригери адміна (0 і 66)."""
    changed = False
    now_ts = time.time()

    # Автоочищення прострочених аварійних інтервалів
    prev_outages = db.get("community_outages") or []
    active_outages = [
        o for o in prev_outages
        if isinstance(o.get("end_ts"), (int, float)) and o["end_ts"] > now_ts
    ]
    if len(active_outages) != len(prev_outages):
        db["community_outages"] = active_outages
        changed = True
        print(f"🧹 Очищено прострочені аварійні вікна ({len(prev_outages) - len(active_outages)} шт.).")

    slot_info = None
    try:
        slot_info = _compute_grid_slot_info(db, kyiv_now)
        gs, gs_changed = _ensure_grid_state(db, slot_info["slot_key"])
        if gs_changed:
            changed = True
    except Exception as e:
        print(f"⚠️ Не вдалося обчислити slot_info для grid_state: {e}")
        gs = db.get("grid_state") if isinstance(db.get("grid_state"), dict) else None

    bot_token = os.environ.get('TELEGRAM_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not bot_token or not chat_id:
        return changed

    offset = int(db.get("last_tg_update_id", 0)) + 1
    try:
        resp = requests.get(
            f"https://api.telegram.org/bot{bot_token}/getUpdates",
            params={'offset': offset, 'timeout': 0, 'allowed_updates': json.dumps(['message', 'message_reaction_count'])},
            timeout=12,
        )
        if not resp.ok:
            print(f"⚠️ getUpdates повернув {resp.status_code}")
            return changed
        updates = resp.json().get("result") or []
    except Exception as e:
        print(f"⚠️ Помилка getUpdates: {e}")
        return changed

    max_uid = int(db.get("last_tg_update_id", 0))
    for upd in updates:
        uid = upd.get("update_id")
        if isinstance(uid, int) and uid > max_uid:
            max_uid = uid

        # --- ГІЛКА 1: Реакції під активною карткою (message_reaction_count) ---
        mrc = upd.get("message_reaction_count")
        if isinstance(mrc, dict):
            if slot_info is None or gs is None:
                continue
            mrc_chat_id = str((mrc.get("chat") or {}).get("id") or "")
            mrc_msg_id = mrc.get("message_id")
            if mrc_chat_id and str(chat_id).lstrip("-").isdigit() and mrc_chat_id != str(chat_id):
                continue
            active_mid = int(gs.get("active_message_id") or 0)
            # Реакції під старими картками повністю ігноруються
            if not isinstance(mrc_msg_id, int) or active_mid == 0 or mrc_msg_id != active_mid:
                continue

            bolt_cnt, ghost_cnt = _extract_reaction_counts(mrc.get("reactions"))
            if gs.get("reactions_on") != bolt_cnt or gs.get("reactions_off") != ghost_cnt:
                gs["reactions_on"] = bolt_cnt
                gs["reactions_off"] = ghost_cnt
                changed = True

            cur_level = gs.get("level", GRID_DEFAULT_LEVEL)
            time_hm = kyiv_now.strftime("%H:%M")

            if cur_level != 0 and (ghost_cnt - bolt_cnt) >= GRID_VOTE_THRESHOLD:
                gs["level"] = 0
                gs["source"] = "subscribers"
                gs["source_note"] = (
                    f"Дякую за ваші реакції! Я їх врахував (привидів: {ghost_cnt}, блискавок: {bolt_cnt} о {time_hm})"
                )
                gs["updated_at"] = kyiv_now.strftime("%d.%m %H:%M")
                gs["reactions_on"] = 0
                gs["reactions_off"] = 0
                gs["last_ghost_ack_ts"] = 0
                intro_0 = (
                    f"Дякую за ваші реакції під попередньою карткою ({REACTION_OFF}: {ghost_cnt}, {REACTION_ON}: {bolt_cnt})! "
                    "Я прибрав стару й перемкнув канал в аварійний режим, щоб не вводити вас в оману. "
                    "Знову чекаю на вашу активність під цією карткою!"
                )
                new_mid = _render_and_publish_grid_card(
                    db, kyiv_now, slot_info, intro_text=intro_0, replace_msg_id=active_mid
                )
                if new_mid:
                    gs["active_message_id"] = new_mid
                    gs["active_message_ts"] = int(time.time())
                changed = True
                print(f"🚨 Перехід 66% → 0% за різницею реакцій (👻 {ghost_cnt} - ⚡ {bolt_cnt} = {ghost_cnt - bolt_cnt}).")
            elif cur_level == 0 and (bolt_cnt - ghost_cnt) >= GRID_VOTE_THRESHOLD:
                gs["level"] = GRID_DEFAULT_LEVEL
                gs["source"] = "subscribers"
                gs["source_note"] = (
                    f"Дякую за ваші реакції! Відновлено (блискавок: {bolt_cnt}, привидів: {ghost_cnt} о {time_hm})"
                )
                gs["updated_at"] = kyiv_now.strftime("%d.%m %H:%M")
                gs["reactions_on"] = 0
                gs["reactions_off"] = 0
                gs["last_ghost_ack_ts"] = 0
                intro_66 = random.choice([
                    "Дякую за ваші реакції! Радий, що світло знову за графіком — я вже повернув актуальну картку.",
                    "Отримав ваші «блискавки» й оновив графік! Дякую, що допомагаєте тримати всіх у курсі.",
                    "Спасибі за добрі новини! Я врахував ваші сигнали й повернув робочий цикл 48/24.",
                ])
                new_mid = _render_and_publish_grid_card(
                    db, kyiv_now, slot_info, intro_text=intro_66, replace_msg_id=active_mid
                )
                if new_mid:
                    gs["active_message_id"] = new_mid
                    gs["active_message_ts"] = int(time.time())
                changed = True
                print(f"✅ Відновлення 0% → 66% за різницею реакцій (⚡ {bolt_cnt} - 👻 {ghost_cnt} = {bolt_cnt - ghost_cnt}).")
            elif cur_level == 0 and (ghost_cnt - bolt_cnt) >= GRID_VOTE_THRESHOLD:
                last_ack_ts = float(gs.get("last_ghost_ack_ts") or 0)
                if (now_ts - last_ack_ts) >= GHOST_ACK_COOLDOWN_SEC:
                    gs["source"] = "subscribers"
                    gs["source_note"] = (
                        f"Підтверджено реакціями о {time_hm} (привидів: {ghost_cnt}, блискавок: {bolt_cnt})"
                    )
                    gs["updated_at"] = kyiv_now.strftime("%d.%m %H:%M")
                    gs["reactions_on"] = 0
                    gs["reactions_off"] = 0
                    gs["last_ghost_ack_ts"] = int(now_ts)
                    intro_ack = (
                        f"Дякую за ваші реакції під попередньою карткою ({REACTION_OFF}: {ghost_cnt}, {REACTION_ON}: {bolt_cnt})! "
                        "Я прибрав стару й виставив свіжу, щоб ніхто не плутався, тому попередні реакції обнулилися. "
                        "Знову чекаю на вашу активність під цією карткою!"
                    )
                    new_mid = _render_and_publish_grid_card(
                        db, kyiv_now, slot_info,
                        intro_text=intro_ack,
                        ghost_ack_count=ghost_cnt,
                        replace_msg_id=active_mid,
                    )
                    if new_mid:
                        gs["active_message_id"] = new_mid
                        gs["active_message_ts"] = int(time.time())
                    changed = True
                    print(f"👻 Підтвердження аварії 0% → 0% (👻 {ghost_cnt} - ⚡ {bolt_cnt} = {ghost_cnt - bolt_cnt}).")
                else:
                    left_min = int((GHOST_ACK_COOLDOWN_SEC - (now_ts - last_ack_ts)) // 60)
                    print(f"ℹ️ 0% підтверджено 👻 ({ghost_cnt}), але діє пауза 6 год (лишилось ~{left_min} хв).")
            continue

        # --- ГІЛКА 2: Приватні повідомлення адміна (message) ---
        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            continue
        user_id = (msg.get("from") or {}).get("id")
        dm_chat_id = chat.get("id")
        text = (msg.get("text") or "").strip()
        if not dm_chat_id or not text:
            continue

        is_admin = is_telegram_admin(user_id, bot_token, chat_id)
        if COMMUNITY_OUTAGE_MODE == "admin_only" and not is_admin:
            _send_dm_reply(bot_token, dm_chat_id, "ℹ️ Ця функція зараз тестується лише адміністратором.")
            continue

        # Тригери адміна для батарейки мережі: лише "0" та "66"
        if text in ("0", "66") and is_admin and slot_info is not None and gs is not None:
            new_lvl = int(text)
            prev_mid = int(gs.get("active_message_id") or 0)
            prev_on = int(gs.get("reactions_on", 0) or 0)
            prev_off = int(gs.get("reactions_off", 0) or 0)
            gs["level"] = new_lvl
            gs["source"] = "admin"
            gs["source_note"] = (
                f"Оновлено за сигналом адміністратора о {kyiv_now.strftime('%H:%M')}"
                if new_lvl == 0
                else f"Відновлено за сигналом адміністратора о {kyiv_now.strftime('%H:%M')}"
            )
            gs["updated_at"] = kyiv_now.strftime("%d.%m %H:%M")
            gs["reactions_on"] = 0
            gs["reactions_off"] = 0
            gs["last_ghost_ack_ts"] = 0
            if new_lvl == 0 and (prev_on > 0 or prev_off > 0):
                admin_intro = (
                    f"Дякую за ваші реакції під попередньою карткою ({REACTION_OFF}: {prev_off}, {REACTION_ON}: {prev_on})! "
                    "Я прибрав стару й виставив свіжу, щоб ніхто не плутався, тому попередні реакції обнулилися. "
                    "Знову чекаю на вашу активність під цією карткою!"
                )
            else:
                admin_intro = (
                    "Отримав оновлення від адміністратора — ставлю графік на паузу й чекаю на ваші реакції."
                    if new_lvl == 0
                    else "Отримав відбій від адміністратора — повертаю актуальний графік 48/24!"
                )
            new_mid = _render_and_publish_grid_card(
                db, kyiv_now, slot_info, intro_text=admin_intro, replace_msg_id=prev_mid
            )
            if new_mid:
                gs["active_message_id"] = new_mid
                gs["active_message_ts"] = int(time.time())
            changed = True
            label = "аварійний (0%)" if new_lvl == 0 else "стандартний графік (66%, 48/24)"
            _send_dm_reply(bot_token, dm_chat_id, f"✅ Перемкнено на режим {label}. Нову картку опубліковано в каналі.")
            continue

        action, parsed = parse_outage_input(text)
        if action is None:
            _send_dm_reply(bot_token, dm_chat_id, ADMIN_TEMPLATE_HINT)
            continue

        if action == "clear":
            if active_outages:
                active_outages = []
                db["community_outages"] = []
                changed = True
                publish_community_card(db, kyiv_now, note_text="Аварійні вікна скасовано — діє базовий цикл", cleared=True)
                _send_dm_reply(bot_token, dm_chat_id, "✅ Аварійні інтервали очищено. Базовий графік повернуто в канал!")
            else:
                _send_dm_reply(bot_token, dm_chat_id, "ℹ️ Активних аварійних вікон і так немає — діє базовий графік.")
            continue

        sh, sm, eh, em = parsed
        start_dt, end_dt = _build_outage_timestamps(kyiv_now, sh, sm, eh, em)
        start_str = start_dt.strftime("%H:%M")
        end_str = end_dt.strftime("%H:%M")
        if end_dt <= kyiv_now:
            _send_dm_reply(
                bot_token,
                dm_chat_id,
                f"⚠️ Діапазон {start_str}–{end_str} сьогодні вже минув.\nВведіть актуальний час на сьогодні або перехід через північ (наприклад, 22000200).",
            )
            continue
        s_ts, e_ts = int(start_dt.timestamp()), int(end_dt.timestamp())
        date_str = start_dt.strftime("%d.%m")

        new_entry = {
            "start_ts": s_ts,
            "end_ts": e_ts,
            "start_str": start_str,
            "end_str": end_str,
            "date_str": date_str,
            "source": "admin" if is_admin else "community",
            "reports": 1,
            "created_at": kyiv_now.strftime("%d.%m %H:%M"),
        }
        # Кожен новий ввід повністю замінює попереднє активне аварійне вікно
        active_outages = [new_entry]
        db["community_outages"] = active_outages
        changed = True

        ranges_txt = ", ".join(f"{o['start_str']}–{o['end_str']}" for o in active_outages)
        note_text = f"Аварійне відключення: {ranges_txt}"
        publish_community_card(db, kyiv_now, note_text=note_text, cleared=False)
        _send_dm_reply(
            bot_token,
            dm_chat_id,
            f"✅ Прийнято: {start_str}–{end_str} ({date_str}).\nКартку «Народний графік» опубліковано в каналі!\nДля відбою надішліть 0.",
        )

    if max_uid > int(db.get("last_tg_update_id", 0)):
        db["last_tg_update_id"] = max_uid
        changed = True
    return changed

def main():
    db_path = 'database.json'
    kyiv_now = datetime.now(kyiv_tz)
    ua_days = ["понеділок", "вівторок", "середа", "четвер", "п'ятниця", "субота", "неділя"]
    
    today_name = ua_days[kyiv_now.weekday()]
    tomorrow_name = ua_days[(kyiv_now + timedelta(days=1)).weekday()]

    db = {}
    if os.path.exists(db_path):
        with open(db_path, 'r', encoding='utf-8') as f:
            try: db = json.load(f)
            except: db = {}

    all_msgs = get_latest_messages("https://t.me/s/suspilnesumy")

    # Автоочищення простроченого прапорця ГАВ (TTL 24 год)
    gav_until = db.get("gav_active_until")
    if gav_until and time.time() >= gav_until:
        if apply_gav_signal(db, "clear", kyiv_now, cleared_by="ttl_expired"):
            with open(db_path, 'w', encoding='utf-8') as f:
                json.dump(db, f, ensure_ascii=False, indent=2)

    # ============================================================
    # БЛОК 1.8 (виконується першим): РЕАКЦІЇ ⚡/👻 ТА ТРИГЕРИ АДМІНА (0 / 66)
    # ============================================================
    if process_community_outage_updates(db, kyiv_now):
        with open(db_path, 'w', encoding='utf-8') as f:
            json.dump(db, f, ensure_ascii=False, indent=2)

    is_emergency_freeze = (
        isinstance(db.get("grid_state"), dict)
        and int(db["grid_state"].get("level", GRID_DEFAULT_LEVEL)) == 0
    )

    sent_history = db.get("sent_news_history", [])

    # ============================================================
    # БЛОК 1: ОПЕРАТИВНІ НОВИНИ — СУСПІЛЬНЕ СУМИ
    # ============================================================
    if all_msgs:
        if is_emergency_freeze:
            latest_sp_url = next((m["msg_url"] for m in reversed(all_msgs) if m.get("msg_url")), None)
            if latest_sp_url and db.get("last_processed_news_url") != latest_sp_url:
                db["last_processed_news_url"] = latest_sp_url
                with open(db_path, 'w', encoding='utf-8') as f:
                    json.dump(db, f, ensure_ascii=False, indent=2)
            print("❄️ Аварійний режим (0%) — пересилання новин Суспільне Суми заморожено.")
        else:
            last_news_url = db.get("last_processed_news_url")
            last_news_id = extract_post_id(last_news_url)
            pending_news = []

            for msg in reversed(all_msgs):
                msg_id = msg.get("post_id")
                if last_news_url and msg["msg_url"] == last_news_url:
                    break  # Дійшли до вже обробленого повідомлення, зупиняємо пошук
                if last_news_id is not None and msg_id is not None and msg_id <= last_news_id:
                    break  # Не повертаємося до старіших постів

                if check_text_keywords(msg["text"]):
                    if is_duplicate_news(msg["text"], sent_history, post_id=msg_id, source="suspilne"):
                        print(f"⏭️ Пропущено дубль новини (ID {msg_id}).")
                        continue
                    pending_news.append(msg)

            # Обмежуємо кількість за один запуск і відправляємо в хронологічному порядку
            if pending_news:
                to_send = list(reversed(pending_news[:3]))
                for msg in to_send:
                    print(f"📰 Знайдено важливу новину про енергетику! Пересилаю...")
                    if send_to_telegram(msg["text"], msg["url"], source_label="Суспільне Суми", html_text=msg.get("html_text")):
                        record_sent_news(db, msg["text"], post_id=msg.get("post_id"), source="suspilne")
                        sent_history = db.get("sent_news_history", [])
                        gav_signal = detect_gav_signal(msg["text"])
                        if gav_signal:
                            was_gav_active = bool(db.get("gav_active")) and (
                                not db.get("gav_active_until") or time.time() < db.get("gav_active_until")
                            )
                            apply_gav_signal(db, gav_signal, kyiv_now, reason=msg["text"], cleared_by="news")
                            if gav_signal == "set" and not was_gav_active:
                                send_gav_reminder()
                        if msg["msg_url"]:
                            db["last_processed_news_url"] = msg["msg_url"]
                        with open(db_path, 'w', encoding='utf-8') as f:
                            json.dump(db, f, ensure_ascii=False, indent=2)
                    else:
                        print("⚠️ Не вдалося надіслати новину — спробую наступного разу.")
                        break
    else:
        print("☕ Не вдалося отримати дописи з каналу Суспільне Суми.")

    # ============================================================
    # БЛОК 1.5: ОПЕРАТИВНІ НОВИНИ — НЕК «УКРЕНЕРГО» (без зміни ГАВ)
    # ============================================================
    if is_emergency_freeze:
        ukrenergo_msgs = get_latest_messages("https://t.me/s/Ukrenergo")
        if ukrenergo_msgs:
            latest_ue_url = next((m["msg_url"] for m in reversed(ukrenergo_msgs) if m.get("msg_url")), None)
            if latest_ue_url and db.get("last_processed_ukrenergo_url") != latest_ue_url:
                db["last_processed_ukrenergo_url"] = latest_ue_url
                with open(db_path, 'w', encoding='utf-8') as f:
                    json.dump(db, f, ensure_ascii=False, indent=2)
        print("❄️ Аварійний режим (0%) — пересилання новин НЕК «Укренерго» заморожено.")
    else:
        ukrenergo_msgs = get_latest_messages("https://t.me/s/Ukrenergo")
        if ukrenergo_msgs:
            last_ue_url = db.get("last_processed_ukrenergo_url")
            if not last_ue_url:
                # Перший запуск: фіксуємо поточний верхній пост, щоб не спамити старими новинами
                latest_ue_url = next((m["msg_url"] for m in reversed(ukrenergo_msgs) if m.get("msg_url")), None)
                if latest_ue_url:
                    db["last_processed_ukrenergo_url"] = latest_ue_url
                    with open(db_path, 'w', encoding='utf-8') as f:
                        json.dump(db, f, ensure_ascii=False, indent=2)
                    print(f"🔖 Ініціалізовано точку відліку НЕК «Укренерго»: {latest_ue_url}")
            else:
                last_ue_id = extract_post_id(last_ue_url)
                pending_ue = []
                for msg in reversed(ukrenergo_msgs):
                    msg_id = msg.get("post_id")
                    if msg["msg_url"] == last_ue_url:
                        break
                    if last_ue_id is not None and msg_id is not None and msg_id <= last_ue_id:
                        break
                    if is_ukrenergo_relevant(msg["text"]):
                        if is_duplicate_news(msg["text"], sent_history, post_id=msg_id, source="ukrenergo"):
                            print(f"⏭️ Пропущено дубль новини Укренерго (ID {msg_id}).")
                            continue
                        pending_ue.append(msg)

                if pending_ue:
                    for msg in reversed(pending_ue[:2]):
                        print("⚡ Знайдено релевантне повідомлення НЕК «Укренерго»! Пересилаю...")
                        if send_to_telegram(msg["text"], msg["url"], source_label="НЕК «Укренерго»", html_text=msg.get("html_text")):
                            record_sent_news(db, msg["text"], post_id=msg.get("post_id"), source="ukrenergo")
                            sent_history = db.get("sent_news_history", [])
                            if msg["msg_url"]:
                                db["last_processed_ukrenergo_url"] = msg["msg_url"]
                            with open(db_path, 'w', encoding='utf-8') as f:
                                json.dump(db, f, ensure_ascii=False, indent=2)
                        else:
                            print("⚠️ Не вдалося надіслати новину Укренерго — спробую наступного разу.")
                            break
        else:
            print("☕ Не вдалося отримати дописи з каналу НЕК «Укренерго».")

    if not all_msgs:
        return

    # Захист від лімітів 429 (стосується лише ШІ-парсингу графіків у Блоці 2)
    retry_after = db.get("retry_after")
    if retry_after and time.time() < retry_after:
        print("⏳ Пауза Gemini (429), перевірку графіків пропущено.")
        return

    # ============================================================
    # БЛОК 2: СТАНДАРТНА ЛОГІКА ПОШУКУ ТА ОБРОБКИ ГРАФІКІВ (БЕЗ ЗМІН)
    # ============================================================
    msg_data = None
    for msg in reversed(all_msgs):
        if msg["text"] and any(word in msg["text"].lower() for word in ["гпв", "графік", "черги"]):
            if msg["url"]: # обов'язково з картинкою графіку для ШІ
                msg_data = msg
                break

    if not msg_data or db.get("last_processed_url") == msg_data["url"]:
        print("☕ Змін у графіках немає.")
        return

    try:
        img_resp = requests.get(msg_data["url"], timeout=20)
        img_resp.raise_for_status()
        img_data = img_resp.content
        prompt = (
            "Це таблиця ГПВ. Твоє завдання:\n"
            "1. Визнач дату (DD.MM.YYYY).\n"
            "2. Витягни часові інтервали відключень для кожної підчерги 1.1-6.2.\n"
            "Поверни JSON: {'date': 'DD.MM.YYYY', 'queues': {'1.1': ['00:00-02:00'], ...}}"
        )
        
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=[types.Part.from_text(text=prompt), types.Part.from_bytes(data=img_data, mime_type='image/jpeg')]
        )
        
        json_match = re.search(r'\{.*\}', response.text, re.DOTALL)
        if json_match:
            res = json.loads(json_match.group())
            source = res.get('queues', res)
            
            raw_date = res.get('date', kyiv_now.strftime("%d.%m.%Y"))
            try:
                date_obj = datetime.strptime(raw_date, "%d.%m.%Y").replace(tzinfo=kyiv_tz)
                target_day = ua_days[date_obj.weekday()]
            except:
                target_day = today_name
            
            all_q_names = [f"{i}.{j}" for i in range(1, 7) for j in range(1, 3)]
            new_queues = {q: {d: [] for d in ua_days} for q in all_q_names}
            
            if "queues" in db:
                for q in all_q_names:
                    for d in [today_name, tomorrow_name]:
                        if d in db["queues"][q]:
                            new_queues[q][d] = db["queues"][q][d]

            for q in all_q_names:
                if q in source and source[q]:
                    new_queues[q][target_day] = source[q]

            update_day_formatted = get_ua_date(kyiv_now.strftime("%d.%m.%Y"))
            
            db["update_time"] = f"{update_day_formatted} {kyiv_now.strftime('%H:%M')}"
            db["queues"] = new_queues
            db["last_processed_url"] = msg_data["url"]
            db["last_processed_text"] = msg_data["text"]
            # Новий розпарсений графік скидає прапорець ГАВ
            apply_gav_signal(db, "clear", kyiv_now, cleared_by="new_schedule")

            with open(db_path, 'w', encoding='utf-8') as f:
                json.dump(db, f, ensure_ascii=False, indent=2)
            print(f"🎉 Графік на {raw_date} ({target_day}) оновлено в базі!")

    except Exception as e:
        if "429" in str(e):
            db["retry_after"] = time.time() + 3600
            with open(db_path, 'w', encoding='utf-8') as f: json.dump(db, f, ensure_ascii=False)
            print("🛑 Квота 429. Пауза на 1 годину.")
        else: print(f"❌ Помилка: {e}")

if __name__ == "__main__":
    main()
