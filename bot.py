import os
os.environ['TZ'] = 'Asia/Kolkata'
import time as _t
try:
    _t.tzset()
except Exception:
    pass

import sys, re, time, json, random, secrets, uuid, base64, logging, threading
from datetime import datetime, date
from collections import defaultdict
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ============================================================
# CONFIG
# ============================================================
BOT_TOKEN       = os.environ.get("BOT_TOKEN", "")
ADMIN_BOT_TOKEN = os.environ.get("ADMIN_BOT_TOKEN", "")
ADMIN_CHAT_ID   = int(os.environ.get("ADMIN_CHAT_ID", "8704613141"))
GH_GIST_ID      = os.environ.get("GH_GIST_ID", "")
GH_TOKEN        = os.environ.get("GH_TOKEN", "")

CHANNEL = "@zyksufirst"
DEV_CREDIT = "@zyksu"

COOLDOWN = 5
BULK_LIMIT = 10
CHECK_COST = 1
REFERRAL_REWARD = 50
DAILY_BONUS = 250
DAILY_LEADERBOARD_BONUS = 150
LEADERBOARD_TOP_N = 10
BONUS_HOUR = 12
START_TOKENS = 5
REFERRAL_START_TOKENS = 5

DB_FILE = "users_db.json"
GIST_FILENAME = "users_db.json"
GIST_PUSH_INTERVAL = 300

# ============================================================
# STATE
# ============================================================
users_db = {}
db_lock = threading.Lock()
db_dirty = threading.Event()

user_stats = defaultdict(lambda: {"total": 0, "taken": 0, "available": 0, "failed": 0, "admin_msgs": 0, "total_use": 0})
user_last_check = defaultdict(float)
user_state = defaultdict(str)
user_forward_list = defaultdict(list)
forward_timer = {}
pending_admin_action = {}
stats_lock = threading.Lock()
state_lock = threading.Lock()
pending_lock = threading.Lock()

daily_leaderboard = []

# ============================================================
# LOGGING & SESSION
# ============================================================
logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

def make_session():
    s = requests.Session()
    retries = Retry(total=3, backoff_factor=1.5,
                    status_forcelist=[429, 500, 502, 503, 504],
                    allowed_methods=["GET", "POST"])
    adapter = HTTPAdapter(max_retries=retries, pool_connections=10, pool_maxsize=20)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({"Connection": "keep-alive", "User-Agent": "Mozilla/5.0"})
    return s

SESSION = make_session()

# ============================================================
# DB
# ============================================================
def gist_headers():
    return {"Authorization": f"token {GH_TOKEN}", "Accept": "application/vnd.github+json"}

def gist_pull():
    if not GH_GIST_ID or not GH_TOKEN:
        return None
    try:
        r = SESSION.get(f"https://api.github.com/gists/{GH_GIST_ID}", headers=gist_headers(), timeout=15)
        if r.status_code != 200:
            return None
        files = r.json().get("files", {})
        if GIST_FILENAME not in files:
            return None
        content = files[GIST_FILENAME].get("content", "")
        return json.loads(content) if content.strip() else {}
    except Exception as e:
        logger.error(f"gist_pull error: {e}")
        return None

def gist_push(data):
    if not GH_GIST_ID or not GH_TOKEN:
        return False
    try:
        payload = {"files": {GIST_FILENAME: {"content": json.dumps(data, indent=2)}}}
        r = SESSION.patch(f"https://api.github.com/gists/{GH_GIST_ID}",
                          headers=gist_headers(), json=payload, timeout=20)
        return r.status_code in (200, 201)
    except Exception:
        return False

def load_db():
    global users_db, daily_leaderboard
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and "users" in data:
                users_db = data.get("users", {})
                daily_leaderboard = data.get("daily_leaderboard", [])
            else:
                users_db = data if isinstance(data, dict) else {}
            logger.info(f"Loaded {len(users_db)} users (local).")
            return
        except Exception:
            users_db = {}
    remote = gist_pull()
    if remote:
        if "users" in remote:
            users_db = remote.get("users", {})
            daily_leaderboard = remote.get("daily_leaderboard", [])
        else:
            users_db = remote
        logger.info(f"Loaded {len(users_db)} users (gist).")
        try:
            with open(DB_FILE, "w") as f:
                json.dump({"users": users_db, "daily_leaderboard": daily_leaderboard}, f, indent=2)
        except Exception:
            pass
    else:
        users_db = {}

def save_db():
    with db_lock:
        try:
            tmp = DB_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"users": users_db, "daily_leaderboard": daily_leaderboard}, f, indent=2)
            os.replace(tmp, DB_FILE)
        except Exception as e:
            logger.error(f"save_db local failed: {e}")
    db_dirty.set()

def _gist_pusher():
    while True:
        time.sleep(GIST_PUSH_INTERVAL)
        if not db_dirty.is_set():
            continue
        db_dirty.clear()
        with db_lock:
            snapshot = {"users": dict(users_db), "daily_leaderboard": list(daily_leaderboard)}
        if not gist_push(snapshot):
            db_dirty.set()

# ============================================================
# USER HELPERS
# ============================================================
def get_user(uid):
    return users_db.get(str(uid))

def is_banned(uid):
    u = get_user(uid)
    return bool(u and u.get("banned"))

def ensure_user(uid, username="", first_name="", referrer=None):
    uid = str(uid)
    with db_lock:
        if uid in users_db:
            return False, users_db[uid]
        users_db[uid] = {
            "joined": str(datetime.now()),
            "username": username or "",
            "first_name": first_name or "",
            "tokens": START_TOKENS,
            "referred_by": referrer or "",
            "referrals": 0,
            "total_earned": START_TOKENS,
            "total_spent": 0,
            "last_bonus_date": "",
            "banned": False,
            "day_points": 0,
            "day_points_date": "",
        }
    save_db()
    return True, users_db[uid]

def add_tokens(uid, amount):
    uid = str(uid)
    with db_lock:
        if uid not in users_db:
            return False
        users_db[uid]["tokens"] = users_db[uid].get("tokens", 0) + amount
        if amount > 0:
            users_db[uid]["total_earned"] = users_db[uid].get("total_earned", 0) + amount
        else:
            users_db[uid]["total_spent"] = users_db[uid].get("total_spent", 0) + abs(amount)
    save_db()
    return True

def get_tokens(uid):
    u = users_db.get(str(uid))
    return u.get("tokens", 0) if u else 0

def update_username(uid, username, first_name):
    uid = str(uid)
    with db_lock:
        if uid in users_db:
            users_db[uid]["username"] = username or users_db[uid].get("username", "")
            users_db[uid]["first_name"] = first_name or users_db[uid].get("first_name", "")
    save_db()

def add_day_points(uid, amount):
    uid = str(uid)
    today = date.today().isoformat()
    with db_lock:
        if uid not in users_db:
            return
        u = users_db[uid]
        if u.get("day_points_date") != today:
            u["day_points"] = 0
            u["day_points_date"] = today
        u["day_points"] = u.get("day_points", 0) + amount
    save_db()

# ============================================================
# DAILY BONUS + LEADERBOARD
# ============================================================
def grant_daily_bonus():
    today = date.today().isoformat()
    now = datetime.now()
    if now.hour < BONUS_HOUR:
        return
    granted = 0
    for uid, u in list(users_db.items()):
        if u.get("banned"): continue
        if u.get("last_bonus_date") == today: continue
        with db_lock:
            if uid not in users_db: continue
            if users_db[uid].get("last_bonus_date") == today: continue
            users_db[uid]["tokens"] = users_db[uid].get("tokens", 0) + DAILY_BONUS
            users_db[uid]["total_earned"] = users_db[uid].get("total_earned", 0) + DAILY_BONUS
            users_db[uid]["last_bonus_date"] = today
        granted += 1
        try:
            send(uid,
                 f"🎁 *𝐃𝐀𝐈𝐋𝐘 𝐁𝐎𝐍𝐔𝐒 𝐂𝐋𝐀𝐈𝐌𝐄𝐃*\n\n"
                 f"+*{DAILY_BONUS}* TOKENS added.\n"
                 f"💰 *𝐍𝐄𝐖 𝐁𝐀𝐋𝐀𝐍𝐂𝐄:* `{get_tokens(uid)}`\n\n"
                 f"_Come back tomorrow after 12:00._",
                 {"inline_keyboard": [[{"text": "🔙 𝐌𝐀𝐈𝐍 𝐌𝐄𝐍𝐔", "callback_data": "back"}]]})
            time.sleep(0.05)
        except Exception:
            pass
    if granted:
        save_db()
        logger.info(f"Daily bonus granted to {granted} users ({today}).")

def refresh_leaderboard_bonus():
    today = date.today().isoformat()
    global daily_leaderboard
    ranked = []
    with db_lock:
        for uid, u in users_db.items():
            pts = u.get("day_points", 0) or 0
            if pts > 0:
                ranked.append((uid, pts))
    ranked.sort(key=lambda x: -x[1])
    top = ranked[:LEADERBOARD_TOP_N]
    for uid, _ in top:
        with db_lock:
            if uid in users_db:
                users_db[uid]["tokens"] = users_db[uid].get("tokens", 0) + DAILY_LEADERBOARD_BONUS
                users_db[uid]["total_earned"] = users_db[uid].get("total_earned", 0) + DAILY_LEADERBOARD_BONUS
                users_db[uid]["day_points"] = 0
                users_db[uid]["day_points_date"] = today
        try:
            send(uid,
                 f"🏆 *𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃 𝐖𝐈𝐍𝐍𝐄𝐑!*\n\n"
                 f"You finished in *TOP {LEADERBOARD_TOP_N}* yesterday!\n"
                 f"+*{DAILY_LEADERBOARD_BONUS}* TOKENS added.\n"
                 f"💰 *𝐍𝐄𝐖 𝐁𝐀𝐋𝐀𝐍𝐂𝐄:* `{get_tokens(uid)}`",
                 {"inline_keyboard": [[{"text": "🔙 𝐌𝐀𝐈𝐍 𝐌𝐄𝐍𝐔", "callback_data": "back"}]]})
            time.sleep(0.05)
        except Exception:
            pass
    with db_lock:
        for uid in users_db:
            users_db[uid]["day_points"] = 0
            users_db[uid]["day_points_date"] = today
    daily_leaderboard = [uid for uid, _ in top]
    save_db()
    logger.info(f"Leaderboard refreshed. Top {len(top)} granted {DAILY_LEADERBOARD_BONUS} tokens.")

def start_bonus_scheduler():
    def loop():
        last_run = ""
        while True:
            try:
                grant_daily_bonus()
                today = date.today().isoformat()
                now = datetime.now()
                key = f"{today}:{now.hour}"
                if now.hour == 0 and now.minute >= 5 and last_run != key:
                    refresh_leaderboard_bonus()
                    last_run = key
            except Exception as e:
                logger.error(f"bonus scheduler error: {e}")
            time.sleep(60)
    threading.Thread(target=loop, daemon=True).start()

# ============================================================
# CHECKER
# ============================================================
def check_instagram_email(email):
    url = "https://i.instagram.com/api/v1/bloks/async_action/com.bloks.www.caa.ar.search.async/"
    device = str(uuid.uuid4()); family = str(uuid.uuid4())
    android = "android-" + secrets.token_hex(8)
    brand = random.choice(["samsung","Google","Xiaomi","OnePlus","Nothing","Realme","Redmi"])
    model = random.choice(["SM-G973F","Pixel 7","M2102J20SG","ONEPLUS A6003","A063"])
    dpi_val = random.choice(["420","450","440"]); res_val = random.choice(["1080x2280","1080x2400","1440x3088"])
    android_ver = random.choice(["11","12","13","14"]); insta_ver = random.choice([280,290,300,310,320,330,340])
    ua = f"Instagram {insta_ver}.0.0.{random.randint(10,99)} Android ({android_ver}; {dpi_val}dpi; {res_val}; {brand}; {model}; en_US)"
    tz_offset = str(random.choice([60, 330, 480, 570]))
    payload = {
        'params': json.dumps({
            "client_input_params": {
                "aac": json.dumps({"aac_init_timestamp": int(time.time()), "aacjid": str(uuid.uuid4()), "aaccs": secrets.token_urlsafe(32)}),
                "flash_call_permissions_status": {"READ_PHONE_STATE": "PERMANENTLY_DENIED", "READ_CALL_LOG": "DENIED", "ANSWER_PHONE_CALLS": "DENIED"},
                "was_headers_prefill_available": 0, "network_bssid": None, "sfdid": "", "fetched_email_token_list": {},
                "search_query": email, "auth_secure_device_id": "", "ig_oauth_token": [], "cloud_trust_token": None,
                "was_headers_prefill_used": 0, "sso_accounts_auth_data": [], "encrypted_msisdn": "", "device_network_info": None,
                "text_input_id": f"akyuf0:{random.randint(50,70)}", "zero_balance_state": None, "android_build_type": "release",
                "accounts_list": [], "is_oauth_without_permission": 0, "ig_android_qe_device_id": device,
                "gms_incoming_call_retriever_eligibility": "client_not_supported", "search_screen_type": "email_or_username",
                "is_whatsapp_installed": 1, "lois_settings": {"lois_token": ""}, "ig_vetted_device_nonce": None,
                "headers_infra_flow_id": "", "fetched_email_list": []
            },
            "server_params": {
                "event_request_id": str(uuid.uuid4()), "is_from_logged_out": 0, "layered_homepage_experiment_group": None,
                "device_id": android, "login_surface": "login_home", "waterfall_id": str(uuid.uuid4()),
                "INTERNAL__latency_qpl_instance_id": random.uniform(6.3e13, 6.5e13), "is_platform_login": 0, "context_data": "",
                "login_entry_point": "logged_out", "INTERNAL__latency_qpl_marker_id": 36707139, "family_device_id": family,
                "offline_experiment_group": "caa_iteration_v3_perf_ig_4", "access_flow_version": "pre_mt_behavior",
                "is_from_logged_in_switcher": 0, "qe_device_id": device
            }
        }),
        'bk_client_context': json.dumps({"bloks_version": "5e47baf35c5a270b44c8906c8b99063564b30ef69779f3dee0b828bee2e4ef5b", "styles_id": "instagram"}),
        'bloks_versioning_id': "5e47baf35c5a270b44c8906c8b99063564b30ef69779f3dee0b828bee2e4ef5b"
    }
    headers = {
        'User-Agent': ua, 'accept-language': 'en-IN, en-US',
        'x-bloks-version-id': "5e47baf35c5a270b44c8906c8b99063564b30ef69779f3dee0b828bee2e4ef5b",
        'x-fb-friendly-name': 'IgApi: bloks/async_action/com.bloks.www.caa.ar.search.async/',
        'x-ig-android-id': android, 'x-ig-app-id': '567067343352427', 'x-ig-app-locale': 'en_IN',
        'x-ig-device-id': device, 'x-ig-family-device-id': family, 'x-ig-timezone-offset': tz_offset,
        'x-mid': base64.urlsafe_b64encode(secrets.token_bytes(18)).decode().rstrip('='),
        'x-pigeon-rawclienttime': str(time.time()), 'x-pigeon-session-id': f'UFS-{uuid.uuid4()}-0',
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'
    }
    try:
        response = SESSION.post(url, data=payload, headers=headers, timeout=(10, 25))
        return email.lower() in response.text.lower()
    except Exception:
        return None

# ============================================================
# BOT API
# ============================================================
def api(method, token=None, **kwargs):
    token = token or BOT_TOKEN
    url = f"https://api.telegram.org/bot{token}/{method}"
    for _ in range(3):
        try:
            r = SESSION.post(url, json=kwargs, timeout=(10, 65))
            return r.json()
        except Exception:
            time.sleep(1)
    return None

def send(chat_id, text, keyboard=None, parse_mode="Markdown"):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode}
    if keyboard: payload["reply_markup"] = keyboard
    return api("sendMessage", **payload)

def send_via_bot(token, chat_id, text, keyboard=None, parse_mode="Markdown"):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode}
    if keyboard: payload["reply_markup"] = keyboard
    return api("sendMessage", token=token, **payload)

def send_photo(chat_id, photo_url, caption, keyboard=None, parse_mode="Markdown"):
    payload = {"chat_id": chat_id, "photo": photo_url, "caption": caption, "parse_mode": parse_mode}
    if keyboard: payload["reply_markup"] = keyboard
    return api("sendPhoto", **payload)

def send_or_photo(chat_id, msg, text, keyboard=None):
    user_id = msg.get("from", {}).get("id")
    photo_id = get_user_profile_photo(user_id)
    if photo_id: return send_photo(chat_id, photo_id, text, keyboard)
    return send(chat_id, text, keyboard)

def edit_message(chat_id, message_id, text, keyboard=None, parse_mode="Markdown"):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": parse_mode}
    if keyboard: payload["reply_markup"] = keyboard
    return api("editMessageText", **payload)

def answer_callback(callback_id, text=None):
    payload = {"callback_query_id": callback_id}
    if text: payload["text"] = text
    return api("answerCallbackQuery", **payload)

def get_user_profile_photo(user_id):
    try:
        r = api("getUserProfilePhotos", user_id=user_id, limit=1)
        if not r or not r.get("ok"): return None
        photos = r["result"].get("photos", [])
        if not photos: return None
        sizes = photos[0]
        if not sizes: return None
        return max(sizes, key=lambda s: s.get("width",0)*s.get("height",0)).get("file_id")
    except Exception:
        return None

# ============================================================
# BROADCAST
# ============================================================
def broadcast_message():
    text = (
        f"🚀 *𝐓𝐇𝐈𝐒 𝐁𝐎𝐓 𝐈𝐒 𝐀𝐂𝐓𝐈𝐕𝐄* /start\n\n"
        f"📌 *𝐍𝐎𝐓𝐄:* This file is only active from *10 AM - 12:00 PM*.\n"
        f"🎁 *𝐃𝐀𝐈𝐋𝐘 𝐁𝐎𝐍𝐔𝐒:* {DAILY_BONUS} TOKENS every day after 12:00."
    )
    for uid in list(users_db.keys()):
        try:
            send(uid, text); time.sleep(0.1)
        except Exception:
            pass

# ============================================================
# MENUS
# ============================================================
def main_menu():
    return {"inline_keyboard": [
        [{"text": "⚡ 𝐒𝐈𝐍𝐆𝐋𝐄 𝐂𝐇𝐄𝐂𝐊", "callback_data": "single"},
         {"text": "🚀 𝐁𝐔𝐋𝐊 𝐂𝐇𝐄𝐂𝐊", "callback_data": "bulk"}],
        [{"text": "🎁 𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋𝐒", "callback_data": "referral"},
         {"text": "📊 𝐌𝐘 𝐒𝐓𝐀𝐓𝐒", "callback_data": "stats"}],
        [{"text": "📩 𝐓𝐄𝐗𝐓 𝐀𝐃𝐌𝐈𝐍", "callback_data": "text_admin"}],
        [{"text": "📖 𝐇𝐎𝐖 𝐓𝐎 𝐔𝐒𝐄", "callback_data": "howto"}],
        [{"text": "📢 𝐂𝐇𝐀𝐍𝐍𝐄𝐋", "url": "https://t.me/zyksufirst"},
         {"text": "👤 𝐃𝐄𝐕", "url": "https://t.me/zyksu"}]
    ]}

def back_menu():
    return {"inline_keyboard": [[{"text": "🔙 𝐁𝐀𝐂𝐊", "callback_data": "back"}]]}

def single_menu():
    return {"inline_keyboard": [
        [{"text": "🔎 𝐍𝐎𝐑𝐌𝐀𝐋 𝐂𝐇𝐄𝐂𝐊", "callback_data": "s_normal"}],
        [{"text": "📡 𝐅𝐎𝐑𝐖𝐀𝐑𝐃 𝐂𝐇𝐄𝐂𝐊", "callback_data": "s_forward"}],
        [{"text": "🔙 𝐁𝐀𝐂𝐊", "callback_data": "back"}]
    ]}

def bulk_menu():
    return {"inline_keyboard": [
        [{"text": "🔎 𝐍𝐎𝐑𝐌𝐀𝐋 𝐁𝐔𝐋𝐊", "callback_data": "b_normal"}],
        [{"text": "📡 𝐅𝐎𝐑𝐖𝐀𝐑𝐃 𝐁𝐔𝐋𝐊", "callback_data": "b_forward"}],
        [{"text": "🔙 𝐁𝐀𝐂𝐊", "callback_data": "back"}]
    ]}

def forward_bulk_control():
    return {"inline_keyboard": [
        [{"text": "✅ 𝐅𝐈𝐍𝐈𝐒𝐇 & 𝐂𝐇𝐄𝐂𝐊", "callback_data": "process_forward"}],
        [{"text": "❌ 𝐂𝐀𝐍𝐂𝐄𝐋", "callback_data": "back"}]
    ]}

def welcome_text(msg):
    user = msg.get("from", {})
    uid = user.get("id", "N/A")
    username = f"@{user.get('username')}" if user.get("username") else "N/A"
    first_name = user.get("first_name", "")
    tokens = get_tokens(uid)
    return (
        f"╔════════ 〔 ✦ 〕 ════════╗\n"
        f"      *𝐙𝐘𝐊𝐒𝐔 𝐂𝐇𝐄𝐂𝐊𝐄𝐑 𝐁𝐎𝐓*\n"
        f"╚════════ 〔 ✦ 〕 ════════╝\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n"
        f" 𝗛𝗜𝟮 & 𝗧𝗘𝗟𝗘𝗚𝗥𝗔𝗠𝗔𝗜𝗟 𝗖𝗛𝗘𝗖𝗞𝗘𝗥\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 *𝐍𝐀𝐌𝐄:* {first_name}\n"
        f"🆔 *𝐔𝐈𝐃:* `{uid}`\n"
        f"📛 *𝐔𝐒𝐄𝐑:* {username}\n"
        f"💰 *𝐓𝐎𝐊𝐄𝐍𝐒:* `{tokens}`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n"
    )

# ============================================================
# EMAIL EXTRACT + CHECKS
# ============================================================
EMAIL_REGEX = re.compile(r'[\w\.-]+@(?:hi2\.in|telegmail\.com)', re.IGNORECASE)

def extract_emails(text):
    return EMAIL_REGEX.findall(text or "")

def do_single_check(chat_id, user_id, username, email, mode="normal"):
    emails = extract_emails(email)
    if not emails:
        send(chat_id, "⚠️ *𝐔𝐍𝐒𝐔𝐏𝐏𝐎𝐑𝐓𝐄𝐃 𝐃𝐎𝐌𝐀𝐈𝐍* or no email found.", back_menu())
        return
    email = emails[0]
    now = time.time()
    if now - user_last_check.get(user_id, 0) < COOLDOWN:
        send(chat_id, f"⏳ Wait *{int(COOLDOWN - (now - user_last_check[user_id]))}s*.")
        return
    user_last_check[user_id] = now
    if get_tokens(user_id) < CHECK_COST:
        send(chat_id,
             f"❌ *𝐍𝐎𝐓 𝐄𝐍𝐎𝐔𝐆𝐇 𝐓𝐎𝐊𝐄𝐍𝐒*\n\n"
             f"You need *{CHECK_COST} TOKEN* per check.\n"
             f"Your balance: `{get_tokens(user_id)}`\n\n"
             f"👉 Invite friends via *𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋𝐒* to earn *{REFERRAL_REWARD} TOKENS* each.\n"
             f"🎁 Or claim *{DAILY_BONUS} DAILY BONUS* after 12:00.",
             back_menu())
        return
    add_tokens(user_id, -CHECK_COST)
    add_day_points(user_id, 1)
    with stats_lock:
        user_stats[user_id]["total_use"] += 1
    wait = send(chat_id, f"🔍 Checking `{email}` ... (-{CHECK_COST} TOKEN)")
    wait_id = wait.get("result", {}).get("message_id") if wait else None
    result = check_instagram_email(email)
    if result is None:
        add_tokens(user_id, CHECK_COST)
        add_day_points(user_id, -1)
        with stats_lock:
            user_stats[user_id]["total_use"] = max(0, user_stats[user_id]["total_use"] - 1)
    with stats_lock:
        user_stats[user_id]["total"] += 1
        if result is True: user_stats[user_id]["taken"] += 1
        elif result is False: user_stats[user_id]["available"] += 1
        else: user_stats[user_id]["failed"] += 1
    balance = get_tokens(user_id)
    if result is True:
        text = (f"❌ *𝐓𝐀𝐊𝐄𝐍*\n\n📧 `{email}`\n\nAlready registered on Instagram.\n\n"
                f"💰 *𝐁𝐀𝐋𝐀𝐍𝐂𝐄:* `{balance}`\n\n👤 {DEV_CREDIT} | 📢 {CHANNEL}")
    elif result is False:
        text = (f"✅ *𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄*\n\n📧 `{email}`\n\nFree to use.\n\n"
                f"💰 *𝐁𝐀𝐋𝐀𝐍𝐂𝐄:* `{balance}`\n\n👤 {DEV_CREDIT} | 📢 {CHANNEL}")
    else:
        text = (f"⚠️ *𝐂𝐇𝐄𝐂𝐊 𝐅𝐀𝐈𝐋𝐄𝐃*\n\n📧 `{email}`\n\nNetwork error. *{CHECK_COST} TOKEN REFUNDED.*\n\n"
                f"💰 *𝐁𝐀𝐋𝐀𝐍𝐂𝐄:* `{balance}`")
    keyboard = {"inline_keyboard": [[{"text": "🔙 𝐌𝐀𝐈𝐍 𝐌𝐄𝐍𝐔", "callback_data": "back"}]]}
    if wait_id: edit_message(chat_id, wait_id, text, keyboard)
    else: send(chat_id, text, keyboard)

def do_bulk_check(chat_id, user_id, username, emails, mode="normal"):
    total = len(emails); required = total * CHECK_COST
    if get_tokens(user_id) < required:
        send(chat_id,
             f"❌ *𝐍𝐎𝐓 𝐄𝐍𝐎𝐔𝐆𝐇 𝐓𝐎𝐊𝐄𝐍𝐒*\n\n"
             f"Need *{required} TOKENS* for {total} checks.\n"
             f"Your balance: `{get_tokens(user_id)}`\n\n"
             f"👉 Invite friends via *𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋𝐒* to earn *{REFERRAL_REWARD} TOKENS* each.\n"
             f"🎁 Or claim *{DAILY_BONUS} DAILY BONUS* after 12:00.",
             back_menu())
        return
    progress_msg = send(chat_id, f"🚀 *𝐁𝐔𝐋𝐊 𝐒𝐓𝐀𝐑𝐓𝐄𝐃*\n\n📥 Total: *{total}* emails\n💰 Cost: *{required} TOKENS*\n⏳ Processing...")
    progress_id = progress_msg.get("result", {}).get("message_id") if progress_msg else None
    taken_list, available_list, failed_list = [], [], []
    refunded = 0
    for idx, email in enumerate(emails, 1):
        email = email.strip()
        if not email: continue
        if progress_id:
            bar_len = 12; filled = int((idx - 1) / total * bar_len)
            bar = "█" * filled + "░" * (bar_len - filled)
            edit_message(chat_id, progress_id,
                f"🚀 *𝐁𝐔𝐋𝐊 𝐈𝐍 𝐏𝐑𝐎𝐆𝐑𝐄𝐒𝐒*\n\n"
                f"📊 `[{bar}]` {idx-1}/{total}\n🔍 `{email}`")
        result = check_instagram_email(email)
        if result is None:
            refunded += CHECK_COST
            add_day_points(user_id, -1)
            with stats_lock:
                user_stats[user_id]["total_use"] = max(0, user_stats[user_id]["total_use"] - 1)
        else:
            add_tokens(user_id, -CHECK_COST)
            add_day_points(user_id, 1)
            with stats_lock:
                user_stats[user_id]["total_use"] += 1
        with stats_lock:
            user_stats[user_id]["total"] += 1
            if result is True:
                user_stats[user_id]["taken"] += 1; taken_list.append(email)
            elif result is False:
                user_stats[user_id]["available"] += 1; available_list.append(email)
            else:
                user_stats[user_id]["failed"] += 1; failed_list.append(email)
        time.sleep(0.3)
    balance = get_tokens(user_id)
    report = (
        f"✅ *𝐁𝐔𝐋𝐊 𝐂𝐎𝐌𝐏𝐋𝐄𝐓𝐄*\n\n"
        f"📥 *𝐂𝐇𝐄𝐂𝐊𝐄𝐃:* `{total}`\n"
        f"❌ *𝐓𝐀𝐊𝐄𝐍:* `{len(taken_list)}`\n"
        f"✅ *𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄:* `{len(available_list)}`\n"
        f"⚠️ *𝐄𝐑𝐑𝐎𝐑:* `{len(failed_list)}`\n"
        f"💸 *𝐒𝐏𝐄𝐍𝐓:* `{total - refunded}`\n"
        f"💰 *𝐁𝐀𝐋𝐀𝐍𝐂𝐄:* `{balance}`\n"
    )
    if taken_list:
        report += "\n*❌ 𝐓𝐀𝐊𝐄𝐍:*\n" + "\n".join([f"`{e}`" for e in taken_list[:10]])
    if available_list:
        report += "\n\n*✅ 𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄:*\n" + "\n".join([f"`{e}`" for e in available_list[:10]])
    keyboard = {"inline_keyboard": [[{"text": "🔙 𝐌𝐀𝐈𝐍 𝐌𝐄𝐍𝐔", "callback_data": "back"}]]}
    if progress_id: edit_message(chat_id, progress_id, report, keyboard)
    else: send(chat_id, report, keyboard)

# ============================================================
# TEXT ADMIN RELAY
# ============================================================
def relay_to_admin(msg, user_id, username, first_name):
    with stats_lock:
        user_stats[user_id]["admin_msgs"] += 1
    sender = (
        f"📩 *𝐍𝐄𝐖 𝐌𝐄𝐒𝐒𝐀𝐆𝐄*\n\n"
        f"👤 *𝐍𝐀𝐌𝐄:* {first_name or 'N/A'}\n"
        f"📛 *𝐔𝐒𝐄𝐑:* {username or 'N/A'}\n"
        f"🆔 *𝐔𝐈𝐃:* `{user_id}`\n"
        f"🔗 *𝐅𝐑𝐎𝐌 𝐁𝐎𝐓:* ZYKSU CHECKER BOT\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
    )
    if ADMIN_CHAT_ID == 0:
        send(user_id, "⚠️ Admin chat id not configured."); return
    try:
        if "text" in msg: send_via_bot(ADMIN_BOT_TOKEN, ADMIN_CHAT_ID, sender + msg["text"])
        elif "photo" in msg:
            api("sendPhoto", token=ADMIN_BOT_TOKEN, chat_id=ADMIN_CHAT_ID,
                photo=msg["photo"][-1]["file_id"], caption=sender + (msg.get("caption") or ""), parse_mode="Markdown")
        elif "document" in msg:
            api("sendDocument", token=ADMIN_BOT_TOKEN, chat_id=ADMIN_CHAT_ID,
                document=msg["document"]["file_id"], caption=sender + (msg.get("caption") or ""), parse_mode="Markdown")
        elif "voice" in msg:
            api("sendVoice", token=ADMIN_BOT_TOKEN, chat_id=ADMIN_CHAT_ID,
                voice=msg["voice"]["file_id"], caption=sender, parse_mode="Markdown")
        elif "video" in msg:
            api("sendVideo", token=ADMIN_BOT_TOKEN, chat_id=ADMIN_CHAT_ID,
                video=msg["video"]["file_id"], caption=sender + (msg.get("caption") or ""), parse_mode="Markdown")
        else:
            send(user_id, "⚠️ Unsupported message type."); return
        send(user_id, "✅ *Message sent to Admin.*", back_menu())
    except Exception as e:
        logger.error(f"relay failed: {e}")
        send(user_id, "⚠️ Failed to deliver. Try again later.")

# ============================================================
# ADMIN PANEL
# ============================================================
def is_admin(uid):
    return int(uid) == int(ADMIN_CHAT_ID)

def admin_menu_text():
    return (
        f"🛡️ *𝐀𝐃𝐌𝐈𝐍 𝐏𝐀𝐍𝐄𝐋*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"*𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄 𝐂𝐎𝐌𝐌𝐀𝐍𝐃𝐒:*\n\n"
        f"1. `/total_user`\n"
        f"   → Total user count + full list\n\n"
        f"2. `/leaderboard`\n"
        f"   → Top 10 today (referral=10, use=1)\n\n"
        f"3. `/send_boardcast`\n"
        f"   → Send message/photo/video/file to all users\n\n"
        f"4. `/send_token_all_user`\n"
        f"   → Add tokens to every user\n\n"
        f"5. `/send_token`\n"
        f"   → Add tokens to one user\n\n"
        f"6. `/ban_user`\n"
        f"   → Ban a user\n\n"
        f"7. `/unban_user`\n"
        f"   → Unban a user\n\n"
        f"8. `/admin_stats`\n"
        f"   → Bot-wide snapshot\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"_Only the admin can execute these._"
    )

def admin_broadcast_all(msg, admin_uid):
    sent_ok, sent_fail = 0, 0
    for uid, u in list(users_db.items()):
        if u.get("banned"): continue
        if uid == str(admin_uid): continue
        try:
            if "text" in msg:
                send_via_bot(BOT_TOKEN, uid, msg["text"])
            elif "photo" in msg:
                api("sendPhoto", chat_id=uid, photo=msg["photo"][-1]["file_id"], caption=msg.get("caption") or "")
            elif "video" in msg:
                api("sendVideo", chat_id=uid, video=msg["video"]["file_id"], caption=msg.get("caption") or "")
            elif "document" in msg:
                api("sendDocument", chat_id=uid, document=msg["document"]["file_id"], caption=msg.get("caption") or "")
            elif "voice" in msg:
                api("sendVoice", chat_id=uid, voice=msg["voice"]["file_id"])
            else:
                continue
            sent_ok += 1
            time.sleep(0.05)
        except Exception:
            sent_fail += 1
    send(admin_uid, f"📢 *𝐁𝐑𝐎𝐀𝐃𝐂𝐀𝐒𝐓 𝐂𝐎𝐌𝐏𝐋𝐄𝐓𝐄*\n\n✅ Delivered: `{sent_ok}`\n❌ Failed: `{sent_fail}`")

# ============================================================
# MESSAGE HANDLER
# ============================================================
def handle_message(msg):
    chat_id = msg["chat"]["id"]
    user = msg.get("from", {})
    user_id = user.get("id", 0)
    username = user.get("username", "")
    first_name = user.get("first_name", "")
    text = (msg.get("text") or "").strip()
    caption = (msg.get("caption") or "").strip()

    # ============ ADMIN COMMANDS ============
    if is_admin(user_id):
        if text == "/menu":
            send(user_id, admin_menu_text()); return
        if text == "/total_user":
            lines = [f"👥 *𝐓𝐎𝐓𝐀𝐋 𝐔𝐒𝐄𝐑𝐒:* `{len(users_db)}`\n"]
            for i, (uid, u) in enumerate(list(users_db.items())[:200], 1):
                un = f"@{u.get('username')}" if u.get("username") else "N/A"
                fn = u.get("first_name") or "N/A"
                banned = " 🚫" if u.get("banned") else ""
                lines.append(f"{i}. `{uid}` — {fn} — {un}{banned}")
            if len(users_db) > 200:
                lines.append(f"\n_...showing 200 of {len(users_db)}_")
            send(user_id, "\n".join(lines)); return
        if text == "/leaderboard":
            ranked = []
            for uid, u in users_db.items():
                pts = u.get("day_points", 0) or 0
                if pts > 0:
                    ranked.append((uid, pts, u.get("referrals", 0), u.get("first_name") or "N/A", u.get("username") or ""))
            ranked.sort(key=lambda x: -x[1])
            top = ranked[:LEADERBOARD_TOP_N]
            if not top:
                send(user_id, "📭 *𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃 𝐄𝐌𝐏𝐓𝐘*\n\nNo activity today yet."); return
            lines = [f"🏆 *𝐃𝐀𝐈𝐋𝐘 𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃 (𝐓𝐎𝐏 {LEADERBOARD_TOP_N})*\n"]
            for i, (uid, pts, refs, fn, un) in enumerate(top, 1):
                medal = ["🥇","🥈","🥉"][i-1] if i <= 3 else f"{i}."
                lines.append(f"{medal} *{fn}* (`{uid}`)\n   🎯 {pts} pts  |  👥 {refs} refs  |  {('@'+un) if un else 'N/A'}")
            lines.append(f"\n_Reward: Top {LEADERBOARD_TOP_N} get {DAILY_LEADERBOARD_BONUS} tokens at midnight._")
            send(user_id, "\n".join(lines)); return
        if text == "/admin_stats":
            total = len(users_db)
            banned = sum(1 for u in users_db.values() if u.get("banned"))
            total_tokens = sum(u.get("tokens", 0) for u in users_db.values())
            total_checks = sum(s["total"] for s in user_stats.values())
            send(user_id,
                 f"📊 *𝐀𝐃𝐌𝐈𝐍 𝐒𝐓𝐀𝐓𝐒*\n\n"
                 f"👥 Users: `{total}`\n"
                 f"🚫 Banned: `{banned}`\n"
                 f"💰 Tokens in circulation: `{total_tokens}`\n"
                 f"🔎 Total checks (session): `{total_checks}`")
            return
        if text == "/send_boardcast":
            with pending_lock: pending_admin_action[user_id] = {"action": "broadcast"}
            send(user_id, "📢 *𝐁𝐑𝐎𝐀𝐃𝐂𝐀𝐒𝐓 𝐌𝐎𝐃𝐄*\n\nSend the message/photo/video/file you want to broadcast.")
            return
        if text == "/send_token_all_user":
            with pending_lock: pending_admin_action[user_id] = {"action": "token_all"}
            send(user_id, "💰 *𝐓𝐎𝐊𝐄𝐍𝐒 𝐓𝐎 𝐀𝐋𝐋 𝐔𝐒𝐄𝐑𝐒*\n\nHow many tokens to add to every user?")
            return
        if text == "/send_token":
            with pending_lock: pending_admin_action[user_id] = {"action": "token_one_uid"}
            send(user_id, "💰 *𝐒𝐄𝐍𝐃 𝐓𝐎𝐊𝐄𝐍𝐒*\n\nSend target user's UID:")
            return
        if text == "/ban_user":
            with pending_lock: pending_admin_action[user_id] = {"action": "ban_lookup"}
            send(user_id, "🚫 *𝐁𝐀𝐍 𝐔𝐒𝐄𝐑*\n\nSend target's UID or @username:")
            return
        if text == "/unban_user":
            with pending_lock: pending_admin_action[user_id] = {"action": "unban_lookup"}
            send(user_id, "✅ *𝐔𝐍𝐁𝐀𝐍 𝐔𝐒𝐄𝐑*\n\nSend target's UID or @username:")
            return

        with pending_lock:
            pending = pending_admin_action.get(user_id)
        if pending:
            act = pending["action"]
            if act == "broadcast":
                with pending_lock: pending_admin_action.pop(user_id, None)
                send(user_id, "📤 Broadcasting...")
                threading.Thread(target=admin_broadcast_all, args=(msg, user_id), daemon=True).start()
                return
            if act == "token_all":
                try: amt = int(text)
                except Exception:
                    send(user_id, "❌ Send a valid number."); return
                with pending_lock: pending_admin_action.pop(user_id, None)
                ok = 0
                for uid, u in list(users_db.items()):
                    if u.get("banned"): continue
                    add_tokens(uid, amt); ok += 1
                send(user_id, f"✅ *{amt}* tokens added to *{ok}* users.")
                return
            if act == "token_one_uid":
                uid = text.strip()
                if not uid: send(user_id, "❌ Invalid UID."); return
                if uid not in users_db: send(user_id, "❌ User not found."); return
                with pending_lock: pending_admin_action[user_id] = {"action": "token_one_amt", "target": uid}
                send(user_id, f"💰 How many tokens to add to `{uid}`?")
                return
            if act == "token_one_amt":
                try: amt = int(text)
                except Exception:
                    send(user_id, "❌ Send a valid number."); return
                target = pending["target"]
                with pending_lock: pending_admin_action.pop(user_id, None)
                add_tokens(target, amt)
                send(user_id, f"✅ *{amt}* tokens added to `{target}`.")
                try: send(target, f"🎁 *𝐀𝐃𝐌𝐈𝐍 𝐆𝐈𝐅𝐓*\n\n+*{amt}* TOKENS added to your balance.")
                except Exception: pass
                return
            if act in ("ban_lookup", "unban_lookup"):
                target = text.strip().lstrip("@")
                if not target: send(user_id, "❌ Invalid."); return
                target_uid = None
                if target in users_db: target_uid = target
                else:
                    for uid, u in users_db.items():
                        if (u.get("username") or "").lower() == target.lower():
                            target_uid = uid; break
                if not target_uid: send(user_id, "❌ User not found."); return
                banned_flag = (act == "ban_lookup")
                with db_lock:
                    users_db[target_uid]["banned"] = banned_flag
                save_db()
                with pending_lock: pending_admin_action.pop(user_id, None)
                if banned_flag:
                    send(user_id, f"🚫 Banned `{target_uid}`.")
                    try: send(target_uid, "🚫 You have been banned from using this bot.")
                    except Exception: pass
                else:
                    send(user_id, f"✅ Unbanned `{target_uid}`.")
                    try: send(target_uid, "✅ You have been unbanned. You can use the bot again.")
                    except Exception: pass
                return

    # ============ NORMAL USER FLOW ============
    if text == "/start":
        if is_banned(user_id):
            send(user_id, "🚫 You are banned. Contact admin."); return
        parts = text.split()
        referrer = parts[1] if len(parts) > 1 else None
        is_new, _ = ensure_user(user_id, username, first_name, referrer)
        if is_new and referrer and referrer != str(user_id) and referrer in users_db:
            add_tokens(referrer, REFERRAL_REWARD)
            add_day_points(referrer, 10)
            with db_lock:
                users_db[referrer]["referrals"] = users_db[referrer].get("referrals", 0) + 1
            save_db()
            try: send(referrer, f"🎉 *𝐍𝐄𝐖 𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋!*\n+{REFERRAL_REWARD} TOKENS ADDED. 💰")
            except Exception: pass
            add_tokens(user_id, REFERRAL_START_TOKENS)
        else:
            update_username(user_id, username, first_name)
        with state_lock:
            user_state[user_id] = ""
            user_forward_list[user_id] = []
        send_or_photo(chat_id, msg, welcome_text(msg), main_menu())
        return
    if is_banned(user_id):
        return
    with state_lock:
        state = user_state.get(user_id, "")
    if state == "text_admin":
        with state_lock: user_state[user_id] = ""
        relay_to_admin(msg, user_id, username, first_name); return
    if state == "single_normal":
        with state_lock: user_state[user_id] = ""
        do_single_check(chat_id, user_id, username, text, "normal"); return
    if state == "single_forward":
        with state_lock: user_state[user_id] = ""
        do_single_check(chat_id, user_id, username, text, "forward"); return
    if state == "bulk_normal":
        with state_lock: user_state[user_id] = ""
        emails = extract_emails(text)
        if not emails:
            send(chat_id, "❌ No valid emails found.", back_menu()); return
        if len(emails) > BULK_LIMIT:
            send(chat_id, f"⚠️ Max *{BULK_LIMIT}* emails."); return
        threading.Thread(target=do_bulk_check, args=(chat_id, user_id, username, emails), daemon=True).start(); return
    if state == "bulk_forward":
        content = text if text else caption
        emails = extract_emails(content)
        if emails:
            with state_lock: user_forward_list[user_id].extend(emails)
            if user_id in forward_timer: forward_timer[user_id].cancel()
            def show_finish_button():
                time.sleep(2.5)
                with state_lock:
                    still = user_state.get(user_id) == "bulk_forward"
                    cnt = len(user_forward_list[user_id])
                if still and cnt > 0:
                    send(chat_id, f"✅ Collected: *{cnt}* emails.", forward_bulk_control())
            t = threading.Timer(2.5, show_finish_button)
            t.daemon = True; forward_timer[user_id] = t; t.start()
        return
    send(chat_id, "❓ Use /start to open the menu.", main_menu())

# ============================================================
# CALLBACK HANDLER
# ============================================================
def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    msg_id = cb["message"]["message_id"]
    user_id = cb["from"]["id"]
    data = cb.get("data", "")
    answer_callback(cb["id"])
    try: api("deleteMessage", chat_id=chat_id, message_id=msg_id)
    except Exception: pass
    if is_banned(user_id): return
    if data == "back":
        with state_lock:
            user_state[user_id] = ""
            user_forward_list[user_id] = []
        if user_id in forward_timer: forward_timer[user_id].cancel()
        send_or_photo(chat_id, cb, welcome_text(cb), main_menu()); return
    if data == "single":
        with state_lock: user_state[user_id] = ""
        send(chat_id, "⚡ *𝐒𝐈𝐍𝐆𝐋𝐄 𝐂𝐇𝐄𝐂𝐊*\nChoose type:", single_menu()); return
    if data == "s_normal":
        with state_lock: user_state[user_id] = "single_normal"
        send(chat_id, "🔎 *𝐍𝐎𝐑𝐌𝐀𝐋 𝐂𝐇𝐄𝐂𝐊*\nSend 1 email:", back_menu()); return
    if data == "s_forward":
        with state_lock: user_state[user_id] = "single_forward"
        send(chat_id, "📡 *𝐅𝐎𝐑𝐖𝐀𝐑𝐃 𝐂𝐇𝐄𝐂𝐊*\nSend/forward any Hit message:", back_menu()); return
    if data == "bulk":
        with state_lock: user_state[user_id] = ""
        send(chat_id, f"🚀 *𝐁𝐔𝐋𝐊 𝐂𝐇𝐄𝐂𝐊*\nLimit: *1-{BULK_LIMIT}* emails:", bulk_menu()); return
    if data == "b_normal":
        with state_lock: user_state[user_id] = "bulk_normal"
        send(chat_id, f"🔎 *𝐍𝐎𝐑𝐌𝐀𝐋 𝐁𝐔𝐋𝐊*\nSend 1-{BULK_LIMIT} emails (one per line):", back_menu()); return
    if data == "b_forward":
        with state_lock:
            user_state[user_id] = "bulk_forward"
            user_forward_list[user_id] = []
        send(chat_id,
             f"📡 *𝐅𝐎𝐑𝐖𝐀𝐑𝐃 𝐁𝐔𝐋𝐊*\nMax *{BULK_LIMIT}* emails.\n\nTap *𝐅𝐈𝐍𝐈𝐒𝐇 & 𝐂𝐇𝐄𝐂𝐊* when done.",
             forward_bulk_control()); return
    if data == "process_forward":
        if user_id in forward_timer: forward_timer[user_id].cancel()
        with state_lock:
            emails = user_forward_list.get(user_id, [])
            if not emails:
                send(chat_id, "❌ No emails collected.", forward_bulk_control()); return
            if len(emails) > BULK_LIMIT: emails = emails[:BULK_LIMIT]
            user_state[user_id] = ""
            user_forward_list[user_id] = []
        send(chat_id, f"🚀 Processing *{len(emails)}* emails...")
        threading.Thread(target=do_bulk_check, args=(chat_id, user_id, "user", emails), daemon=True).start(); return
    if data == "stats":
        user = cb.get("from", {})
        uid = user.get("id")
        username = f"@{user.get('username')}" if user.get("username") else "N/A"
        first_name = user.get("first_name", "N/A")
        with stats_lock: s = dict(user_stats[uid])
        u = get_user(uid) or {}
        tokens = u.get("tokens", 0)
        referrals = u.get("referrals", 0)
        total_earned = u.get("total_earned", 0)
        total_spent = u.get("total_spent", 0)
        last_bonus = u.get("last_bonus_date", "NEVER")
        admin_msgs = s.get("admin_msgs", 0)
        total_use = s.get("total_use", 0)
        text = (
            f"📊 *𝐌𝐘 𝐒𝐓𝐀𝐓𝐒*\n\n"
            f"👤 *𝐍𝐀𝐌𝐄:* {first_name}\n"
            f"🆔 *𝐔𝐈𝐃:* `{uid}`\n"
            f"📛 *𝐔𝐒𝐄𝐑:* {username}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💰 *𝐓𝐎𝐓𝐀𝐋 𝐓𝐎𝐊𝐄𝐍𝐒:* `{tokens}`\n"
            f"📈 *𝐓𝐎𝐓𝐀𝐋 𝐔𝐒𝐄:* `{total_use}`\n"
            f"🎁 *𝐓𝐎𝐓𝐀𝐋 𝐄𝐀𝐑𝐍𝐄𝐃:* `{total_earned}`\n"
            f"💸 *𝐓𝐎𝐓𝐀𝐋 𝐒𝐏𝐄𝐍𝐓:* `{total_spent}`\n"
            f"👥 *𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋𝐒:* `{referrals}`\n"
            f"📅 *𝐋𝐀𝐒𝐓 𝐁𝐎𝐍𝐔𝐒:* `{last_bonus}`\n"
            f"📩 *𝐓𝐄𝐗𝐓 𝐀𝐃𝐌𝐈𝐍:* `{admin_msgs}`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🔎 *𝐓𝐎𝐓𝐀𝐋 𝐂𝐇𝐄𝐂𝐊𝐒:* `{s['total']}`\n"
            f"✅ *𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄:* `{s['available']}`\n"
            f"❌ *𝐓𝐀𝐊𝐄𝐍:* `{s['taken']}`\n"
            f"⚠️ *𝐄𝐑𝐑𝐎𝐑:* `{s['failed']}`\n"
        )
        send(chat_id, text, back_menu()); return
    if data == "referral":
        uid = cb["from"]["id"]
        u = get_user(uid) or {}
        referrals = u.get("referrals", 0)
        bot_username = (api("getMe") or {}).get("result", {}).get("username", "YourBot")
        link = f"https://t.me/{bot_username}?start={uid}"
        text = (
            f"🎁 *𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋𝐒*\n\n"
            f"Invite friends and earn *{REFERRAL_REWARD} TOKENS* per signup.\n\n"
            f"🔗 *𝐘𝐎𝐔𝐑 𝐋𝐈𝐍𝐊:*\n`{link}`\n\n"
            f"👥 *𝐓𝐎𝐓𝐀𝐋 𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋𝐒:* `{referrals}`\n"
            f"💰 *𝐓𝐎𝐊𝐄𝐍𝐒 𝐄𝐀𝐑𝐍𝐄𝐃:* `{referrals * REFERRAL_REWARD}`\n\n"
            f"_Share this link. When they /start via it, you get tokens._"
        )
        kb = {"inline_keyboard": [
            [{"text": "🔗 𝐒𝐇𝐀𝐑𝐄 𝐋𝐈𝐍𝐊", "url": f"https://t.me/share/url?url={link}&text=Join%20ZYKSU%20Checker%20Bot"}],
            [{"text": "🔙 𝐁𝐀𝐂𝐊", "callback_data": "back"}]
        ]}
        send(chat_id, text, kb); return
    if data == "text_admin":
        with state_lock: user_state[user_id] = "text_admin"
        send(chat_id,
             "📩 *𝐓𝐄𝐗𝐓 𝐀𝐃𝐌𝐈𝐍*\n\nSend your message (text/photo/file/voice/video).\nIt will be delivered to Admin with your UID.\n\n❌ /start to cancel.",
             back_menu()); return
    if data == "howto":
        text = (
            f"📖 *𝐇𝐎𝐖 𝐓𝐎 𝐔𝐒𝐄 — 𝐙𝐘𝐊𝐒𝐔 𝐂𝐇𝐄𝐂𝐊𝐄𝐑 𝐁𝐎𝐓*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"*💰 𝐓𝐎𝐊𝐄𝐍𝐒*\n"
            f"• Every check costs *{CHECK_COST} TOKEN*\n"
            f"• Refer friends = +*{REFERRAL_REWARD} TOKENS* per signup\n"
            f"• *{DAILY_BONUS} DAILY BONUS* after 12:00 (auto-credited)\n"
            f"• *{DAILY_LEADERBOARD_BONUS} LEADERBOARD BONUS* for Top {LEADERBOARD_TOP_N} at midnight\n"
            f"• No tokens = no check\n"
            f"• Refund if network fails\n\n"
            f"*⚡ 𝐒𝐈𝐍𝐆𝐋𝐄 𝐂𝐇𝐄𝐂𝐊*\n"
            f"• *𝐍𝐎𝐑𝐌𝐀𝐋:* send 1 email directly\n"
            f"• *𝐅𝐎𝐑𝐖𝐀𝐑𝐃:* forward a Hit message\n"
            f"• Cooldown: {COOLDOWN}s\n\n"
            f"*🚀 𝐁𝐔𝐋𝐊 𝐂𝐇𝐄𝐂𝐊*\n"
            f"• Limit: *1 TO {BULK_LIMIT}* emails per run\n"
            f"• Cost = emails × {CHECK_COST} TOKEN\n\n"
            f"*🎁 𝐑𝐄𝐅𝐄𝐑𝐑𝐀𝐋𝐒*\n"
            f"• Each new user = +*{REFERRAL_REWARD} TOKENS* + 10 leaderboard pts\n\n"
            f"*🏆 𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃*\n"
            f"• Referral = 10 pts, Every check = 1 pt\n"
            f"• Top {LEADERBOARD_TOP_N} at midnight = +{DAILY_LEADERBOARD_BONUS} tokens\n\n"
            f"*✅ 𝐄𝐌𝐀𝐈𝐋 𝐅𝐎𝐑𝐌𝐀𝐓*\n"
            f"• Only `@hi2.in` and `@telegmail.com` allowed\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 {DEV_CREDIT} | 📢 {CHANNEL}"
        )
        send(chat_id, text, back_menu()); return

# ============================================================
# HEALTH SERVER
# ============================================================
def run_health_server():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers()
            self.wfile.write(b"OK")
        def log_message(self, *args): pass
    port = int(os.environ.get("PORT", 10000))
    try: HTTPServer(("0.0.0.0", port), H).serve_forever()
    except Exception as e: logger.error(f"health server: {e}")

# ============================================================
# MAIN
# ============================================================
def main():
    if not BOT_TOKEN:
        print("❌ BOT_TOKEN env var missing."); return
    load_db()
    if GH_GIST_ID and GH_TOKEN:
        gist_push({"users": users_db, "daily_leaderboard": daily_leaderboard})
    threading.Thread(target=_gist_pusher, daemon=True).start()
    threading.Thread(target=run_health_server, daemon=True).start()

    print("=" * 55); print(" ZYKSU CHECKER BOT — STARTED"); print("=" * 55)
    me = api("getMe")
    if not me or not me.get("ok"):
        print("❌ Invalid bot token."); return
    print(f"✓ Logged in as @{me['result']['username']}")
    print(f"✓ Admin UID: {ADMIN_CHAT_ID}")
    print(f"🎁 Daily bonus: {DAILY_BONUS} after {BONUS_HOUR}:00")
    print(f"🏆 Leaderboard: top {LEADERBOARD_TOP_N} get {DAILY_LEADERBOARD_BONUS} at midnight")

    threading.Thread(target=broadcast_message, daemon=True).start()
    start_bonus_scheduler()

    print("⏳ Polling updates...\n")
    offset = 0; consecutive_failures = 0
    while True:
        try:
            updates = api("getUpdates", offset=offset, timeout=25)
            if not updates or not updates.get("ok"):
                consecutive_failures += 1
                time.sleep(min(2 ** consecutive_failures, 30))
                if consecutive_failures > 10:
                    globals()['SESSION'] = make_session(); consecutive_failures = 0
                continue
            consecutive_failures = 0
            for upd in updates["result"]:
                offset = upd["update_id"] + 1
                try:
                    if "callback_query" in upd: handle_callback(upd["callback_query"])
                    elif "message" in upd: handle_message(upd["message"])
                except Exception as e:
                    logger.error(f"Update handler: {e}")
        except KeyboardInterrupt: break
        except Exception as e:
            logger.error(f"Main loop: {e}"); time.sleep(3)

if __name__ == "__main__":
    main()