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

    sent_history = db.get("sent_news_history", [])

    # ============================================================
    # БЛОК 1: ОПЕРАТИВНІ НОВИНИ — СУСПІЛЬНЕ СУМИ
    # ============================================================
    if all_msgs:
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
