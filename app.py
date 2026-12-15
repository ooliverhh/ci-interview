# ============================================================
# CI INTERVIEW ROOM — CUSTOMS INSPECTOR
# ============================================================

# ============================================================
# IMPORTS
# ============================================================

import json
import math
import os
import random
import re
import secrets
import sqlite3
import time
import urllib.request
import urllib.error
import base64
import hashlib
import hmac
import requests
from html import escape

from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import formataddr
from email.policy import SMTP

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import AuthorizedSession
from google.auth.exceptions import RefreshError, TransportError

from email_validator import validate_email, EmailNotValidError

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import stripe

from flask import (
    Flask,
    abort,
    g,
    redirect,
    render_template_string,
    request,
    session,
    send_file,
    send_from_directory,
    url_for,
    flash,
)

from werkzeug.security import generate_password_hash, check_password_hash


# ============================================================
# APPLICATION CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parent

DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT))).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB = Path(os.getenv("DB_PATH", str(DATA_DIR / "ci_shop.sqlite3"))).resolve()
DB.parent.mkdir(parents=True, exist_ok=True)


# ============================================================
# STORAGE DIRECTORIES
# ============================================================

AUDIO_DIR = DATA_DIR / "audio"
PROOF_DIR = DATA_DIR / "proofs"
QR_DIR = DATA_DIR / "qr"
VIDEO_DIR = DATA_DIR / "videos"
BACKUP_DIR = DATA_DIR / "backups"
EXTRA = ROOT / "ci_extra_questions.json"

for directory in (AUDIO_DIR, PROOF_DIR, QR_DIR, VIDEO_DIR, BACKUP_DIR):
    directory.mkdir(parents=True, exist_ok=True)


# ============================================================
# WEBSITE SETTINGS
# ============================================================

BASE = os.getenv("BASE_URL", "http://127.0.0.1:5000").strip().rstrip("/")
HK = timezone(timedelta(hours=8))
PRICE = 9900  # HK$99.00


# ============================================================
# ADMINISTRATOR CONFIGURATION
# ============================================================

ADMIN_USER = os.getenv("ADMIN_USER", "admin").strip().casefold()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")


# ============================================================
# AI QUESTION GENERATION
# ============================================================

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()


# ============================================================
# STRIPE PAYMENT
# ============================================================

STRIPE_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
STRIPE_ENABLED = bool(STRIPE_KEY and WEBHOOK_SECRET)

stripe.api_key = STRIPE_KEY
LIVE = STRIPE_KEY.startswith("sk_live_")

if LIVE and not BASE.startswith("https://"):
    raise RuntimeError("Live Stripe payments require HTTPS BASE_URL.")


# ============================================================
# APPLICATION SECRET
# ============================================================

APP_SECRET = os.getenv("APP_SECRET", "")

if len(APP_SECRET) < 32:
    raise RuntimeError("APP_SECRET must contain at least 32 characters.")


# ============================================================
# GOOGLE GMAIL API CONFIGURATION
# ============================================================

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REFRESH_TOKEN = os.getenv("GOOGLE_REFRESH_TOKEN", "").strip()
GMAIL_SENDER = os.getenv("GMAIL_SENDER", "").strip()


# ============================================================
# GMAIL API ENDPOINTS
# ============================================================

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
GMAIL_TOKEN_URI = "https://oauth2.googleapis.com/token"
GMAIL_SEND_ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
GMAIL_TIMEOUT = 15
GMAIL_DISPLAY_NAME = "CI 面試練習室"


# ============================================================
# ADMIN EMAIL CONFIGURATION
# ============================================================

ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip() or GMAIL_SENDER

PAYMENT_EMAIL_ENABLED = os.getenv("PAYMENT_EMAIL_ENABLED", "true").strip().lower() in (
    "true", "1", "yes", "on"
)

FPS_UPLOAD_EMAIL_ENABLED = os.getenv("FPS_UPLOAD_EMAIL_ENABLED", "true").strip().lower() in (
    "true", "1", "yes", "on"
)

PAYMENT_EMAIL_EXECUTOR = ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="payment-email"
)


# ============================================================
# SUPPORT EMAIL CONFIGURATION
# ============================================================

SUPPORT_EMAIL = (
    os.getenv("SUPPORT_EMAIL", "admin@dsinterviewroom.com").strip()
    or "admin@dsinterviewroom.com"
)

try:
    SUPPORT_EMAIL = validate_email(
        SUPPORT_EMAIL, check_deliverability=False, allow_smtputf8=False
    ).normalized
    print(f"[SUPPORT EMAIL] Support contact: {SUPPORT_EMAIL}", flush=True)
except EmailNotValidError:
    print("[SUPPORT EMAIL ERROR] Invalid support email address.", flush=True)
    SUPPORT_EMAIL = "admin@dsinterviewroom.com"


# ============================================================
# ADMIN EMAIL VALIDATION
# ============================================================

if ADMIN_EMAIL:
    try:
        ADMIN_EMAIL = validate_email(
            ADMIN_EMAIL, check_deliverability=False, allow_smtputf8=False
        ).normalized
        print("[PAYMENT EMAIL] Admin email configured.", flush=True)
    except EmailNotValidError:
        print("[PAYMENT EMAIL ERROR] Invalid administrator email address.", flush=True)
        ADMIN_EMAIL = ""
else:
    print("[PAYMENT EMAIL ERROR] Administrator email not configured.", flush=True)


# ============================================================
# GMAIL CONFIGURATION VALIDATION
# ============================================================

EMAIL_CONFIG = {
    "GOOGLE_CLIENT_ID": GOOGLE_CLIENT_ID,
    "GOOGLE_CLIENT_SECRET": GOOGLE_CLIENT_SECRET,
    "GOOGLE_REFRESH_TOKEN": GOOGLE_REFRESH_TOKEN,
    "GMAIL_SENDER": GMAIL_SENDER,
}

MISSING_EMAIL_CONFIG = [name for name, value in EMAIL_CONFIG.items() if not value]
EMAIL_ENABLED = not MISSING_EMAIL_CONFIG

GMAIL_SENDER_VALID = False
if GMAIL_SENDER:
    try:
        sender_result = validate_email(
            GMAIL_SENDER, check_deliverability=False, allow_smtputf8=False
        )
        GMAIL_SENDER = sender_result.normalized
        GMAIL_SENDER_VALID = True
    except EmailNotValidError:
        GMAIL_SENDER_VALID = False
        EMAIL_ENABLED = False


# ============================================================
# EMAIL VERIFICATION SETTINGS
# ============================================================

EMAIL_CODE_EXPIRY = 600
EMAIL_CODE_COOLDOWN = 60
EMAIL_MAX_ATTEMPTS = 5
EMAIL_HOURLY_LIMIT = 5
EMAIL_GLOBAL_HOURLY_LIMIT = 100


# ============================================================
# EMAIL SERVICE STARTUP DIAGNOSTICS
# ============================================================

print("=" * 60, flush=True)
print("[SYSTEM] CI Interview Room application starting.", flush=True)

if EMAIL_ENABLED:
    print("[EMAIL] Gmail configuration present.", flush=True)
    print("[EMAIL] Automatic verification service enabled.", flush=True)
    print("[EMAIL] Registration verification enabled.", flush=True)
    print("[EMAIL] Password reset verification enabled.", flush=True)
    print("[EMAIL] Existing account email linking enabled.", flush=True)
    print("[EMAIL] Gmail authorization will be checked during email submission.", flush=True)
else:
    print("[EMAIL ERROR] Gmail service is disabled.", flush=True)
    if MISSING_EMAIL_CONFIG:
        print("[EMAIL ERROR] Missing environment variables: " + ", ".join(MISSING_EMAIL_CONFIG), flush=True)
    if GMAIL_SENDER and not GMAIL_SENDER_VALID:
        print("[EMAIL ERROR] GMAIL_SENDER format is invalid.", flush=True)

print(f"[EMAIL] Verification expiry: {EMAIL_CODE_EXPIRY // 60} minutes.", flush=True)
print(f"[EMAIL] Request cooldown: {EMAIL_CODE_COOLDOWN} seconds.", flush=True)
print("=" * 60, flush=True)


# ============================================================
# INTERVIEW PLAN
# ============================================================

PLAN = [
    ("intro", "自我介紹", 1, 180),
    ("personal", "個人題", 2, 120),
    ("situation", "情景題", 2, 240),
    ("news", "時事題", 1, 240),
    ("department", "部門題", 2, 180),
    ("national", "國情題", 1, 180),
]

TOTAL = sum(count * seconds for _, _, count, seconds in PLAN)
QUESTION_COUNT = sum(count for _, _, count, _ in PLAN)
SECTIONS = {key: label for key, label, _, _ in PLAN}


# ============================================================
# FLASK APPLICATION  (MUST COME BEFORE ANY @app DECORATOR)
# ============================================================

app = Flask(__name__, static_folder=None)

app.config.update(
    SECRET_KEY=APP_SECRET,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=BASE.startswith("https://"),
    MAX_CONTENT_LENGTH=105 * 1024 * 1024,
)


# ============================================================
# FILE UPLOAD LIMITS
# ============================================================

VIDEO_LIMIT = 100 * 1024 * 1024
FILE_LIMIT = 15 * 1024 * 1024


# ============================================================
# CONTEXT PROCESSOR  (after app exists)
# ============================================================

@app.context_processor
def inject_support_email():
    return {
        "support_email": SUPPORT_EMAIL,
        "current_year": datetime.now(HK).year,
        "support_hours": setting("support_hours"),
        "support_response_time": setting("support_response_time"),
    }


# ============================================================
# DATABASE
# ============================================================

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB, timeout=30)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
        g.db.execute("PRAGMA busy_timeout=30000")
    return g.db


@app.teardown_appcontext
def close_db(error=None):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def one(sql, args=()):
    return db().execute(sql, args).fetchone()


def all_rows(sql, args=()):
    return db().execute(sql, args).fetchall()


# ============================================================
# SETTINGS HELPERS
# ============================================================

def setting(key, default=""):
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else default


def save_setting(key, value):
    db().execute(
        """
        INSERT INTO settings(key,value) VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """,
        (key, str(value)),
    )


def get_support_email():
    configured = setting("support_email", "").strip()
    if configured:
        try:
            return validate_email(
                configured, check_deliverability=False, allow_smtputf8=False
            ).normalized
        except EmailNotValidError:
            pass
    return SUPPORT_EMAIL


# ============================================================
# JSON ENCODING
# ============================================================

def encode(value):
    return json.dumps(value, ensure_ascii=False)


def parse_follow(raw):
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (ValueError, TypeError):
        pass
    return [line.strip() for line in str(raw).splitlines() if line.strip()]


# ============================================================
# PRIVACY POLICY TEMPLATE
# ============================================================

PRIVACY_TEMPLATE = """
<!doctype html>
<html lang="zh-HK">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>私隱政策 · CI 面試練習室</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI",
         "PingFang HK", "Microsoft JhengHei", sans-serif;
         line-height: 1.7; color:#1f2937; background:#f8fafc; margin:0; padding:0; }
  .wrap { max-width:820px; margin:0 auto; padding:40px 20px 80px; }
  .card { background:#fff; border-radius:12px; padding:32px 28px;
          box-shadow:0 2px 12px rgba(0,0,0,.06); }
  h1 { font-size:1.75rem; margin:0 0 8px; color:#0f172a; }
  .updated { color:#64748b; font-size:.9rem; margin-bottom:28px; }
  h2 { font-size:1.15rem; margin:32px 0 10px; color:#0f172a;
       border-bottom:1px solid #e2e8f0; padding-bottom:6px; }
  p, li { margin:8px 0; }
  ul { padding-left:22px; }
  a { color:#2563eb; }
  .contact-box { background:#f1f5f9; border-left:4px solid #2563eb;
                 padding:16px 18px; border-radius:6px; margin-top:12px; }
  .contact-box p { margin:4px 0; }
  .back { display:inline-block; margin-top:32px; color:#2563eb;
          text-decoration:none; }
  .back:hover { text-decoration:underline; }
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>私隱政策</h1>
    <p class="updated">最後更新：{{ updated }}</p>

    <p>本私隱政策說明「CI 面試練習室」（下稱「本網站」）如何收集、使用、儲存及保護你的個人資料。使用本網站即表示你同意本政策所述做法。</p>

    <h2>1. 我們收集的資料</h2>
    <ul>
      <li><strong>帳戶資料：</strong>姓名、電郵地址、密碼（以雜湊形式儲存）。</li>
      <li><strong>使用資料：</strong>練習紀錄、作答文字、錄音檔案、評分及評語。</li>
      <li><strong>付款資料：</strong>付款證明檔案、金額、備註。</li>
      <li><strong>技術資料：</strong>IP 地址、瀏覽器類型、存取時間。</li>
    </ul>

    <h2>2. 我們如何使用你的資料</h2>
    <ul>
      <li>提供及改善本網站的面試練習服務。</li>
      <li>處理付款、核對付款證明及開通使用權限。</li>
      <li>發送帳戶驗證碼、密碼重設連結及付款通知。</li>
      <li>回覆你的查詢及支援請求。</li>
      <li>偵測及防止欺詐、濫用或安全事件。</li>
    </ul>

    <h2>3. 資料儲存及安全</h2>
    <ul>
      <li>資料儲存於本網站伺服器上的 SQLite 資料庫。</li>
      <li>密碼以 werkzeug 雜湊儲存，我們無法讀取你的明文密碼。</li>
      <li>錄音及付款證明檔案儲存於受限制的目錄，僅授權人員可存取。</li>
      <li>我們採取合理技術及管理措施保護資料，但無法保證互聯網傳輸絕對安全。</li>
    </ul>

    <h2>4. 資料分享</h2>
    <p>我們不會出售你的個人資料。我們僅在以下情況分享資料：</p>
    <ul>
      <li>與服務供應商（例如 Stripe、Gmail API）分享，以完成付款或發送電郵。</li>
      <li>應法律要求或執法機關的合法請求。</li>
      <li>為保護本網站、用戶或公眾的權利及安全。</li>
    </ul>

    <h2>5. 你的權利</h2>
    <ul>
      <li>查閱、更正或刪除你的個人資料。</li>
      <li>撤回同意（可能影響服務提供）。</li>
      <li>要求我們說明資料使用方式。</li>
    </ul>
    <p>如需行使上述權利，請透過下方支援電郵聯絡我們。</p>

    <h2>6. 資料保留</h2>
    <ul>
      <li>帳戶資料：保留至你要求刪除帳戶為止。</li>
      <li>練習紀錄及錄音：保留至你要求刪除或帳戶終止後 12 個月。</li>
      <li>付款證明：依稅務及會計要求保留。</li>
    </ul>

    <h2>7. Cookies</h2>
    <p>本網站使用必要的 session cookie 維持登入狀態。我們不使用第三方廣告 cookie。</p>

    <h2>8. 兒童私隱</h2>
    <p>本網站不針對 16 歲以下人士。如你認為我們無意中收集了兒童資料，請聯絡我們刪除。</p>

    <h2>9. 政策更新</h2>
    <p>我們可能不時更新本政策。更新後會在本頁顯示最新日期。重大變更會透過網站公告或電郵通知。</p>

    <h2>10. 聯絡我們</h2>
    <div class="contact-box">
      {% if support_email %}
      <p><strong>支援電郵：</strong>
        <a href="mailto:{{ support_email }}">{{ support_email }}</a>
      </p>
      {% else %}
      <p><strong>支援電郵：</strong>暫未設定，請稍後再試。</p>
      {% endif %}
      {% if support_hours %}
      <p><strong>支援時間：</strong>{{ support_hours }}</p>
      {% endif %}
      {% if support_response_time %}
      <p><strong>回覆時間：</strong>{{ support_response_time }}</p>
      {% endif %}
    </div>

    <a class="back" href="/">← 返回首頁</a>
  </div>
</div>
</body>
</html>
"""


# ============================================================
# PRIVACY ROUTE
# ============================================================

@app.route("/privacy")
def privacy():
    return render_template_string(
        PRIVACY_TEMPLATE,
        support_email=get_support_email(),
        support_hours=setting("support_hours"),
        support_response_time=setting("support_response_time"),
        updated=setting("privacy_updated", "2026-01-01"),
    )


# ============================================================
# HEALTH CHECK (useful for Render)
# ============================================================

@app.route("/healthz")
def healthz():
    return "ok", 200


# ============================================================
# DATABASE INITIALIZATION
# ============================================================




# ============================================================
# CI INTERVIEW ROOM
# HONG KONG CUSTOMS INSPECTOR QUESTION BANK
# TOTAL: 150 QUESTIONS
# ============================================================

def q(
    section,
    question,
    answer,
    follow=None,
    framework="",
    published="",
    source=""
):
    return {
        "section": section,
        "question": question.strip(),
        "answer": answer.strip(),
        "follow": follow or [],
        "framework": framework.strip(),
        "published": published,
        "source": source,
    }


BANK = [

# ============================================================
# SECTION: INTRO (原 5 题 + 新增 8 题 = 13 题)
# ============================================================

{'section': 'intro',
 'question': '請用廣東話介紹自己，並分享一段令你決定投考海關督察嘅經歷。',
 'answer': '各位長官早晨，我叫［姓名］，畢業於［大學及學系］，\n'
           '現時從事［工作］，主要負責［具體職責］。\n'
           '\n'
           '過去嘅工作令我培養咗一個習慣，就係遇到問題時，\n'
           '唔會急於接受表面解釋，而係先了解事實，再作判斷。\n'
           '\n'
           '例如有一次［真實事件］，當時我負責［責任］。\n'
           '我發現［問題］，於是主動核對相關資料，\n'
           '同其他同事協調，並向主管提出處理建議。\n'
           '最後［真實結果］。\n'
           '\n'
           '呢次經歷令我明白，做一個負責任嘅人，\n'
           '除咗要完成自己嘅工作，亦要考慮決定對其他人嘅影響。\n'
           '\n'
           '我選擇投考香港海關，係因為部門嘅工作由邊境管制、\n'
           '保障稅收，到保障消費者及知識產權，\n'
           '都直接影響香港市民同守法商戶。\n'
           '\n'
           '至於選擇督察職位，係因為我希望除咗參與前線工作，\n'
           '亦可以承擔管理團隊、培訓同事同作出判斷嘅責任。\n'
           '\n'
           '如果有機會加入海關，我會由基本功學起，\n'
           '尊重有經驗嘅同事，透過持續學習建立專業能力，\n'
           '逐步成為一位公平、可靠、有承擔嘅海關督察。\n'
           '\n'
           '多謝各位長官。',
 'follow': ['你所講嘅經歷，邊個決定係你自己作出？', '你認為自己仲欠缺邊項督察能力？', '點解呢段經歷令你選擇海關，而唔係其他部門？'],
 'framework': '【四段式自我介紹】\n1. 個人背景及工作職責\n2. 真實經歷及個人貢獻\n3. 香港海關的工作及投考動機\n4. 督察責任及長遠發展',
 'published': '',
 'source': ''},

{'section': 'intro',
 'question': 'Please introduce yourself and explain why you want to become an Inspector of Customs and Excise.',
 'answer': 'Good morning, members of the interview panel.\n'
           '\n'
           'My name is [name]. I graduated from [university]\n'
           'with a degree in [subject], and I currently work\n'
           'as a [position].\n'
           '\n'
           'My experience has taught me the importance of\n'
           'checking facts, communicating clearly and taking\n'
           'responsibility for decisions.\n'
           '\n'
           'For example, during [real situation], I was responsible\n'
           'for [task]. When I discovered [problem], I reviewed\n'
           'the available information, consulted the appropriate\n'
           'people and recommended [action].\n'
           '\n'
           'The outcome was [actual result]. More importantly,\n'
           'I learned that effective leadership involves listening\n'
           'to others while remaining accountable for the final decision.\n'
           '\n'
           'I am interested in Hong Kong Customs because its work\n'
           'connects public safety with the integrity of international\n'
           'trade. Protecting consumers and legitimate businesses\n'
           'is a responsibility that I find particularly meaningful.\n'
           '\n'
           'I am applying for the Inspector position because I want\n'
           'to develop the ability to supervise a team, support\n'
           'colleagues and maintain professional standards.\n'
           '\n'
           'I understand that I still have a great deal to learn.\n'
           'If selected, I will approach my training with discipline,\n'
           'humility and a willingness to improve.\n'
           '\n'
           'Thank you.',
 'follow': ['What was the most difficult part of your decision?',
            'How would your colleagues describe your leadership?',
            'Which Customs responsibility interests you most?'],
 'framework': '【Introduction Framework】\nBackground → Evidence → Motivation → Leadership → Commitment',
 'published': '',
 'source': ''},

{'section': 'intro',
 'question': '請用普通話介紹自己，並說明你希望加入香港海關的原因。',
 'answer': '各位考官，早上好。我叫［姓名］，\n'
           '目前從事［工作］，主要負責［工作內容］。\n'
           '\n'
           '過去的學習和工作經歷，讓我逐漸建立了\n'
           '分析問題、核實資料和協調團隊的能力。\n'
           '\n'
           '其中一次令我印象深刻的經歷是［真實事例］。\n'
           '當時，我需要在有限的時間內處理［問題］。\n'
           '我首先確認了相關資料，然後與同事商討可行方案，\n'
           '並主動承擔［個人責任］，最終［實際結果］。\n'
           '\n'
           '這次經歷讓我體會到，良好的判斷力不僅在於\n'
           '迅速作出決定，更在於決定是否有充分的事實依據。\n'
           '\n'
           '香港海關肩負保障社會利益、維護公平營商環境\n'
           '及便利合法貿易等責任。\n'
           '我希望能夠將自己的分析和溝通能力應用在公共服務上。\n'
           '\n'
           '我選擇投考海關督察，是因為我願意承擔團隊管理、\n'
           '工作監督和人員培訓方面的責任。\n'
           '\n'
           '如果有機會加入香港海關，\n'
           '我會認真接受培訓，虛心向同事學習，\n'
           '並以誠信和專業態度服務市民。\n'
           '\n'
           '謝謝各位考官。',
 'follow': ['你認為自己最大的優勢是甚麼？', '你如何適應紀律部隊的工作環境？', '請分享一次你需要承擔責任的經歷。'],
 'framework': '【普通話自我介紹】\n個人背景 → 工作經歷 → 個人能力 → 投考動機 → 發展目標',
 'published': '',
 'source': ''},

{'section': 'intro',
 'question': '如果只得一分鐘，你會點樣向我哋介紹自己？',
 'answer': '長官，我叫［姓名］，現時係［職位］，\n'
           '主要負責［工作內容］。\n'
           '\n'
           '我認為自己最適合海關督察嘅特質，\n'
           '係能夠喺時間壓力下保持冷靜同有條理。\n'
           '\n'
           '例如［真實事例］，我透過［具體行動］，\n'
           '協助團隊完成［結果］。\n'
           '\n'
           '我希望加入香港海關，因為我認同部門\n'
           '保障社會利益同維護公平商貿環境嘅工作。\n'
           '\n'
           '我亦希望透過督察崗位，\n'
           '逐步建立帶領團隊同承擔決策責任嘅能力。',
 'follow': ['一分鐘版本你刻意刪走咗啲咩？', '你最想考官記得你邊個特點？', '有咩例子可以支持你嘅講法？'],
 'framework': '背景15秒 → 事例25秒 → 動機及展望20秒',
 'published': '',
 'source': ''},

{'section': 'intro',
 'question': 'Introduce yourself without mentioning your academic qualifications.',
 'answer': 'Good morning. My name is [name].\n'
           '\n'
           'I would describe myself as someone who takes ownership\n'
           'of problems and enjoys helping a team work more effectively.\n'
           '\n'
           'During [real experience], I noticed that [problem].\n'
           'Rather than waiting for someone else to resolve it,\n'
           'I took responsibility for [action] and coordinated\n'
           'with [people involved].\n'
           '\n'
           'This resulted in [actual outcome].\n'
           '\n'
           'The experience strengthened my interest in a career\n'
           'where sound judgement, integrity and teamwork are essential.\n'
           '\n'
           'I believe the Inspector role in Hong Kong Customs\n'
           'would allow me to develop these qualities while\n'
           'contributing to the community.',
 'follow': ['What did you personally contribute?',
            'What would you do differently?',
            'Why is integrity particularly important in Customs?'],
 'framework': 'Personal qualities → Evidence → Reflection → Customs motivation',
 'published': '',
 'source': ''},

{'section': 'intro',
 'question': '你點樣用三個詞語形容自己？請舉例說明。',
 'answer': '長官，我會用三個詞語形容自己：有條理、肯承擔、識聽意見。\n\n'
           '有條理：喺［工作崗位］，我負責［任務］時，會先訂立步驟同時間表，'
           '確保唔會遺漏重要事項。\n\n'
           '肯承擔：有一次［真實事件］，雖然唔係我直接造成，'
           '但我主動跟進同處理，最後［結果］。\n\n'
           '識聽意見：我曾經［事例］，當時同事提出唔同看法，'
           '我聽完之後調整咗做法，效果更好。\n\n'
           '我認為督察需要同時具備呢三種特質。',
 'follow': ['哪個詞語最難證明？', '同事會同意你嘅自我評價嗎？', '有冇例子顯示你唔夠有條理？'],
 'framework': '三個特質 → 各配一個真實例子 → 連結督察角色',
 'published': '', 'source': ''},

{'section': 'intro',
 'question': '請分享一次你喺團隊中唔係領導角色，但仍然發揮影響力嘅經歷。',
 'answer': '長官，我曾經喺［真實情境］中，雖然唔係正式負責人，'
           '但留意到［問題］。\n\n'
           '我冇等到有人指示，而是主動向負責同事提出［具體建議］，'
           '並協助［行動］。\n\n'
           '最後［結果］。\n\n'
           '呢次經歷令我明白，影響力唔一定來自職位，'
           '而係來自願意觀察、提出同協作。\n\n'
           '我認為督察也需要喺唔同層面發揮影響力，'
           '而唔係只靠職級指揮。',
 'follow': ['如果負責同事唔接受你嘅建議呢？', '你點判斷幾時應該出聲？', '呢個經驗點樣應用喺督察工作？'],
 'framework': '情境 → 主動觀察 → 具體行動 → 結果 → 反思',
 'published': '', 'source': ''},

{'section': 'intro',
 'question': 'Introduce a time you had to learn a new skill quickly. How did you approach it?',
 'answer': 'In [real situation], I was asked to [task] within [timeframe],\n'
           'but I had no prior experience in [skill].\n\n'
           'I broke the skill down into core components, identified\n'
           'the most critical part, and sought guidance from [person].\n\n'
           'I practised [specific method] and reviewed my progress\n'
           'against [standard].\n\n'
           'Within [time], I was able to [actual outcome].\n\n'
           'I learned that rapid learning requires prioritisation,\n'
           'not trying to master everything at once.\n\n'
           'I believe this approach would help me during the\n'
           'Inspector training programme.',
 'follow': ['What was the hardest part to learn?', 'How did you know you were ready?', 'What would you do differently?'],
 'framework': 'Situation → Decomposition → Guidance → Practice → Outcome → Application',
 'published': '', 'source': ''},

{'section': 'intro',
 'question': '你點解認為自己適合做紀律部隊工作？',
 'answer': '長官，我認為紀律部隊工作要求嘅特質，'
           '同我過去嘅經歷有幾方面吻合。\n\n'
           '第一，我習慣遵守程序同期限。\n'
           '喺［工作］中，我需要按［規則/標準］完成任務，'
           '並對結果負責。\n\n'
           '第二，我能夠喺壓力下保持冷靜。\n'
           '例如［真實事件］，當時［壓力來源］，'
           '我透過［方法］維持工作效率。\n\n'
           '第三，我重視團隊合作。\n'
           '我明白紀律部隊嘅工作唔係個人表現，'
           '而係整體運作。\n\n'
           '我唔會假設自己已經完全具備所有條件，'
           '但我願意接受訓練同紀律要求。',
 'follow': ['你最大的不足是什麼？', '你有冇試過喺壓力下判斷失誤？', '紀律部隊最吸引你同最令你卻步嘅分別係咩？'],
 'framework': '特質對應 → 三個例子 → 謙虛態度',
 'published': '', 'source': ''},

{'section': 'intro',
 'question': '請用一分鐘說明你點解唔選擇私人機構，而選擇投考海關督察。',
 'answer': '長官，我唔係否定私人機構嘅價值，'
           '而係我對自己嘅職業方向有更清晰嘅理解。\n\n'
           '喺私人機構工作期間，我累積咗［能力］，'
           '但同時發現自己更希望工作成果直接服務社會。\n\n'
           '香港海關嘅工作涉及保障消費者、'
           '維護公平貿易同邊境安全，'
           '呢啲責任對我而言更有意義。\n\n'
           '督察職位亦提供團隊管理同決策責任嘅發展空間，'
           '呢個係我希望長期投入嘅方向。\n\n'
           '我明白薪酬同穩定係考慮因素，'
           '但唔係我選擇海關嘅唯一原因。',
 'follow': ['私人機構有咩地方你唔想放棄？', '你點證明自己唔係一時衝動？', '如果私人機構升職加薪，你會點揀？'],
 'framework': '承認私人經驗 → 職業反思 → 海關意義 → 督察發展',
 'published': '', 'source': ''},

{'section': 'intro',
 'question': 'What is one misconception people often have about Customs officers, and what is the reality?',
 'answer': 'A common misconception is that Customs work is mainly\n'
           'about checking luggage at the airport.\n\n'
           'In reality, Hong Kong Customs is responsible for a much\n'
           'wider range of work, including revenue protection,\n'
           'anti-smuggling, anti-narcotics, intellectual property\n'
           'protection and consumer protection.\n\n'
           'For example, the Department monitors money service\n'
           'operators and precious metals dealers, and works on\n'
           'trade facilitation through digital services.\n\n'
           'I think the misconception exists because frontline\n'
           'passenger clearance is the most visible part of the work.\n\n'
           'As an Inspector, I would want my team to understand\n'
           'the full scope of the Department\'s responsibilities\n'
           'so that they can explain it accurately to the public.',
 'follow': ['Why does this misconception matter?', 'How would you correct it?', 'Which function is most overlooked?'],
 'framework': 'Misconception → Reality → Example → Explanation → Inspector role',
 'published': '', 'source': ''},

{'section': 'intro',
 'question': '你過去有冇試過失敗？你點樣處理？',
 'answer': '長官，我有試過失敗。\n\n'
           '有一次［真實事件］，我負責［任務］，'
           '但因為［原因］，最終［負面結果］。\n\n'
           '我冇將責任推俾其他人，'
           '而係先確認問題出喺邊，'
           '然後向受影響人士交代，'
           '並提出補救方案。\n\n'
           '事後我調整咗［做法］，'
           '喺之後類似情況中冇再出現同樣問題。\n\n'
           '我認為失敗本身唔可怕，'
           '最重要係唔隱瞞、唔重犯，'
           '並將經驗轉化為改進。',
 'follow': ['你當時有冇即時承認錯誤？', '如果有人因為你嘅失敗受影響呢？', '你點確保唔會重犯？'],
 'framework': '失敗事例 → 承擔 → 補救 → 調整 → 反思',
 'published': '', 'source': ''},

{'section': 'intro',
 'question': '請說明你點樣理解「執法為民」呢個概念。',
 'answer': '長官，我理解「執法為民」唔係口號，'
           '而係執法工作嘅目的同約束。\n\n'
           '目的方面，執法係為咗保障市民安全、'
           '維護公平環境同保護合法權益。\n\n'
           '約束方面，執法者需要依法行事、'
           '保持公正同尊重程序，'
           '唔可以因為擁有權力就隨意決定。\n\n'
           '例如喺處理旅客申報問題時，'
           '督察需要確保同事既嚴格執行規定，'
           '亦要向對方清楚解釋原因同權利。\n\n'
           '我認為「為民」同「依法」唔係對立，'
           '而係相輔相成。',
 'follow': ['如果市民唔理解法例呢？', '執法效率同市民感受有衝突時點處理？', '你點樣確保下屬明白呢個概念？'],
 'framework': '概念拆解 → 目的 → 約束 → 例子 → 統一性',
 'published': '', 'source': ''},

# ============================================================
# SECTION: PERSONAL (原 17 题 + 新增 18 题 = 35 题)
# ============================================================

{'section': 'personal',
 'question': '點解你想加入香港海關？點解要做督察？',
 'answer': '長官，我投考香港海關主要有兩個原因。\n'
           '\n'
           '第一，我認同海關嘅工作價值。\n'
           '例如打擊冒牌貨品，既可以保障消費者，\n'
           '亦可以保障正當經營嘅商戶。\n'
           '而便利合法貿易，亦有助維持香港嘅商貿競爭力。\n'
           '\n'
           '第二，我希望承擔團隊管理責任。\n'
           '過去我曾經喺［真實經驗］負責協調同事，\n'
           '當時我需要了解各人能力、安排工作，\n'
           '並跟進最終結果。\n'
           '\n'
           '呢段經歷令我發現，我對帶領團隊、\n'
           '處理分歧同改善工作流程有興趣。\n'
           '\n'
           '我明白投考督察並唔代表一開始就具備所有能力。\n'
           '相反，我需要接受專業培訓，\n'
           '學習部門程序同管理技巧，\n'
           '先可以有效履行督察嘅責任。',
 'follow': ['如果只可以揀一個原因，你會揀邊個？', '你對海關邊項工作最有興趣？', '你認為自己有咩領導潛質？'],
 'framework': '部門使命 → 個人經歷 → 督察責任 → 學習計劃',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你有冇投考其他紀律部隊？如果同時獲聘，你會點揀？',
 'answer': '長官，我有［按實際情況回答］。\n'
           '\n'
           '我認為考慮唔同公共服務職位，\n'
           '可以令自己更加清楚了解各部門嘅工作，\n'
           '亦有助作出負責任嘅職業選擇。\n'
           '\n'
           '對我而言，香港海關最吸引嘅地方，\n'
           '係工作同時涉及邊境管制、知識產權、\n'
           '消費者保障同商貿發展。\n'
           '\n'
           '如果同時獲得不同聘任，\n'
           '我會根據自己真正嘅職業方向作決定。\n'
           '如果海關督察係我嘅首選，\n'
           '原因會係［個人原因及真實經歷］，\n'
           '而唔係單純比較薪酬。',
 'follow': ['其他部隊有咩地方吸引你？', '你會點樣作出最終決定？', '點樣證明你對海關有長遠承諾？'],
 'framework': '如實回答 → 尊重其他職位 → 個人選擇準則 → 明確立場',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '點解你報考海關督察，而唔係關員？',
 'answer': '長官，我認為關員同督察都係海關團隊重要嘅一部分，\n'
           '兩者嘅分別主要在於工作責任同管理要求。\n'
           '\n'
           '我希望投考督察，係因為我對團隊管理、\n'
           '工作協調同承擔判斷責任有興趣。\n'
           '\n'
           '過往我曾經［真實管理或協調經歷］，\n'
           '當中學識咗點樣聽取意見、\n'
           '按隊員能力分配工作同跟進進度。\n'
           '\n'
           '不過，我明白督察唔可以只識分配工作，\n'
           '亦需要了解前線實際困難。\n'
           '所以如果獲聘，我會尊重關員嘅專業經驗，\n'
           '同團隊一齊完成工作。',
 'follow': ['如果資深關員比你更加熟悉工作，你點帶領佢？', '你有冇低估前線工作嘅難度？', '督察最重要嘅管理責任係咩？'],
 'framework': '尊重兩個職級 → 比較責任 → 個人能力 → 謙虛學習',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '如果海關督察同關員都取錄你，你會點選擇？',
 'answer': '長官，如果兩個職位都獲聘，\n'
           '而我嘅職業目標係督察，我會選擇督察職位。\n'
           '\n'
           '原因係我希望參與前線工作之餘，\n'
           '亦承擔人員管理、工作監督同協調責任。\n'
           '\n'
           '我會尊重關員嘅工作，\n'
           '因為督察嘅決定需要建立喺前線實際情況之上。\n'
           '如果唔了解同事面對嘅困難，\n'
           '就好難作出有效嘅工作安排。\n'
           '\n'
           '所以我選擇督察，係基於責任同職業方向，\n'
           '唔係認為其他職級冇價值。',
 'follow': ['如果只有關員取錄你呢？', '你會唔會由關員做起？', '管理能力可以點樣培養？'],
 'framework': '選擇 → 理由 → 尊重團隊 → 職業方向',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你係咪因為政府工穩定、人工高先投考海關？',
 'answer': '長官，薪酬同工作穩定性係選擇職業時\n'
           '合理嘅考慮因素，我唔會否認。\n'
           '\n'
           '但如果只係追求穩定，\n'
           '其實都有其他工作可以選擇，\n'
           '而且未必需要面對輪班、紀律要求同前線壓力。\n'
           '\n'
           '我選擇香港海關，\n'
           '主要係因為［具體投考動機］。\n'
           '例如我過去接觸過［真實經驗］，\n'
           '令我對保障消費者同維護公平交易產生興趣。\n'
           '\n'
           '我亦明白呢份工作需要承擔相應責任，\n'
           '所以投考前已經了解工作性質，\n'
           '並作出［實際準備］。',
 'follow': ['如果私人市場提供更高薪酬，你會點揀？', '海關工作有咩地方令你卻步？', '你做過咩實際準備？'],
 'framework': '承認現實因素 → 工作代價 → 真實動機 → 具體準備',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '大時大節有可能需要當值，你會點安排家庭生活？',
 'answer': '長官，我接受輪班同假日期間當值係工作要求之一。\n'
           '\n'
           '如果需要喺重要節日工作，\n'
           '我會預先同家人商量，\n'
           '例如改喺其他日子安排聚會，\n'
           '並事先處理需要我負責嘅家庭事務。\n'
           '\n'
           '我亦會根據更表安排休息同運動，\n'
           '避免因為私人生活安排影響當值表現。\n'
           '\n'
           '對我而言，負責任唔係口頭上話自己完全冇困難，\n'
           '而係預先了解限制，\n'
           '並且為可能出現嘅情況做好安排。',
 'follow': ['如果家人唔支持你點算？', '如果臨時需要加班，你點處理？', '如果你係督察，點樣公平安排假期？'],
 'framework': '接受要求 → 家庭溝通 → 實際安排 → 工作責任',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你已經有幾年工作經驗，點解依家先轉行做海關？',
 'answer': '長官，我認為過去幾年工作經驗，\n'
           '令我更加清楚自己適合咩類型嘅工作。\n'
           '\n'
           '喺［工作崗位］期間，\n'
           '我累積咗［相關能力］，\n'
           '尤其係處理突發問題同協調不同人士方面。\n'
           '\n'
           '我亦發現，比起單純追求業務成果，\n'
           '我更加希望自己嘅工作可以直接服務社會。\n'
           '\n'
           '因此，我開始認真了解香港海關，\n'
           '並透過［實際準備］評估自己是否適合。\n'
           '\n'
           '我知道轉行代表需要重新學習，\n'
           '但我願意接受呢個過程，\n'
           '將過往經驗轉化為日後工作嘅基礎。',
 'follow': ['你會唔會唔適應由頭學起？', '你現時工作有咩值得帶入海關？', '點樣證明呢個決定唔係一時衝動？'],
 'framework': '過往經驗 → 職業反思 → 海關吸引力 → 轉職準備',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你大學讀嘅科目同海關冇直接關係，點解我哋要請你？',
 'answer': '長官，我同意自己嘅學科並唔等於海關專業訓練，\n'
           '但當中培養嘅能力可以應用喺海關工作。\n'
           '\n'
           '例如喺［學術項目］入面，\n'
           '我需要比較不同資料來源、\n'
           '分析矛盾資訊同清楚交代結論。\n'
           '\n'
           '呢個過程訓練咗我嘅分析能力同表達能力。\n'
           '\n'
           '海關督察需要理解複雜資料、\n'
           '作出有根據嘅判斷同向團隊解釋工作要求，\n'
           '所以我相信呢啲能力有實際價值。\n'
           '\n'
           '至於專業知識方面，\n'
           '我會透過正式培訓同持續學習補足。',
 'follow': ['請舉一個更加具體嘅學術例子。', '你覺得自己欠缺咩知識？', '你通常點掌握一個陌生範疇？'],
 'framework': '承認差距 → 可轉移能力 → 真實事例 → 補足不足',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你認為自己最大嘅弱點係咩？',
 'answer': '長官，我以前有一個弱點，\n'
           '就係太習慣自己完成所有工作，\n'
           '有時反而未能充分利用團隊嘅能力。\n'
           '\n'
           '例如［真實事例］，\n'
           '我因為擔心工作質素，\n'
           '將太多任務集中喺自己身上，\n'
           '結果令整體進度受到影響。\n'
           '\n'
           '之後我開始喺工作前訂明完成標準，\n'
           '將合適工作交俾同事處理，\n'
           '並設定中途檢視時間。\n'
           '\n'
           '呢個改變令我明白，\n'
           '管理唔係所有工作都由自己完成，\n'
           '而係確保團隊能夠達到共同標準。',
 'follow': ['你最近一次重犯呢個問題係幾時？', '如果下屬做得比你慢，你會點？', '你點判斷自己已經改善？'],
 'framework': '真實弱點 → 影響 → 改善方法 → 成效及反思',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '如果今次海關督察面試唔成功，你有咩打算？',
 'answer': '長官，如果今次唔成功，\n'
           '我會先檢討自己可以改善嘅地方，\n'
           '而唔會假設知道考官作出決定嘅原因。\n'
           '\n'
           '我會重新檢視自己嘅部門知識、\n'
           '中英文表達、體能同情景題表現。\n'
           '\n'
           '例如我可以透過錄音比較前後表現，\n'
           '請其他人指出答案入面唔清晰嘅部分，\n'
           '並訂立定期練習目標。\n'
           '\n'
           '如果重新評估後仍然認為海關督察適合自己，\n'
           '我會喺下次合適嘅招聘機會再作申請。',
 'follow': ['你認為今次最弱係邊一部分？', '你會點量度自己嘅進步？', '如果多次失敗，你會點重新評估？'],
 'framework': '接受結果 → 客觀檢討 → 具體改善 → 下一步',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '講一次你需要帶領比自己更加有經驗嘅同事完成工作。',
 'answer': '長官，喺［真實情境］入面，\n'
           '我曾經負責協調幾位工作經驗比我豐富嘅同事。\n'
           '\n'
           '我首先向佢哋了解以往做法同實際限制，\n'
           '再根據工作目標整理出需要完成嘅項目。\n'
           '\n'
           '當中有一項安排出現分歧，\n'
           '我比較咗不同方案嘅時間、資源同影響，\n'
           '最後決定［真實決定］，\n'
           '並向團隊解釋原因。\n'
           '\n'
           '最終［真實結果］。\n'
           '\n'
           '呢次經歷令我明白，\n'
           '領導者唔需要假裝自己最有經驗，\n'
           '但需要懂得整合意見、作出決定同承擔責任。',
 'follow': ['如果對方拒絕接受你嘅決定呢？', '你點樣建立威信？', '你有冇採納過同事嘅反對意見？'],
 'framework': '背景 → 尊重經驗 → 整合意見 → 決定 → 反思',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': 'What makes you suitable for a supervisory role in Customs?',
 'answer': 'I believe my strongest relevant quality is my ability\n'
           'to give people clear expectations and follow up\n'
           'on their work.\n'
           '\n'
           'For example, in [real assignment], I was responsible\n'
           'for coordinating [team or task]. I agreed on the\n'
           'required standard, assigned responsibilities and\n'
           'reviewed progress before the deadline.\n'
           '\n'
           'When a colleague encountered a difficulty, I helped\n'
           'identify the problem rather than simply taking\n'
           'over the task.\n'
           '\n'
           'The result was [actual outcome].\n'
           '\n'
           'I learned that supervision is not only about checking\n'
           'whether work has been completed. It also involves\n'
           'helping people understand their responsibilities\n'
           'and improving the quality of the team\'s work.',
 'follow': ['How would you deal with poor performance?',
            'How would you earn the trust of experienced officers?',
            'What is the difference between supervision and control?'],
 'framework': 'Quality → Real example → Supervisory action → Result → Reflection',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你會點樣形容自己嘅領導風格？',
 'answer': '長官，我嘅領導風格係先聽取意見，\n'
           '再清楚作出決定，最後跟進結果。\n'
           '\n'
           '如果工作涉及不同專業範疇，\n'
           '我會先向相關同事了解實際困難，\n'
           '避免因為自己掌握資料不足而作出錯誤安排。\n'
           '\n'
           '但當方向已經確定，\n'
           '我會清楚交代各人責任同完成時間，\n'
           '並主動跟進。\n'
           '\n'
           '我認為海關督察需要保持開放態度，\n'
           '但同時唔可以因為擔心有人唔滿意，\n'
           '而逃避作出必要決定。',
 'follow': ['你係咪太重視其他人意見？', '如果時間唔夠你會點？', '你有咩例子證明自己果斷？'],
 'framework': '聆聽 → 判斷 → 明確指示 → 跟進',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣處理工作上嘅壓力？請舉一個具體例子。',
 'answer': '長官，我處理壓力嘅方法分為事前同即時兩部分。\n\n'
           '事前方面，我會將工作按重要同緊急程度排序，'
           '並預留緩衝時間。\n\n'
           '即時方面，如果壓力已經出現，'
           '我會先確認最關鍵嘅任務，'
           '集中處理，而唔係同時嘗試解決所有問題。\n\n'
           '例如［真實事件］，當時［壓力來源］，'
           '我透過［具體方法］，'
           '最終［結果］。\n\n'
           '我亦會注意休息同運動，'
           '避免壓力累積影響判斷。',
 'follow': ['你試過壓力大到影響表現嗎？', '你點知道自己需要求助？', '督察壓力更大，你點準備？'],
 'framework': '事前管理 → 即時應對 → 例子 → 自我照顧',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣看待規則同彈性之間嘅關係？',
 'answer': '長官，我認為規則係工作嘅基礎，'
           '但執行規則時需要理解背後嘅目的。\n\n'
           '如果規則清晰，我會嚴格遵守，'
           '因為一致性係公平嘅前提。\n\n'
           '但如果情況有特殊之處，'
           '我會先確認自己嘅權限，'
           '再按程序請示或記錄理由，'
           '而唔係自行決定豁免。\n\n'
           '例如［真實事例］，'
           '當時［特殊情況］，'
           '我選擇［做法］，'
           '因為［理由］。\n\n'
           '我認為彈性唔係繞過規則，'
           '而係喺規則框架內作出合理判斷。',
 'follow': ['你試過因為守規則而被人話唔靈活嗎？', '如果規則明顯不合理呢？', '督察點平衡執法同彈性？'],
 'framework': '規則基礎 → 一致性 → 特殊情況處理 → 例子 → 彈性定義',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '請分享一次你需要拒絕別人要求嘅經歷。',
 'answer': '長官，我曾經喺［真實情境］需要拒絕一個要求。\n\n'
           '當時對方希望我［要求內容］，'
           '但呢個要求同［規則/原則/工作優先次序］有衝突。\n\n'
           '我冇直接說「唔得」，'
           '而係先解釋原因，'
           '再提出［替代方案］。\n\n'
           '對方最後［結果］。\n\n'
           '呢次經歷令我明白，'
           '拒絕唔等於衝突，'
           '關鍵係態度同理據。\n\n'
           '海關督察需要喺唔少情況下拒絕唔合規嘅要求，'
           '我相信呢種做法可以兼顧原則同關係。',
 'follow': ['如果對方係你上司呢？', '你試過拒絕之後關係變差嗎？', '拒絕同推卸責任點區分？'],
 'framework': '情境 → 衝突 → 解釋 + 替代 → 結果 → 應用',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣確保自己嘅判斷唔會受個人偏見影響？',
 'answer': '長官，我唔會假設自己完全冇偏見，'
           '而係透過方法減少偏見嘅影響。\n\n'
           '第一，我會刻意尋找相反嘅資訊。\n'
           '如果初步印象係［判斷］，'
           '我會問自己：有咩證據可能支持另一個結論？\n\n'
           '第二，我會同其他人討論。\n'
           '唔同背景嘅同事可能留意到我忽略嘅角度。\n\n'
           '第三，我會將事實同推論分開記錄，'
           '避免將猜測當成證據。\n\n'
           '例如［真實事例］，'
           '我透過［方法］，'
           '避免咗［可能嘅偏見結論］。',
 'follow': ['你試過發現自己有偏見嗎？', '如果團隊所有人都同意呢？', '督察點確保下屬判斷客觀？'],
 'framework': '承認偏見 → 三個方法 → 例子 → 督察應用',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': 'What would your previous supervisor say is your biggest area for improvement?',
 'answer': 'My previous supervisor would likely say that I sometimes\n'
           'spend too much time ensuring a task is perfect before\n'
           'sharing it with others.\n\n'
           'For example, during [real project], I delayed seeking\n'
           'feedback because I wanted the work to be complete.\n'
           'As a result, I missed an opportunity to incorporate\n'
           'a colleague\'s perspective earlier.\n\n'
           'I have since started sharing draft work at defined\n'
           'checkpoints rather than waiting until the end.\n\n'
           'This has improved both the quality and speed of\n'
           'my work.\n\n'
           'I understand that in a supervisory role, timely\n'
           'communication is more important than personal\n'
           'perfection.',
 'follow': ['Why did you want it to be perfect?', 'How do you decide when a draft is ready?', 'What if your supervisor disagreed with this assessment?'],
 'framework': 'Area → Example → Impact → Change → Application',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣看待「服從」同「獨立思考」之間嘅平衡？',
 'answer': '長官，我認為兩者唔係對立。\n\n'
           '服從係紀律部隊嘅基礎。'
           '上級作出決定後，'
           '我需要確保自己同團隊按指示執行，'
           '即使我個人有唔同意見。\n\n'
           '但獨立思考體現喺執行之前同之後。\n'
           '執行之前，如果發現指示有明顯問題，'
           '我應該透過適當渠道提出，'
           '並提供具體理由。\n\n'
           '執行之後，如果發現實際情況同預期有出入，'
           '我應該如實反映，'
           '而唔係為咗掩飾而調整說法。\n\n'
           '我認為督察需要同時具備執行力同判斷力。',
 'follow': ['如果上級堅持你認為錯誤嘅決定呢？', '你試過提出意見但被拒絕嗎？', '服從同盲從點區分？'],
 'framework': '服從基礎 → 執行前反映 → 執行後如實 → 督察特質',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣建立同事對你嘅信任？',
 'answer': '長官，我認為信任唔係一次過建立，'
           '而係透過持續一致嘅行為累積。\n\n'
           '第一，我講嘅同我做嘅要一致。\n'
           '如果我話會跟進，就一定會交代結果，'
           '即使結果係未解決。\n\n'
           '第二，我唔會將同事嘅功勞當成自己嘅。\n'
           '團隊做得好，我會清楚指出邊個同事貢獻咗咩。\n\n'
           '第三，如果出錯，我會承擔自己嘅部分，'
           '而唔係先搵人負責。\n\n'
           '例如［真實事例］，'
           '我透過［做法］，'
           '令同事願意同我合作。',
 'follow': ['你試過失去同事信任嗎？', '如果同事唔信任你，你點修補？', '督察點建立團隊信任？'],
 'framework': '信任累積 → 言行一致 → 共享功勞 → 承擔錯誤 → 例子',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點解認為自己有能力管理比自己年長嘅下屬？',
 'answer': '長官，我唔認為年齡係管理能力嘅唯一標準，'
           '但係我理解年長同事可能擁有更多前線經驗。\n\n'
           '我嘅做法係先尊重佢哋嘅經驗。\n'
           '喺作出安排之前，'
           '我會了解佢哋對實際情況嘅看法，'
           '避免因為自己資料不足而作出錯誤決定。\n\n'
           '同時，我亦會清楚交代工作要求同標準，'
           '確保雙方對責任有共識。\n\n'
           '如果出現分歧，'
           '我會以事實同工作目標為基礎討論，'
           '而唔係以職級壓人。\n\n'
           '我認為管理年長下屬嘅關鍵，'
           '係專業表現同公平態度，而唔係年齡。',
 'follow': ['如果年長下屬公開質疑你嘅決定呢？', '你點處理下屬認為你唔夠經驗？', '尊重經驗同維持權威點平衡？'],
 'framework': '承認經驗差異 → 尊重 → 清晰標準 → 事實導向 → 專業而非年齡',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '請分享一次你主動改善工作流程嘅經歷。',
 'answer': '長官，我曾經喺［工作崗位］發現［流程問題］，'
           '例如［具體不便/重複/延誤］。\n\n'
           '我冇只係抱怨，'
           '而係先記錄問題出現嘅頻率同影響，'
           '然後提出［具體改善建議］。\n\n'
           '我向［負責人］解釋建議嘅好處同可能限制，'
           '並協助試行。\n\n'
           '最後［結果］。\n\n'
           '呢次經歷令我明白，'
           '改善流程唔一定需要大規模改變，'
           '有時只需要針對一個具體痛點。\n\n'
           '我認為督察可以透過類似方式，'
           '協助團隊提升效率。',
 'follow': ['你嘅建議有冇被拒絕？', '點說服唔想改變嘅同事？', '改善後點衡量成效？'],
 'framework': '發現問題 → 記錄 → 建議 → 試行 → 結果 → 督察應用',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣處理同事對你嘅負面評價？',
 'answer': '長官，我會先分清評價係具體定係籠統。\n\n'
           '如果係具體，例如「你開會時太長氣」，'
           '我會檢視實際情況，'
           '了解對方嘅觀察係咪有道理。\n\n'
           '如果係籠統，例如「你唔得」，'
           '我會禮貌咁請對方舉例，'
           '因為冇具體事例嘅評價好難改善。\n\n'
           '我唔會即時反駁，'
           '而係先聽完，'
           '然後判斷邊部分需要跟進。\n\n'
           '如果評價涉及誤解，'
           '我會喺適當時候澄清。\n\n'
           '我認為督察需要能夠接受建設性批評，'
           '同時唔會因為惡意評價而動搖。',
 'follow': ['你試過收到唔公平嘅評價嗎？', '你會唔會反過來批評對方？', '點區分建設性同惡意批評？'],
 'framework': '具體 vs 籠統 → 檢視 → 請求例子 → 判斷 → 澄清',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣看待工作同生活嘅平衡？',
 'answer': '長官，我認為工作同生活平衡唔係指兩者永遠各佔一半，'
           '而係指長期能夠維持可持續嘅狀態。\n\n'
           '海關督察需要不定時工作，'
           '所以我理解某些時期工作會佔據較多時間。\n\n'
           '我嘅做法係喺可行範圍內預先安排，'
           '例如提前同家人溝通、'
           '利用休息時間恢復體力、'
           '避免將所有私人安排集中在同一時段。\n\n'
           '我亦會注意自己嘅狀態，'
           '如果長期感到過度疲勞，'
           '會主動檢視工作安排同尋求支援。\n\n'
           '我認為負責任嘅表現包括管理好自己嘅狀態。',
 'follow': ['你試過因為工作忽略家庭嗎？', '如果連續幾個月都很忙呢？', '督察點照顧下屬嘅平衡？'],
 'framework': '可持續定義 → 接受工作要求 → 預先安排 → 自我監察 → 責任',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點解認為誠信對海關督察特別重要？',
 'answer': '長官，我認為誠信對海關督察重要，'
           '因為督察嘅判斷直接影響他人權利同部門信譽。\n\n'
           '第一，督察擁有酌情權同管理權。\n'
           '如果唔誠實，呢啲權力可以被濫用。\n\n'
           '第二，督察需要監督下屬。\n'
           '如果自己唔遵守標準，'
           '就冇立場要求下屬遵守。\n\n'
           '第三，海關工作涉及敏感資料同執法決定。\n'
           '公眾對部門嘅信任，'
           '建立喺人員廉潔嘅基礎上。\n\n'
           '我認為誠信唔係口號，'
           '而係體現喺日常細節，'
           '例如如實記錄、唔隱瞞錯誤、'
           '唔利用職權獲取私人利益。',
 'follow': ['你試過面對誠信考驗嗎？', '如果同事唔誠實你點處理？', '誠信同服從上級有衝突時點算？'],
 'framework': '權力 → 監督角色 → 公眾信任 → 日常體現',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': 'What is the most difficult decision you have had to make?',
 'answer': 'The most difficult decision was when I had to choose\n'
           'between [option A] and [option B] during [situation].\n\n'
           'Option A offered [benefit] but required [trade-off].\n'
           'Option B offered [different benefit] but had [different risk].\n\n'
           'I gathered the relevant facts, considered the impact\n'
           'on [people affected], and sought advice from [person].\n\n'
           'I ultimately chose [decision] because [reason].\n\n'
           'The outcome was [result].\n\n'
           'I learned that difficult decisions often involve\n'
           'trade-offs rather than a clearly correct answer.\n'
           'What matters is making the decision based on available\n'
           'evidence and being accountable for it.',
 'follow': ['What was the hardest trade-off?', 'Did you regret the decision?', 'How would you decide differently now?'],
 'framework': 'Situation → Options → Trade-offs → Process → Decision → Outcome → Learning',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣向一個唔同意你嘅人解釋你嘅決定？',
 'answer': '長官，我會先了解對方唔同意嘅原因。\n\n'
           '如果對方嘅反對基於誤解，'
           '我會澄清事實。\n\n'
           '如果對方有合理顧慮，'
           '我會將顧慮納入考慮，'
           '並解釋我嘅決定點樣處理呢啲顧慮。\n\n'
           '如果最終決定唔變，'
           '我會清楚說明理由同限制，'
           '而唔係只講「這是決定」。\n\n'
           '例如［真實事例］，'
           '我透過［方法］，'
           '令對方理解決定嘅依據。\n\n'
           '我認為解釋決定唔係為咗說服所有人同意，'
           '而係讓對方知道決定係經過考慮。',
 'follow': ['如果對方仍然不接受呢？', '你試過解釋後改變決定嗎？', '督察點向團隊解釋不受歡迎嘅決定？'],
 'framework': '了解原因 → 澄清/納入 → 說明理由 → 例子 → 解釋目的',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣判斷自己係咪適合做督察？',
 'answer': '長官，我唔會單憑感覺判斷，'
           '而係從幾方面評估。\n\n'
           '第一，我檢視自己過去有冇類似督察嘅經驗。\n'
           '例如［事例］，我需要協調他人、'
           '作出決定同承擔結果。\n\n'
           '第二，我了解督察嘅實際工作要求。\n'
           '我透過［途徑］了解督察需要輪班、'
           '管理團隊同處理紀律事宜。\n\n'
           '第三，我接受自己仍有不足。\n'
           '我認為適合唔等於已經完全勝任，'
           '而係願意學習同接受要求。\n\n'
           '我亦會請教有經驗嘅人，'
           '聽取佢哋對我真實嘅評價。',
 'follow': ['如果有人話你唔適合呢？', '你點知自己唔係只係想像中適合？', '你做過咩實際行動去了解督察工作？'],
 'framework': '過去經驗 → 了解要求 → 接受不足 → 外部意見',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣處理一個你唔喜歡但必須合作嘅同事？',
 'answer': '長官，我認為工作合作唔需要建立在私人好感之上。\n\n'
           '首先，我會分清問題係工作表現定係個人風格。\n'
           '如果係個人風格差異，'
           '我會提醒自己專注工作目標。\n\n'
           '如果對方嘅工作方式影響效率，'
           '我會以具體事例提出，'
           '而唔係評價對方性格。\n\n'
           '例如［真實事例］，'
           '我透過［做法］，'
           '確保工作順利完成。\n\n'
           '我認為督察需要能夠同唔同風格嘅人合作，'
           '並將注意力放在共同目標上。',
 'follow': ['如果對方故意阻礙你呢？', '你會唔會向其他人抱怨？', '督察點處理團隊內嘅人際摩擦？'],
 'framework': '區分問題 → 專注目標 → 具體溝通 → 例子 → 督察應用',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '你點樣確保自己持續學習同進步？',
 'answer': '長官，我嘅學習方法包括三部分。\n\n'
           '第一，從工作反思。\n'
           '每次完成重要任務後，'
           '我會簡短檢視邊部分做得好、'
           '邊部分可以改善。\n\n'
           '第二，主動尋求意見。\n'
           '我會請同事或上級指出我可以改善嘅地方，'
           '而唔係只等年度評核。\n\n'
           '第三，有系統咁學習。\n'
           '例如［具體行動］，'
           '我透過閱讀、課程或練習掌握新知識。\n\n'
           '我認為督察需要帶頭學習，'
           '因為部門嘅工作要求會隨時間變化。',
 'follow': ['你最近學咗咩新技能？', '你點知自己嘅學習方法有效？', '如果工作太忙點維持學習？'],
 'framework': '工作反思 → 外部意見 → 系統學習 → 督察角色',
 'published': '', 'source': ''},

{'section': 'personal',
 'question': '請說明一次你喺資源不足嘅情況下完成任務嘅經歷。',
 'answer': '長官，我曾經喺［真實情境］面對［資源限制］，'
           '例如時間、人手或預算不足。\n\n'
           '我首先確認任務嘅核心要求，'
           '分清必須完成同可以簡化嘅部分。\n\n'
           '然後我重新分配資源，'
           '並向［相關人士］解釋調整原因。\n\n'
           '最後［結果］。\n\n'
           '呢次經歷令我明白，'
           '資源不足唔代表質素一定下降，'
           '關鍵係優先次序同透明溝通。\n\n'
           '我認為督察經常需要喺限制下作決定，'
           '呢種思維有實際價值。',
 'follow': ['你試過因為資源不足而失敗嗎？', '點說服他人接受簡化方案？', '督察點樣喺人手不足時維持士氣？'],
 'framework': '限制 → 核心要求 → 重新分配 → 溝通 → 結果 → 督察應用',
 'published': '', 'source': ''},

# ============================================================
# SECTION: SITUATION (原 14 题 + 新增 22 题 = 36 题)
# ============================================================

{'section': 'situation',
 'question': '你係新調任嘅海關督察，一位資深總關員經常公開質疑你嘅工作安排，你會點處理？',
 'answer': '長官，我會先分辨對方提出嘅係專業意見，\n'
           '定係已經影響團隊正常運作嘅行為。\n'
           '\n'
           '如果佢指出工作安排有實際問題，\n'
           '我會認真聽取，並且喺需要時修正自己嘅決定。\n'
           '我唔會因為對方職級較低，\n'
           '就忽略佢多年累積嘅經驗。\n'
           '\n'
           '但如果佢多次喺公開場合以不恰當方式表達不滿，\n'
           '我會安排私下面談，引用具體事例，\n'
           '了解佢對安排有咩顧慮。\n'
           '\n'
           '我會清楚表明，團隊歡迎專業意見，\n'
           '但亦需要保持互相尊重，\n'
           '並按合法及適當嘅工作指示履行職責。\n'
           '\n'
           '之後我會訂明工作要求及跟進時間，\n'
           '觀察合作情況有冇改善。\n'
           '\n'
           '如果問題持續，或者已經涉及嚴重紀律問題，\n'
           '我會按部門程序向上級匯報。\n'
           '\n'
           '我認為建立威信唔係依靠職級，\n'
           '而係透過公平、一致同願意承擔責任嘅表現。',
 'follow': ['如果佢當眾話你冇經驗，你會點回應？', '如果事後證明佢係啱嘅，你會點處理？', '你點樣避免其他隊員選邊站？'],
 'framework': '【管理成熟度框架】\n1. 分辨專業分歧和紀律問題\n2. 尊重同事經驗\n3. 私下了解及溝通\n4. 明確工作標準\n5. 持續跟進及按需要上報',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '兩名關員長期不和，交更時互相推卸責任，已經影響其他同事。你會點做？',
 'answer': '長官，我會優先確保當前工作有人負責，\n'
           '避免因為人事問題令服務受到影響。\n'
           '\n'
           '之後，我會分別同兩位關員面談，\n'
           '了解最近幾次交更出現咩問題，\n'
           '並核對相關工作紀錄。\n'
           '\n'
           '如果原因係分工唔清晰，\n'
           '我會重新訂明交接內容、\n'
           '負責人同確認方式。\n'
           '\n'
           '如果原因涉及私人矛盾，\n'
           '我會提醒雙方唔需要成為朋友，\n'
           '但必須保持專業合作。\n'
           '\n'
           '我亦會設定一段跟進期，\n'
           '檢視交接質素同其他隊員嘅意見。\n'
           '\n'
           '若涉及欺凌、騷擾或者持續違反紀律，\n'
           '我會按正式程序處理，\n'
           '唔會單靠私人調解解決。',
 'follow': ['如果其中一位係你嘅朋友呢？', '如果雙方都認為自己冇錯呢？', '你點證明改善措施有效？'],
 'framework': '維持工作 → 分別了解 → 核對紀錄 → 明確分工 → 跟進',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '有下屬近期經常請病假，其他同事認為佢濫用病假，要求你處分佢。',
 'answer': '長官，我唔會單憑請假次數或者其他同事嘅猜測，\n'
           '就認定有人濫用病假。\n'
           '\n'
           '首先，我會處理人手安排，\n'
           '確保團隊工作可以正常運作，\n'
           '同時避免工作長期集中喺少數同事身上。\n'
           '\n'
           '其次，我會喺權限範圍內了解相關出勤資料，\n'
           '並安排私下面談，\n'
           '了解同事有冇需要支援嘅地方。\n'
           '\n'
           '我會尊重佢嘅個人私隱，\n'
           '唔會要求佢向其他隊員公開健康資料。\n'
           '\n'
           '如果有客觀資料顯示可能涉及違規，\n'
           '我會按照人事管理程序交由適當人員跟進。\n'
           '\n'
           '最後，我會向團隊交代工作安排，\n'
           '但唔會披露個別同事嘅私人情況。',
 'follow': ['如果有人認為你偏幫佢呢？', '如果同事唔願意透露健康情況呢？', '你點平衡人手需要同員工權益？'],
 'framework': '客觀事實 → 人手安排 → 關懷私隱 → 正式程序 → 團隊公平',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '另一更同事多次投訴你嘅隊員交更資料唔完整，你會點改善？',
 'answer': '長官，我會先向接更同事了解具體例子，\n'
           '例如欠缺咗邊項資料、\n'
           '造成咩影響及問題出現嘅頻率。\n'
           '\n'
           '對於仍然未完成嘅工作，\n'
           '我會即時安排核實同補充，\n'
           '唔會等到調查完成先處理。\n'
           '\n'
           '然後，我會私下同涉事隊員討論，\n'
           '了解係工作量、理解不足，\n'
           '定係程序本身有改善空間。\n'
           '\n'
           '我會考慮使用清晰嘅交更清單，\n'
           '列明未完成事項、負責人、\n'
           '重要期限同下一步安排。\n'
           '\n'
           '之後我會定期了解接更同事嘅意見，\n'
           '確認問題係咪真正改善。\n'
           '\n'
           '如果隊員明白要求後仍然反覆忽略，\n'
           '我會按管理程序跟進。',
 'follow': ['如果下屬話冇時間交更呢？', '你會唔會當眾批評佢？', '你會用咩指標評估成效？'],
 'framework': '了解事例 → 即時補救 → 分析原因 → 改善工具 → 監督成效',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '旅客投訴關員態度惡劣，並表示會將片段上載社交平台，你會點處理？',
 'answer': '長官，我會先表明自己係負責跟進嘅主管，\n'
           '並以平靜態度邀請旅客喺合適地方說明情況。\n'
           '\n'
           '我會聆聽事件經過，\n'
           '了解佢認為受到不公平對待嘅具體原因，\n'
           '並對佢不愉快嘅經歷表示理解。\n'
           '\n'
           '我唔會未了解事實就認定同事有錯，\n'
           '亦唔會因為對方提及社交媒體而拒絕處理投訴。\n'
           '\n'
           '如果旅客有相關片段，\n'
           '我會向佢說明正式提交資料嘅方法，\n'
           '同時提醒佢注意其他人士嘅私隱。\n'
           '\n'
           '之後我會按投訴程序作出紀錄及匯報，\n'
           '確保相關資料得到妥善保存，\n'
           '並向旅客交代可以跟進嘅渠道。\n'
           '\n'
           '事後如發現服務有不足，\n'
           '我會安排適當改善，\n'
           '包括溝通技巧同服務態度方面嘅培訓。',
 'follow': ['你會唔會即場要求關員道歉？', '如果旅客話你哋歧視佢呢？', '如果片段已經公開，你點回應傳媒？'],
 'framework': '尊重 → 聆聽 → 不預判 → 正式投訴渠道 → 跟進改善',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '一名旅客表示唔識中文同英文，亦聽唔明有關申報要求，你會點協助？',
 'answer': '長官，我會先確認旅客能夠使用嘅語言，\n'
           '並安排合適翻譯或傳譯支援。\n'
           '\n'
           '喺等候期間，我會使用簡單圖示、\n'
           '已核實嘅多語言資料同清晰短句，\n'
           '協助旅客了解目前情況。\n'
           '\n'
           '我唔會單憑對方點頭就假設佢已經明白，\n'
           '而係會請佢用自己嘅說話講返下一步。\n'
           '\n'
           '如果內容涉及重要權利或正式程序，\n'
           '我會確保有合適嘅語言支援，\n'
           '避免因誤解影響個案處理。\n'
           '\n'
           '整個過程會保持耐性同尊重，\n'
           '並按需要記錄已提供嘅協助。',
 'follow': ['如果旅客趕時間呢？', '可唔可以叫另一名陌生旅客翻譯？', '點確認對方真正理解？'],
 'framework': '確認語言 → 合適支援 → 簡單解釋 → 確認理解 → 紀錄',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '有商戶送禮俾你，話只係多謝你之前提供協助，你會點做？',
 'answer': '長官，我會清楚而有禮貌咁拒絕接受禮物。\n'
           '\n'
           '我會向對方解釋，\n'
           '提供合適嘅公共服務係我嘅職責，\n'
           '唔需要任何私人回報。\n'
           '\n'
           '即使對方聲稱冇其他目的，\n'
           '接受禮物亦可能令人質疑我日後處理相關事務\n'
           '是否能夠保持公平。\n'
           '\n'
           '我會按照部門誠信及利益申報要求，\n'
           '記錄有關情況並向適當主管匯報。\n'
           '\n'
           '如果對方堅持送禮，\n'
           '或者情況涉及不當要求，\n'
           '我會透過正式渠道處理。',
 'follow': ['如果只係一盒餅呢？', '如果對方係你認識多年嘅朋友呢？', '如果禮物已經寄到辦公室呢？'],
 'framework': '拒絕 → 解釋 → 避免利益衝突 → 紀錄及匯報',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你收到一宗懷疑冒牌貨投訴，但涉事攤位由學生經營，你會點樣處理？',
 'answer': '長官，我會以客觀事實為基礎，\n'
           '唔會因為參與者係學生而忽略投訴，\n'
           '亦唔會未經核實就認定所有參與者有責任。\n'
           '\n'
           '我會先了解投訴內容及相關資料，\n'
           '按部門程序交由合適人員核實。\n'
           '\n'
           '由於涉及未成年人，\n'
           '我會特別注意保障私隱、\n'
           '適齡溝通同相關程序要求，\n'
           '避免公開指責或令學生受到不必要嘅標籤。\n'
           '\n'
           '我亦會區分實際負責採購、\n'
           '管理同一般協助嘅人士，\n'
           '避免將所有責任簡單歸於同一群人。\n'
           '\n'
           '後續應根據證據及適用程序處理，\n'
           '而唔係預先承諾任何結果。\n'
           '\n'
           '長遠而言，我會建議加強校園知識產權教育，\n'
           '協助學生了解採購及使用原創作品時嘅責任。',
 'follow': ['如果校方要求低調處理呢？', '如果學生表示完全唔知情呢？', '你點樣平衡教育同公平執法？'],
 'framework': '客觀核實 → 未成年人保障 → 區分責任 → 公平處理 → 預防教育',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '一間健身中心突然結業，大批會員要求海關即時幫佢哋取回全部款項。',
 'answer': '長官，我會先理解會員蒙受損失嘅感受，\n'
           '並清楚說明海關能夠處理嘅範圍。\n'
           '\n'
           '商戶結業本身唔代表一定涉及刑事罪行，\n'
           '需要根據實際交易情況及相關證據作判斷。\n'
           '\n'
           '我會建議會員妥善保存合約、收據、\n'
           '付款紀錄、廣告及同商戶嘅通訊，\n'
           '並透過正式渠道提交資料。\n'
           '\n'
           '同時，我會解釋海關跟進懷疑不良營商手法，\n'
           '同消費者追討私人款項係不同程序。\n'
           '\n'
           '我唔會向會員保證一定能夠退款，\n'
           '但會協助佢哋了解可以尋求協助嘅途徑。\n'
           '\n'
           '最後，我會將共通問題整理及匯報，\n'
           '以便相關部門進一步跟進。',
 'follow': ['商戶結業係咪一定違反商品說明條例？', '如果會員情緒非常激動呢？', '你會點向傳媒解釋海關角色？'],
 'framework': '理解損失 → 澄清職權 → 保存資料 → 正式跟進 → 不作不實承諾',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現一名關員將含有市民個人資料嘅文件留喺公共地方，你會點做？',
 'answer': '長官，我會即時安排妥善保管文件，\n'
           '避免更多未獲授權人士接觸。\n'
           '\n'
           '之後我會確認文件性質及可能受影響範圍，\n'
           '按照資料事故處理程序通知上級及相關人員。\n'
           '\n'
           '我唔會因為同事話應該冇人睇到，\n'
           '就自行認定事件毋須跟進。\n'
           '\n'
           '我亦會私下了解事件原因，\n'
           '例如交接安排、工作環境或保管習慣，\n'
           '並提出具體改善措施。\n'
           '\n'
           '如果需要進一步處理，\n'
           '我會配合正式調查及紀錄要求。',
 'follow': ['如果涉事同事係你上司呢？', '如果文件已經被人拍攝呢？', '你會點改善團隊保密意識？'],
 'framework': '控制影響 → 確認事實 → 正式匯報 → 檢討原因 → 預防重犯',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': 'Several members of your team are deliberately delaying routine assignments. How would you respond?',
 'answer': 'I would first establish whether the delays are deliberate\n'
           'or whether there are problems with workload, resources\n'
           'or communication.\n'
           '\n'
           'My immediate responsibility would be to ensure that\n'
           'essential duties continue without disruption.\n'
           '\n'
           'I would then speak to the officers individually and\n'
           'review specific examples of delayed work.\n'
           '\n'
           'If my instructions were unclear, I would correct them\n'
           'and explain the expected standard. If the problem\n'
           'involved a lack of training, I would arrange support.\n'
           '\n'
           'However, if there were evidence of deliberate\n'
           'non-compliance, I would document the facts and follow\n'
           'the appropriate management procedures.\n'
           '\n'
           'I would also review progress with the team and report\n'
           'significant developments to my supervisor.\n'
           '\n'
           'My aim would be to restore effective cooperation without\n'
           'compromising fairness or discipline.',
 'follow': ['What if the team believes your workload allocation is unfair?',
            'How would you maintain morale?',
            'When would you involve senior management?'],
 'framework': 'Maintain service → Establish facts → Listen → Set standards → Follow up',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '海關電子服務突然出現故障，大量業界人士未能提交文件，你會點處理？',
 'answer': '長官，我會先確認影響範圍，\n'
           '通知上級同技術支援，\n'
           '並安排同事向受影響人士提供一致資訊。\n'
           '\n'
           '如果部門有正式應變安排，\n'
           '我會按已批准嘅程序協助業界處理，\n'
           '而唔會自行免除必要要求。\n'
           '\n'
           '我會安排指定同事負責更新資訊、\n'
           '記錄查詢同跟進緊急個案，\n'
           '避免多人同時提供矛盾答案。\n'
           '\n'
           '如果未有確實恢復時間，\n'
           '我會如實說明，\n'
           '並提供下一次更新安排。\n'
           '\n'
           '系統恢復後，\n'
           '我會跟進未完成事項，\n'
           '避免重複提交或漏處理，\n'
           '再檢討今次應變安排。',
 'follow': ['如果業界要求你保證唔會延誤呢？', '如果技術支援未能提供恢復時間呢？', '你會點處理重複提交嘅情況？'],
 'framework': '確認影響 → 通知支援 → 正式應變 → 一致溝通 → 恢復及檢討',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現一名下屬經常遲到，但佢嘅工作表現好好。你會點處理？',
 'answer': '長官，我會分開處理表現同紀律兩件事。\n\n'
           '工作表現好值得肯定，'
           '但準時出勤係基本紀律要求，'
           '唔可以因為表現好就忽略。\n\n'
           '我會私下同佢了解遲到原因。\n'
           '如果係交通、家庭或健康問題，'
           '我會睇下有冇可行嘅支援或調整空間。\n\n'
           '如果冇合理原因，'
           '我會清楚說明出勤要求同團隊影響，'
           '並訂明改善期限。\n\n'
           '之後我會記錄同跟進。\n\n'
           '如果情況持續，'
           '我會按管理程序處理，'
           '確保對其他準時同事公平。',
 'follow': ['如果佢話因為工作太累呢？', '其他同事投訴點算？', '你點避免打擊佢嘅積極性？'],
 'framework': '分開處理 → 了解原因 → 支援或要求 → 跟進 → 公平',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '兩名下屬就工作分配問題發生激烈爭執，你會點處理？',
 'answer': '長官，我會先分開雙方，'
           '確保工作場所秩序同安全。\n\n'
           '然後分別了解各自嘅說法，'
           '並核對工作分配紀錄。\n\n'
           '如果爭執源於分配唔清晰，'
           '我會重新訂明各人責任同完成標準。\n\n'
           '如果涉及態度或溝通問題，'
           '我會指出具體行為對團隊嘅影響，'
           '並要求雙方保持專業。\n\n'
           '我唔會強迫雙方「和好」，'
           '但會要求佢哋能夠合作完成工作。\n\n'
           '之後我會觀察一段時間，'
           '如果持續影響運作，'
           '會按程序跟進。',
 'follow': ['如果其中一方係你信任嘅人呢？', '如果爭執涉及歧視言論呢？', '你點重建團隊氣氛？'],
 'framework': '分開 → 分別了解 → 核對 → 清晰化 → 專業要求 → 跟進',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你嘅團隊有人泄露咗內部工作安排俾外部人士，你會點做？',
 'answer': '長官，我會先確認泄露嘅內容、'
           '影響範圍同可能嘅來源。\n\n'
           '如果涉及敏感資料或可能影響執法，'
           '我會即時向上級匯報，'
           '並按程序保存相關紀錄。\n\n'
           '我唔會未經調查就指控任何同事。\n\n'
           '同時，我會提醒團隊保密要求，'
           '但唔會披露調查細節。\n\n'
           '如果上級決定進行正式調查，'
           '我會配合。\n\n'
           '事後我會檢視團隊嘅資料處理流程，'
           '例如文件存放、通訊方式同權限設定，'
           '減少同類風險。',
 'follow': ['如果泄露嘅係你信任嘅下屬呢？', '如果外界已經報道咗呢？', '點樣唔令團隊互相猜疑？'],
 'framework': '確認事實 → 匯報 → 不預判 → 提醒 → 配合調查 → 流程檢討',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '一名市民喺海關辦公室情緒激動，大聲投訴，你會點處理？',
 'answer': '長官，我會先確保現場安全同秩序。\n\n'
           '如果對方情緒激動但冇暴力行為，'
           '我會以平靜態度邀請佢到一個較安靜嘅地方，'
           '並表示願意聆聽。\n\n'
           '我會先讓對方講完，'
           '唔會中途打斷或即時反駁。\n\n'
           '然後我會確認佢嘅具體訴求，'
           '並解釋海關可以處理嘅範圍同程序。\n\n'
           '如果涉及其他部門，'
           '我會協助轉介。\n\n'
           '如果對方出現暴力或威脅行為，'
           '我會按安全程序處理並尋求支援。',
 'follow': ['如果對方拒絕冷靜呢？', '如果佢開始錄影呢？', '你點保護其他同事？'],
 'framework': '安全 → 平靜態度 → 聆聽 → 確認訴求 → 解釋範圍 → 安全程序',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現下屬喺社交媒體發表咗可能影響部門形象嘅言論，你會點做？',
 'answer': '長官，我會先確認言論嘅具體內容同公開程度。\n\n'
           '如果言論涉及泄露內部資料、'
           '歧視或明顯不當內容，'
           '我會向上級匯報，'
           '並按程序處理。\n\n'
           '如果言論只係個人意見但可能引起誤解，'
           '我會私下提醒下屬注意公務員身份嘅公開言論要求。\n\n'
           '我唔會要求佢刪除言論作為掩飾，'
           '而係了解原因同提醒可能後果。\n\n'
           '同時我會檢視團隊有冇需要澄清嘅地方。',
 'follow': ['如果言論係針對你嘅管理呢？', '如果已經被傳媒報道呢？', '公務員私人言論嘅界線係咩？'],
 'framework': '確認內容 → 分級處理 → 匯報或提醒 → 不掩飾 → 檢視需要',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你被指派處理一宗涉及你認識嘅人嘅個案，你會點做？',
 'answer': '長官，我會即時申報利益衝突。\n\n'
           '即使我認為自己可以公平處理，'
           '但外界可能質疑，'
           '而且個人關係可能影響判斷。\n\n'
           '我會向上級說明情況，'
           '並請求安排其他人處理或調整我嘅角色。\n\n'
           '如果上級決定我仍然可以參與部分工作，'
           '我會嚴格遵守任何附加條件，'
           '並確保所有決定有紀錄依據。\n\n'
           '我認為避免利益衝突唔係不信任自己，'
           '而係維護程序公正同部門信譽。',
 'follow': ['如果上級話冇問題呢？', '如果只係好疏遠嘅認識呢？', '你點判斷幾時需要申報？'],
 'framework': '即時申報 → 理由 → 請求調整 → 遵守條件 → 程序公正',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '團隊中有人經常將自己嘅工作推俾其他人，你會點處理？',
 'answer': '長官，我會先確認事實。\n\n'
           '我會檢視工作分配紀錄同實際完成情況，'
           '了解係分工唔清晰，'
           '定係有人刻意逃避責任。\n\n'
           '如果係分工問題，'
           '我會重新明確各人責任。\n\n'
           '如果係個人行為，'
           '我會私下同該同事討論，'
           '指出具體事例同團隊影響，'
           '並要求改善。\n\n'
           '同時我會關注其他同事嘅負擔，'
           '避免佢哋因為唔出聲而持續承受額外工作。\n\n'
           '如果情況持續，'
           '我會按管理程序跟進。',
 'follow': ['如果佢話自己唔識做呢？', '其他同事唔敢投訴點算？', '你點避免自己變成微管理？'],
 'framework': '確認事實 → 分清原因 → 明確責任 → 私下討論 → 關注團隊 → 程序跟進',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現一項沿用多年嘅工作程序可能已經過時，但同事都習慣咗。你會點做？',
 'answer': '長官，我會先了解程序嘅原意同實際運作。\n\n'
           '我會記錄現時程序造成嘅具體問題，'
           '例如時間、錯誤率或使用者不便。\n\n'
           '然後我會提出改善建議，'
           '但唔會假設新方法一定更好。\n\n'
           '我會搵機會試行，'
           '並收集同事嘅實際經驗。\n\n'
           '如果試行結果正面，'
           '我會按程序建議正式檢討。\n\n'
           '如果同事反對，'
           '我會了解佢哋嘅顧慮，'
           '因為習慣背後可能有用戶未留意嘅理由。',
 'follow': ['如果試行失敗呢？', '點說服唔想改變嘅資深同事？', '你點判斷改變係咪值得？'],
 'framework': '了解原意 → 記錄問題 → 建議 → 試行 → 收集意見 → 正式檢討',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你嘅下屬同你嘅上級有私人過節，下屬向你抱怨。你會點處理？',
 'answer': '長官，我會先聆聽下屬嘅說法，'
           '但唔會介入私人過節。\n\n'
           '我會區分問題係私人關係定係工作安排。\n'
           '如果係工作安排問題，'
           '我會根據實際工作要求處理。\n\n'
           '如果係私人過節，'
           '我會提醒下屬工作場合需要保持專業，'
           '並唔會因為私人關係而偏袒任何一方。\n\n'
           '我唔會將下屬嘅抱怨直接轉述俾上級，'
           '除非涉及工作權益或紀律問題。\n\n'
           '我認為督察需要喺上下級之間保持中立同專業。',
 'follow': ['如果上級確實針對佢呢？', '如果下屬要求你選邊站呢？', '你點保護下屬嘅合理權益？'],
 'framework': '聆聽 → 區分 → 工作要求 → 專業提醒 → 中立 → 權益界線',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '海關熱線接到大量重複投訴，但每宗都涉及唔同商戶。你會點處理？',
 'answer': '長官，我會先分析投訴嘅共通點。\n\n'
           '如果重複嘅係同一類手法，'
           '例如某種不良營商行為，'
           '我會整理資料，'
           '協助識別是否需要針對性行動或宣傳教育。\n\n'
           '如果每宗個案獨立，'
           '我會確保每宗投訴都按程序記錄同轉介，'
           '唔會因為數量多而忽略個別差異。\n\n'
           '我亦會留意熱線同事嘅工作量，'
           '必要時調整資源或提供支援。\n\n'
           '同時，我會透過合適渠道向公眾發布共通資訊，'
           '減少重複查詢。',
 'follow': ['如果投訴涉及同一個集團呢？', '點樣唔令市民覺得被敷衍？', '你點衡量宣傳教育嘅成效？'],
 'framework': '分析共通 → 分類處理 → 個別記錄 → 資源調整 → 公眾資訊',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現一名同事經常喺工作時間處理私人事務，你會點做？',
 'answer': '長官，我會先觀察一段時間，'
           '確認情況嘅頻率同影響。\n\n'
           '如果只係偶爾短時間，'
           '例如接聽緊急電話，'
           '我未必需要介入。\n\n'
           '但如果情況持續並影響工作，'
           '我會私下提醒對方，'
           '指出具體觀察同工作要求。\n\n'
           '我唔會一開始就向上級匯報，'
           '除非涉及嚴重問題或對方拒絕改善。\n\n'
           '如果對方有困難，'
           '我會了解係咪需要支援。\n\n'
           '我認為管理需要兼顧工作要求同對同事嘅理解。',
 'follow': ['如果佢係你朋友呢？', '如果影響到其他人嘅工作量呢？', '幾時應該升級處理？'],
 'framework': '觀察 → 判斷影響 → 私下提醒 → 支援或要求 → 升級界線',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '一名市民要求你提供一啲你無權限處理嘅資料，並表示「之前有人都係咁俾我」。你會點回應？',
 'answer': '長官，我會禮貌咁說明我嘅職權範圍。\n\n'
           '我唔會因為對方話「之前有人咁做」'
           '就假設自己有權限。\n\n'
           '我會解釋邊部分我可以協助，'
           '邊部分需要透過正式渠道申請或由其他部門處理。\n\n'
           '如果對方堅持，'
           '我會建議佢提出書面查詢或投訴，'
           '讓部門正式回覆。\n\n'
           '我唔會評論「之前有人」嘅做法是否正確，'
           '而係專注於現行程序同我嘅權限。',
 'follow': ['如果對方話要投訴你呢？', '如果之前確實有人違規呢？', '你點拒絕而唔令對方覺得被刁難？'],
 'framework': '說明職權 → 不假設 → 解釋可協助範圍 → 正式渠道 → 專注程序',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你嘅團隊需要喺短時間內完成一項臨時任務，但有人表示唔願意加班。你會點處理？',
 'answer': '長官，我會先了解唔願意加班嘅原因。\n\n'
           '如果係家庭、健康或其他合理困難，'
           '我會睇下有冇調整空間，'
           '例如重新分配工作或調整時段。\n\n'
           '如果只係意願問題，'
           '我會說明任務嘅緊急性同團隊影響，'
           '並請求佢考慮。\n\n'
           '我唔會強迫，'
           '但會確保願意加班嘅同事唔會因為其他人唔參與而承受不合理負擔。\n\n'
           '如果最終人手不足，'
           '我會向上級反映實際限制。\n\n'
           '我認為督察需要兼顧任務要求同同事嘅實際情況。',
 'follow': ['如果任務涉及緊急執法呢？', '如果唔願意加班嘅同事平時表現好好呢？', '你點避免團隊分化？'],
 'framework': '了解原因 → 調整空間 → 說明影響 → 保護願意者 → 反映限制',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現下屬之間流傳一些關於你嘅不實傳言，你會點處理？',
 'answer': '長官，我會先判斷傳言嘅性質同影響。\n\n'
           '如果只係無傷大雅嘅閒聊，'
           '我可能唔需要直接回應，'
           '而係繼續以一致嘅表現建立信任。\n\n'
           '如果傳言影響團隊運作或涉及嚴重指控，'
           '我會喺合適場合澄清事實，'
           '但唔會逐個同事追問來源。\n\n'
           '如果傳言涉及歧視、騷擾或誠信問題，'
           '我會按程序處理。\n\n'
           '我認為督察需要能夠承受一定嘅誤解，'
           '但同時唔可以放任不實資訊破壞團隊信任。',
 'follow': ['你試過被下屬誤解嗎？', '如果傳言係真嘅一部分呢？', '你點區分閒聊同惡意散播？'],
 'framework': '判斷性質 → 分級回應 → 澄清或程序 → 承受誤解 → 維護信任',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你被要求執行一項你個人唔認同嘅政策，你會點做？',
 'answer': '長官，我會先確保自己清楚理解政策嘅內容同理由。\n\n'
           '如果只係我個人偏好唔同，'
           '我會按要求執行，'
           '因為公務員需要服從合法政策。\n\n'
           '但如果我發現政策執行上有明顯問題，'
           '例如同現行法例衝突或造成不合理後果，'
           '我會透過適當渠道向上級反映，'
           '並提供具體事例。\n\n'
           '喺政策未改變之前，'
           '我仍然會專業咁執行，'
           '唔會因為個人唔認同而消極對待。\n\n'
           '我認為督察需要區分個人意見同專業責任。',
 'follow': ['如果政策涉及道德爭議呢？', '你試過反映意見但冇改變嗎？', '點樣唔令下屬覺得你唔支持政策？'],
 'framework': '理解政策 → 服從合法要求 → 適當渠道反映 → 專業執行 → 區分個人與責任',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現一名下屬嘅工作錯誤可能導致市民損失，但錯誤係你之前批准嘅。你會點做？',
 'answer': '長官，我會即時處理市民可能損失嘅問題，'
           '優先確保影響受到控制。\n\n'
           '然後我會向上級如實報告，'
           '包括我批准嘅部分。\n\n'
           '我唔會將責任全部推俾下屬，'
           '因為批准係我嘅決定。\n\n'
           '同時我會同下屬檢視錯誤原因，'
           '了解係程序問題、溝通問題定係判斷問題，'
           '並提出改善。\n\n'
           '我認為督察需要承擔自己嘅決定，'
           '即使後果唔理想。',
 'follow': ['如果下屬隱瞞咗部分資訊呢？', '市民已經受損點補救？', '你點避免類似錯誤？'],
 'framework': '控制影響 → 如實報告 → 承擔批准責任 → 檢視原因 → 改善',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你嘅團隊有人提出一個你認為不可行嘅建議，但佢好堅持。你會點處理？',
 'answer': '長官，我會先讓對方完整說明建議同理由。\n\n'
           '然後我會指出我認為不可行嘅具體原因，'
           '例如資源、時間、法規或風險。\n\n'
           '我唔會只講「唔得」，'
           '而係會問對方有冇考慮某啲限制，'
           '或者建議佢修改方案。\n\n'
           '如果對方仍然堅持，'
           '我會建議進行小規模試行或收集更多資料，'
           '讓事實決定。\n\n'
           '如果最終決定唔採用，'
           '我會清楚解釋原因，'
           '並肯定對方提出建議嘅積極性。',
 'follow': ['如果對方越級上報呢？', '如果建議其實有你睇唔到嘅好處呢？', '你點鼓勵團隊繼續提意見？'],
 'framework': '聆聽 → 具體原因 → 對話 → 試行或資料 → 清楚解釋 → 肯定積極性',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現有同事喺工作場所飲酒後返回崗位，你會點做？',
 'answer': '長官，我會即時處理安全風險。\n\n'
           '如果同事明顯受酒精影響，'
           '我會確保佢唔會繼續執行可能涉及安全或執法嘅工作，'
           '並通知上級。\n\n'
           '我唔會自行判斷佢是否適合繼續工作，'
           '而係按程序交由合適人員評估。\n\n'
           '同時我會留意對方是否需要醫療協助。\n\n'
           '事後我會按程序記錄同配合跟進。\n\n'
           '我認為工作場所安全同紀律唔可以妥協，'
           '但處理方式需要專業同尊重。',
 'follow': ['如果佢係你朋友呢？', '如果佢話只係飲咗少少呢？', '你點保護其他同事？'],
 'framework': '即時安全 → 停止相關工作 → 通知上級 → 醫療考慮 → 記錄配合',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你收到匿名投訴，指你嘅團隊有人歧視某類市民。你會點處理？',
 'answer': '長官，我會認真對待投訴，'
           '但唔會未經調查就認定任何人違規。\n\n'
           '我會先了解投訴嘅具體內容，'
           '包括所指嘅行為、時間、對象同頻率。\n\n'
           '如果投訴涉及嚴重指控，'
           '我會向上級匯報並按程序處理。\n\n'
           '同時我會提醒團隊專業操守要求，'
           '但唔會披露投訴細節或指控任何人。\n\n'
           '如果調查發現問題屬實，'
           '我會按要求跟進改善。\n\n'
           '如果投訴不實，'
           '我也會檢視有冇制度上需要澄清嘅地方。',
 'follow': ['如果投訴針對你信任嘅下屬呢？', '如果團隊因此氣氛緊張呢？', '點樣保護投訴人同被投訴人？'],
 'framework': '認真對待 → 了解具體 → 匯報程序 → 提醒操守 → 跟進 → 制度檢視',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你嘅團隊需要執行一項不受市民歡迎嘅檢查行動，有市民開始圍觀同起哄。你會點做？',
 'answer': '長官，我會優先確保現場安全同秩序。\n\n'
           '我會指示團隊保持冷靜，'
           '繼續按程序執行工作，'
           '但避免同市民發生不必要嘅言語衝突。\n\n'
           '如果圍觀影響行動，'
           '我會安排同事設置適當範圍，'
           '並向上級報告現場情況。\n\n'
           '如果有市民提出問題，'
           '我會安排指定同事以簡潔方式解釋行動依據，'
           '但唔會披露個別個案細節。\n\n'
           '如果出現暴力或威脅，'
           '我會按安全程序處理。',
 'follow': ['如果市民開始錄影呢？', '如果團隊有人情緒受影響呢？', '你點決定幾時需要撤退？'],
 'framework': '安全秩序 → 冷靜執行 → 設置範圍 → 報告 → 簡潔解釋 → 安全程序',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你發現自己嘅決定係錯誤嘅，但已經向團隊宣布咗。你會點做？',
 'answer': '長官，我會盡快更正。\n\n'
           '我會向團隊清楚說明之前嘅決定有誤，'
           '並解釋更正後嘅安排同原因。\n\n'
           '我唔會因為擔心影響威信而拖延或掩飾，'
           '因為錯誤嘅決定持續越久，'
           '影響越大。\n\n'
           '同時我會承擔責任，'
           '唔會將錯誤歸咎於其他人或資訊不足。\n\n'
           '事後我會檢視自己嘅決策過程，'
           '了解邊個環節可以改善。\n\n'
           '我認為承認錯誤唔會削弱領導，'
           '反而建立可信度。',
 'follow': ['你試過因為認錯而被輕視嗎？', '如果更正會造成混亂呢？', '你點避免倉促決定？'],
 'framework': '盡快更正 → 說明原因 → 不掩飾 → 承擔 → 檢視過程 → 可信度',
 'published': '', 'source': ''},

{'section': 'situation',
 'question': '你嘅下屬要求你為佢嘅錯誤保密，唔好向上級報告。你會點做？',
 'answer': '長官，我會視乎錯誤嘅性質同後果。\n\n'
           '如果係輕微且已經糾正嘅問題，'
           '而部門程序容許喺管理層面處理，'
           '我可能會喺適當範圍內處理，'
           '但唔會承諾完全保密。\n\n'
           '如果錯誤涉及市民權益、'
           '執法公正、安全或嚴重紀律問題，'
           '我必須按程序報告，'
           '唔可以因為私人關係而隱瞞。\n\n'
           '我會向對方解釋點解我需要報告，'
           '並確保報告內容準確同公平。\n\n'
           '我認為督察嘅責任包括維護制度嘅完整性。',
 'follow': ['如果對方係你最好嘅朋友呢？', '如果錯誤只係一時疏忽呢？', '你點樣喺報告同時支持對方？'],
 'framework': '視乎性質 → 輕微管理處理 → 嚴重必須報告 → 解釋 → 準確公平',
 'published': '', 'source': ''},

# ============================================================
# SECTION: DEPARTMENT (原 13 题 + 新增 20 题 = 33 题)
# ============================================================

{'section': 'department',
 'question': '你可唔可以介紹香港海關嘅主要職能？',
 'answer': '長官，我會將香港海關嘅主要工作分為四個範疇。\n'
           '\n'
           '第一，保障社會安全，包括反走私、\n'
           '緝毒及維護國家安全等職責。\n'
           '\n'
           '第二，保障政府收入，\n'
           '包括應課稅品嘅稅收保障及徵收工作。\n'
           '\n'
           '第三，維護市場秩序，\n'
           '例如保障知識產權、消費者權益，\n'
           '以及監管指定行業。\n'
           '\n'
           '第四，便利合法商貿，\n'
           '包括改善清關服務、推動貿易數字化，\n'
           '以及加強同其他海關機構嘅合作。\n'
           '\n'
           '我認為香港海關嘅特色，\n'
           '係需要同時兼顧公共安全、經濟發展同市民利益。\n'
           '\n'
           '作為督察，\n'
           '除咗要了解各項工作，\n'
           '亦需要確保團隊以專業同公平嘅態度履行責任。',
 'follow': ['邊一項工作最容易被市民忽略？', '點解便利商貿都係海關嘅工作？', '你最希望接觸邊個範疇？'],
 'framework': '社會安全 → 稅收保障 → 市場秩序 → 便利商貿 → 督察角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關督察嘅主要職責係咩？',
 'answer': '長官，海關督察嘅工作可以分為前線職責、\n'
           '人員監督及行政管理三方面。\n'
           '\n'
           '前線方面，\n'
           '督察需要帶領及參與相關執法工作，\n'
           '例如保障稅收、反走私、緝毒同保護知識產權。\n'
           '\n'
           '管理方面，\n'
           '需要監督轄下同事嘅工作，\n'
           '確保工作質素、紀律同專業標準。\n'
           '\n'
           '行政方面，\n'
           '需要協助高級督察處理人事及辦公室事務。\n'
           '\n'
           '我亦明白呢個職位涉及不定時工作，\n'
           '需要具備適應能力同承擔精神。\n'
           '\n'
           '我認為督察最重要嘅責任，\n'
           '係令團隊清楚知道工作目標，\n'
           '並對自己作出嘅決定負責。',
 'follow': ['行政工作點解重要？', '督察同關員嘅責任有咩分別？', '你覺得最難適應係邊一方面？'],
 'framework': '前線工作 → 人員監督 → 行政管理 → 工作要求 → 個人理解',
 'published': '',
 'source': 'https://www.customs.gov.hk/tc/about-us/recruitment-information/inspector/index.html'},

{'section': 'department',
 'question': 'What are the main responsibilities of an Inspector of Customs and Excise?',
 'answer': 'An Inspector is responsible for both frontline duties\n'
           'and supervision.\n'
           '\n'
           'The role includes leading and participating in work\n'
           'related to revenue protection, anti-smuggling,\n'
           'anti-narcotics and intellectual property protection.\n'
           '\n'
           'Inspectors also supervise the work of their team\n'
           'and assist Senior Inspectors with personnel matters\n'
           'and office administration.\n'
           '\n'
           'In my view, these responsibilities are closely connected.\n'
           'An Inspector must understand frontline difficulties\n'
           'before making decisions about staffing and workload.\n'
           '\n'
           'The position therefore requires integrity, communication,\n'
           'sound judgement and the ability to remain accountable\n'
           'for the performance of a team.',
 'follow': ['Why is administrative work important?',
            'Which responsibility would be most challenging for you?',
            'How would you support an inexperienced officer?'],
 'framework': 'Frontline duties → Supervision → Administration → Leadership',
 'published': '',
 'source': 'https://www.customs.gov.hk/tc/about-us/recruitment-information/inspector/index.html'},

{'section': 'department',
 'question': '香港海關嘅抱負、使命同信念有咩分別？',
 'answer': '長官，我理解抱負係部門希望達到嘅長遠方向，\n'
           '使命係部門需要履行嘅具體責任，\n'
           '而信念就係同事履行職責時應該遵守嘅價值觀。\n'
           '\n'
           '例如維護國家安全、\n'
           '保障社會利益同促進合法貿易，\n'
           '反映海關嘅整體發展方向。\n'
           '\n'
           '而保障稅收、知識產權同消費者權益，\n'
           '就係實際工作例子。\n'
           '\n'
           '至於信念，\n'
           '包括愛國和忠誠、專業和尊重、\n'
           '合法和公正、問責和誠信、\n'
           '遠見和創新。\n'
           '\n'
           '如果我成為督察，\n'
           '我會將呢啲價值觀落實喺日常工作，\n'
           '例如公平分配工作、\n'
           '如實記錄問題同尊重不同服務對象。',
 'follow': ['你覺得邊一項信念最難實踐？', '點解遠見同創新對海關重要？', '如果效率同公平出現張力，你點處理？'],
 'framework': '抱負＝方向 → 使命＝責任 → 信念＝行事原則 → 實際例子',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '香港海關同入境事務處有咩分別？',
 'answer': '長官，簡單而言，\n'
           '香港海關喺口岸主要處理貨物、\n'
           '行李同相關物品嘅清關及管制事宜，\n'
           '而入境事務處主要處理人員出入境、\n'
           '旅行證件同逗留資格等事宜。\n'
           '\n'
           '例如一名旅客抵港，\n'
           '入境處負責處理佢嘅入境手續，\n'
           '海關就負責相關物品嘅申報及清關事宜。\n'
           '\n'
           '不過，兩個部門嘅職責並唔只限於口岸。\n'
           '香港海關亦負責消費者保障、\n'
           '知識產權同多項商貿監管工作。\n'
           '\n'
           '我認為前線人員需要清楚自己嘅職權，\n'
           '亦要懂得將查詢轉介俾適當部門。',
 'follow': ['海關有冇市區工作？', '旅客問你簽證問題，你會點回答？', '兩個部門可以點樣改善協作？'],
 'framework': '主要職能 → 旅客例子 → 口岸以外工作 → 跨部門合作',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '點解香港係自由港，但係仍然需要香港海關？',
 'answer': '長官，自由港並唔代表完全冇進出口規管。\n'
           '\n'
           '香港一般唔對進出口貨物徵收關稅，\n'
           '但仍然有應課稅品制度，\n'
           '亦有不同類別貨物需要遵守相關規定。\n'
           '\n'
           '海關除咗保障稅收，\n'
           '亦負責反走私、緝毒、\n'
           '保障知識產權同消費者權益等工作。\n'
           '\n'
           '對國際貿易中心而言，\n'
           '有效嘅監管有助建立一個公平、\n'
           '可靠同可預期嘅營商環境。\n'
           '\n'
           '所以我認為自由貿易同有效監管\n'
           '係可以互相配合嘅。',
 'follow': ['關稅同應課稅品稅款有咩分別？', '香港有邊幾類應課稅品？', '如果取消海關，會有咩影響？'],
 'framework': '自由港概念 → 規管需要 → 海關職能 → 商貿信譽',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '香港有邊四類應課稅品？',
 'answer': '長官，香港四類應課稅品分別係：\n'
           '\n'
           '第一，酒類；\n'
           '第二，煙草；\n'
           '第三，若干碳氫油類；\n'
           '第四，甲醇。\n'
           '\n'
           '海關負責相關稅收保障及徵收工作。\n'
           '\n'
           '需要注意，屬於應課稅品類別，\n'
           '唔代表所有相關產品都適用相同稅率，\n'
           '部分產品可以有零稅率或其他適用安排。\n'
           '\n'
           '因此，向市民提供資料時，\n'
           '我會以最新官方稅率表及適用規定為準。',
 'follow': ['點解應課稅品唔等於所有商品？', '邊啲酒類可以適用零稅率？', '保障稅收對守法商戶有咩意義？'],
 'framework': '四類貨品 → 稅收職責 → 稅率差異 → 官方核實',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '你點樣向第一次來港嘅旅客解釋紅綠通道？',
 'answer': '長官，我會用簡單語言解釋，\n'
           '紅通道係申報通道，\n'
           '綠通道係毋須申報通道。\n'
           '\n'
           '如果旅客攜有需要申報嘅物品，\n'
           '例如受管制物品、\n'
           '不符合免稅優惠或超出豁免數量嘅應課稅品，\n'
           '就應該按要求使用紅通道。\n'
           '\n'
           '另外，經指明管制站抵港，\n'
           '如果攜有總值高於十二萬港元或等值外幣\n'
           '嘅現金類物品，亦需要按規定申報。\n'
           '\n'
           '如果旅客唔肯定自己嘅情況，\n'
           '我會鼓勵佢主動向海關人員查詢，\n'
           '而唔係自行猜測。',
 'follow': ['紅通道係咪代表旅客已經犯法？', '申報係咪等於一定可以攜帶有關物品？', '你點樣協助唔熟悉香港規定嘅旅客？'],
 'framework': '通道用途 → 申報情況 → 現金類物品 → 主動查詢',
 'published': '',
 'source': 'https://www.customs.gov.hk/tc/service-enforcement-information/passenger-clearance/red-green-channel-system/index.html'},

{'section': 'department',
 'question': '十二萬港元係咪旅客可以攜帶現金入境嘅最高限額？',
 'answer': '長官，十二萬港元係相關申報制度嘅門檻，\n'
           '唔應該簡單理解為攜帶現金嘅最高限額。\n'
           '\n'
           '經指明管制站抵達香港嘅人士，\n'
           '如果管有總值高於十二萬港元\n'
           '或等值外幣嘅現金類物品，\n'
           '需要按照規定作出申報。\n'
           '\n'
           '制度涉及嘅物品亦唔只係紙幣，\n'
           '仲包括符合相關定義嘅不記名可轉讓票據。\n'
           '\n'
           '我認為向旅客解釋時，\n'
           '最重要係分清楚申報責任同禁止攜帶嘅分別，\n'
           '避免令人誤以為申報本身代表違法。',
 'follow': ['現金類物品包括啲咩？', '外幣應唔應該計算在內？', '點解香港需要呢個制度？'],
 'framework': '門檻並非上限 → 適用情況 → 物品範圍 → 制度目的',
 'published': '',
 'source': 'https://www.customs.gov.hk/tc/service-enforcement-information/passenger-clearance/red-green-channel-system/index.html'},

{'section': 'department',
 'question': '咩係香港認可經濟營運商計劃（AEO）？',
 'answer': '長官，AEO 即係 Authorized Economic Operator。\n'
           '\n'
           '香港認可經濟營運商計劃係一項自願參與嘅認證制度，\n'
           '鼓勵參與國際供應鏈嘅企業\n'
           '建立良好嘅管理及安全標準。\n'
           '\n'
           '符合相關要求嘅企業，\n'
           '可以獲得認證及享有相應嘅貿易便利。\n'
           '\n'
           '我認為計劃嘅重要性，\n'
           '係將海關同業界由單純監管關係，\n'
           '發展成共同維護合法貿易嘅合作夥伴。\n'
           '\n'
           '對香港而言，\n'
           '呢種合作有助提高物流效率，\n'
           '亦有助維持國際商貿信譽。',
 'follow': ['中小企參與有咩困難？', 'AEO互認安排係咩意思？', '你會點樣向業界推廣呢項計劃？'],
 'framework': '英文全寫 → 自願認證 → 企業效益 → 香港競爭力',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '咩係內地與香港貨物「一單兩報」？',
 'answer': '長官，「一單兩報」係便利內地同香港\n'
           '跨境貨運資料提交嘅安排。\n'
           '\n'
           '企業可以透過相關服務重用道路貨物資料，\n'
           '減少兩地申報時重複輸入相同內容嘅需要。\n'
           '\n'
           '對業界而言，\n'
           '可以節省行政時間，\n'
           '減少重複輸入造成嘅錯誤，\n'
           '亦有助降低處理文件嘅成本。\n'
           '\n'
           '不過，便利措施唔代表取消申報責任，\n'
           '企業仍然需要確保資料準確，\n'
           '並遵守兩地適用要求。\n'
           '\n'
           '我認為呢項安排體現咗\n'
           '兩地透過制度銜接改善物流效率。',
 'follow': ['一單兩報同貿易單一窗口有咩分別？', '點解數據準確性仍然重要？', '對大灣區中小企有咩好處？'],
 'framework': '安排目的 → 減少重複 → 企業效益 → 合規責任',
 'published': '',
 'source': 'https://www.customs.gov.hk/tc/service-enforcement-information/trade-facilitation/single-submission-for-dual-declaration/index.html'},

{'section': 'department',
 'question': '你可唔可以解釋『中轉易』對香港物流業嘅作用？',
 'answer': '長官，「中轉易」係自由貿易協定中轉貨物便利計劃。\n'
           '\n'
           '部分自由貿易協定對經第三地中轉嘅貨物，\n'
           '設有特定運輸及未再加工要求。\n'
           '\n'
           '香港海關透過相關服務，\n'
           '協助符合條件嘅貿易商取得中轉確認書，\n'
           '以支持佢哋向有關進口地申請關稅優惠。\n'
           '\n'
           '呢項安排嘅價值，\n'
           '係令企業選擇香港作為中轉地時，\n'
           '仍然有機會符合相關優惠要求。\n'
           '\n'
           '我認為有助提升香港作為物流樞紐嘅吸引力，\n'
           '但最終優惠資格仍然要視乎適用協定及進口地規定。',
 'follow': ['中轉確認書有咩作用？', '點解貨物有冇再加工咁重要？', '係咪取得確認書就一定享有優惠？'],
 'framework': '協定背景 → 中轉服務 → 確認書 → 經濟效益 → 限制',
 'published': '',
 'source': 'https://www.customs.gov.hk/tc/service-enforcement-information/trade-facilitation/fta/index.html'},

{'section': 'department',
 'question': '咩係貿易單一窗口？點解對香港重要？',
 'answer': '長官，貿易單一窗口（Trade Single Window）\n'
           '係一個方便業界向政府提交貿易文件嘅電子平台。\n'
           '\n'
           '傳統上，企業可能需要透過不同渠道處理文件，\n'
           '增加行政時間同重複輸入資料嘅機會。\n'
           '\n'
           '透過一站式電子服務，\n'
           '可以改善文件提交同處理流程，\n'
           '亦有助企業掌握進度。\n'
           '\n'
           '我認為推動數字化除咗要考慮效率，\n'
           '亦要重視系統穩定、資料保障、\n'
           '用戶培訓同中小企嘅適應能力。\n'
           '\n'
           '作為督察，我會重視前線使用者嘅意見，\n'
           '協助將實際問題反映俾相關單位。',
 'follow': ['如果中小企唔熟悉電子服務呢？', '電子化最大挑戰係咩？', '你會點衡量平台有冇改善效率？'],
 'framework': '平台定位 → 傳統困難 → 改善 → 風險 → 督察角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '《商品說明條例》涉及邊六類主要不良營商手法？',
 'answer': '長官，相關六類不良營商手法包括：\n'
           '\n'
           '一、就服務作出虛假商品說明；\n'
           '二、誤導性遺漏；\n'
           '三、具威嚇性的營業行為；\n'
           '四、餌誘式廣告宣傳；\n'
           '五、先誘後轉銷售行為；\n'
           '六、不當地接受付款。\n'
           '\n'
           '例如商戶推廣服務時，\n'
           '將重要限制隱藏喺消費者難以留意嘅位置，\n'
           '就可能引起誤導性遺漏方面嘅問題。\n'
           '\n'
           '不過，實際個案需要根據完整事實、\n'
           '證據同法例要求作出判斷，\n'
           '唔可以單憑消費者不滿就認定商戶違法。\n'
           '\n'
           '我認為海關除咗依法跟進，\n'
           '亦需要透過宣傳教育及合規推廣，\n'
           '減少市民受到不良營商手法影響。',
 'follow': ['餌誘式廣告同先誘後轉有咩分別？', '健身中心結業係咪一定違法？', '點解消費者教育都重要？'],
 'framework': '六類行為 → 生活例子 → 證據要求 → 預防措施',
 'published': '',
 'source': 'https://www.customs.gov.hk/tc/service-enforcement-information/consumer-protection/trade-desc/unfair/index.html'},

{'section': 'department',
 'question': '海關可以點樣保障預繳式消費嘅市民？',
 'answer': '長官，我認為可以從三方面理解。\n'
           '\n'
           '第一，依法跟進懷疑不良營商手法，\n'
           '例如有關商戶接受付款時嘅實際情況。\n'
           '\n'
           '第二，向業界推廣合規經營，\n'
           '鼓勵商戶清楚交代合約期限、\n'
           '服務內容、收費及退款安排。\n'
           '\n'
           '第三，加強消費者教育，\n'
           '提醒市民唔好單純因為折扣而購買\n'
           '超出自己需要嘅長期服務。\n'
           '\n'
           '我亦認為需要分清楚刑事執法同私人追討。\n'
           '即使海關跟進投訴，\n'
           '亦唔代表消費者一定可以取回款項。\n'
           '\n'
           '長遠而言，提升交易透明度，\n'
           '對消費者同守法商戶都有好處。',
 'follow': ['你贊唔贊成設立冷靜期？', '第三方託管有咩好處同限制？', '點平衡消費者保障同商戶營運需要？'],
 'framework': '執法 → 合規推廣 → 消費教育 → 制度限制',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '知識產權同版權有咩分別？',
 'answer': '長官，知識產權係一個較廣泛嘅概念，\n'
           '包括版權、商標、專利及外觀設計等不同權利。\n'
           '\n'
           '版權係知識產權其中一種，\n'
           '主要保障符合條件嘅原創作品，\n'
           '例如文章、音樂、圖片及電腦程式。\n'
           '\n'
           '商標就主要涉及用作識別商品或服務來源嘅標記。\n'
           '\n'
           '例如一件球衣，\n'
           '上面嘅品牌標誌可能涉及商標，\n'
           '而印刷圖案亦可能涉及版權。\n'
           '\n'
           '我認為保障知識產權可以鼓勵創作，\n'
           '亦可以避免守法商戶受到不公平競爭。',
 'follow': ['網上圖片係咪可以隨便使用？', '二次創作係咪一定侵權？', '侵權活動對香港商貿有咩影響？'],
 'framework': '上位概念 → 版權 → 商標 → 生活例子 → 公共利益',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '咩係智慧海關？你認為科技可以完全取代海關人員嗎？',
 'answer': '長官，我理解智慧海關係利用數碼科技\n'
           '改善海關服務、行政管理、\n'
           '案件管理同便利商貿等工作。\n'
           '\n'
           '例如電子文件提交同虛擬服務大使，\n'
           '可以令市民更方便取得一般資訊，\n'
           '亦減少同事重複處理相同查詢。\n'
           '\n'
           '不過，我唔認為科技可以完全取代海關人員。\n'
           '\n'
           '涉及複雜個案、查詢人特殊需要、\n'
           '公平判斷同管理責任時，\n'
           '仍然需要有經過培訓嘅人員負責。\n'
           '\n'
           '我認為科技應該協助人員提升工作質素，\n'
           '而唔係成為逃避責任嘅理由。',
 'follow': ['如果人工智能提供錯誤答案呢？', '點樣保障市民個人資料？', '你認為邊類公共服務最值得電子化？'],
 'framework': '智慧海關概念 → 服務例子 → 科技限制 → 人員問責',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '你認識香港海關青年發展計劃 Customs YES 嗎？',
 'answer': '長官，Customs YES 係香港海關推動青年發展嘅計劃。\n'
           '\n'
           '計劃透過同海關工作相關嘅活動，\n'
           '協助青年建立守法意識、團隊精神、\n'
           '社會責任同更廣闊嘅視野。\n'
           '\n'
           '其中四個發展方向包括\n'
           'Calibre、Customs、Community 同 Country，\n'
           '分別涉及個人發展、海關、社會同國家。\n'
           '\n'
           '如果由我設計活動，\n'
           '我會考慮安排模擬消費者投訴工作坊，\n'
           '等青年學習分辨事實同意見，\n'
           '並了解如何保障自己及尊重他人權益。\n'
           '\n'
           '我認為青年工作嘅價值，\n'
           '唔單止係介紹海關職業，\n'
           '亦係培養負責任嘅公民。',
 'follow': ['你有冇參加過相關活動？', '如果冇參加，點解？', '你會點樣吸引更多青年參加？'],
 'framework': '計劃目的 → 四個方向 → 活動建議 → 社會價值',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '香港海關點解需要參與國際合作？',
 'answer': '長官，香港係國際貿易同物流中心，\n'
           '好多貨物同商業活動涉及多個司法管轄區。\n'
           '\n'
           '如果每個地方只考慮自己嘅程序，\n'
           '企業可能需要面對大量重複行政工作，\n'
           '亦較難有效處理跨境問題。\n'
           '\n'
           '因此，我認為海關可以透過國際交流、\n'
           '人員培訓、合規合作同互認安排，\n'
           '促進不同海關機構之間嘅理解。\n'
           '\n'
           '例如認可經濟營運商互認安排，\n'
           '可以令符合要求嘅企業\n'
           '喺不同地區享有相應便利。\n'
           '\n'
           '同時，國際合作需要尊重各地法律、\n'
           '資料保密同授權範圍。',
 'follow': ['世界海關組織有咩作用？', '互認安排對中小企有咩幫助？', '如果兩地規定不同，你會點處理？'],
 'framework': '跨境背景 → 合作需要 → 合作例子 → 法律及保密界線',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '香港海關點樣監管金錢服務經營者？',
 'answer': '長官，海關負責監管金錢服務經營者，'
           '包括匯款代理同貨幣兌換商。\n\n'
           '監管工作包括發牌、'
           '檢查經營者是否符合法定要求，'
           '以及打擊無牌經營。\n\n'
           '我認為呢項工作同打擊洗錢及恐怖分子資金籌集密切相關，'
           '因為金錢服務可能被利用作資金轉移渠道。\n\n'
           '對市民而言，'
           '使用持牌經營者亦有一定保障。\n\n'
           '如果成為督察，'
           '我會確保團隊理解監管要求背後嘅目的，'
           '而唔係只係檢查文件。',
 'follow': ['無牌經營有咩風險？', '點樣識別可疑交易？', '海關點樣向市民宣傳使用持牌經營者？'],
 'framework': '職責範圍 → 發牌檢查 → 打擊無牌 → 洗錢風險 → 市民保障',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '咩係貴金屬及寶石交易商監管制度？',
 'answer': '長官，香港海關負責監管貴金屬及寶石交易商，'
           '相關制度涉及打擊洗錢及恐怖分子資金籌集。\n\n'
           '制度要求符合指明交易嘅交易商註冊，'
           '並遵守客戶盡職審查同紀錄保存等要求。\n\n'
           '呢項監管嘅背景係貴金屬同寶石具有高價值同易攜帶嘅特點，'
           '可能被利用作洗錢工具。\n\n'
           '我認為海關透過監管維護香港珠寶貿易嘅信譽，'
           '同時支持整體反洗錢工作。',
 'follow': ['點解珠寶業需要特別監管？', '註冊同發牌有咩分別？', '中小型交易商面對咩困難？'],
 'framework': '制度目的 → 要求 → 風險背景 → 香港利益',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣打擊洗錢及恐怖分子資金籌集？',
 'answer': '長官，海關喺打擊洗錢方面嘅角色主要透過監管特定行業實現。\n\n'
           '包括監管金錢服務經營者同貴金屬及寶石交易商，'
           '要求佢哋進行客戶盡職審查同保存紀錄。\n\n'
           '海關亦會與其他執法部門合作，'
           '處理可疑交易報告同相關調查。\n\n'
           '我認為前線督察需要理解，'
           '合規檢查唔只係行政工作，'
           '而係整體反洗錢體系嘅一部分。',
 'follow': ['海關同聯合財富情報組有咩分別？', '點樣平衡監管同業界便利？', '前線點識別可疑情況？'],
 'framework': '角色定位 → 監管行業 → 部門合作 → 督察理解',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '香港海關點樣處理應課稅品嘅「以罰款代替檢控」？',
 'answer': '長官，根據《應課稅品條例》，'
           '海關關長或獲授權人員有法定酌情權，'
           '可就特定輕微違例個案收取罰款及應繳稅款，'
           '以代替正式檢控。\n\n'
           '呢個安排適用於例如入境旅客攜帶超額免稅煙酒而未申報嘅情況。\n\n'
           '我認為酌情權嘅行使需要一致同透明，'
           '唔可以隨意決定。\n\n'
           '督察需要確保下屬明白何時適用、'
           '程序要求同紀錄責任。',
 'follow': ['點決定幾時用酌情權？', '以罰款代替檢控會唔會令人覺得執法鬆懈？', '督察點確保下屬一致行使酌情權？'],
 'framework': '法律依據 → 適用情況 → 一致性要求 → 督察監督角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣保障消費者喺網購中嘅權益？',
 'answer': '長官，海關可以從執法同教育兩方面保障網購消費者。\n\n'
           '執法方面，'
           '《商品說明條例》涵蓋網上交易中嘅虛假商品說明、'
           '誤導性遺漏等不良營商手法。\n\n'
           '海關會根據投訴同情報跟進懷疑違規個案。\n\n'
           '教育方面，'
           '海關提醒消費者保留交易紀錄、'
           '留意賣家身份同條款，'
           '並光顧信譽良好嘅商戶。\n\n'
           '我認為網購涉及跨境元素，'
           '消費者需要特別注意賣家所在地同適用法律。',
 'follow': ['跨境網購點監管？', '平台有咩責任？', '點樣令消費者知道舉報渠道？'],
 'framework': '執法依據 → 投訴跟進 → 消費者教育 → 跨境限制',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '咩係「快速行動隊」？',
 'answer': '長官，海關設有快速行動隊處理短期留港旅客嘅緊急投訴，'
           '特別係涉及不良營商手法嘅個案。\n\n'
           '行動隊會即時轉介個案俾調查人員作優先處理。\n\n'
           '我認為呢個安排嘅價值，'
           '係針對旅客停留時間短嘅特點，'
           '避免投訴因為程序需時而無法跟進。\n\n'
           '督察需要確保團隊了解轉介標準同紀錄要求，'
           '令行動隊同調查人員之間嘅銜接順暢。',
 'follow': ['點決定邊啲個案優先？', '如果投訴唔成立呢？', '行動隊同一般調查有咩分別？'],
 'framework': '功能 → 旅客特殊性 → 轉介機制 → 督察協調角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣向業界推廣合規？',
 'answer': '長官，我認為合規推廣可以分為事前同事後兩部分。\n\n'
           '事前方面，'
           '海關可以透過研討會、指引、'
           '現場諮詢同網上資訊，'
           '協助業界了解要求。\n\n'
           '事後方面，'
           '當發現常見問題，'
           '海關可以發布針對性提醒，'
           '減少同類違規重複出現。\n\n'
           '例如喺珠寶展設立服務櫃枱，'
           '就係事前推廣嘅例子。\n\n'
           '我認為督察可以透過前線經驗，'
           '反映業界常見困難，'
           '協助改善推廣內容。',
 'follow': ['合規推廣會唔會削弱執法？', '點衡量推廣成效？', '中小企點樣先願意參與？'],
 'framework': '事前推廣 → 事後提醒 → 例子 → 督察貢獻',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理瀕危物種走私？',
 'answer': '長官，海關根據《保護瀕危動植物物種條例》'
           '管制瀕危物種嘅進出口。\n\n'
           '前線工作包括檢查旅客行李同貨物，'
           '識別懷疑受管制物種。\n\n'
           '當發現懷疑個案，'
           '海關會檢取相關物品，'
           '並轉交漁農自然護理署跟進。\n\n'
           '我認為海關嘅角色係邊境把關，'
           '而跨部門合作同公眾教育同樣重要。\n\n'
           '督察需要確保團隊了解常見嘅瀕危物種品種同偽裝方式。',
 'follow': ['點樣識別偽裝嘅瀕危物種？', '網購渠道點監管？', '點樣同漁護署協作？'],
 'framework': '法律依據 → 前線檢查 → 轉介漁護署 → 跨部門 → 督察培訓角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理非法進口動物？',
 'answer': '長官，非法進口動物可能涉及《狂犬病規例》等法例。\n\n'
           '海關喺口岸檢查旅客行李同貨物，'
           '截查懷疑非法進口嘅動物。\n\n'
           '發現個案後，'
           '海關會拘捕相關人士，'
           '並將動物轉交漁農自然護理署跟進。\n\n'
           '我認為呢類案件涉及動物福利同公共衛生風險，'
           '督察需要確保團隊謹慎處理動物，'
           '同時按程序保存證據。',
 'follow': ['點樣處理動物嘅安全？', '如果動物有病徵呢？', '點樣向旅客解釋規定？'],
 'framework': '法例 → 口岸檢查 → 拘捕轉介 → 動物福利公共衛生 → 督察要求',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣參與國際海關組織嘅工作？',
 'answer': '長官，香港海關係世界海關組織嘅成員，'
           '亦參與亞太經濟合作組織嘅相關事務。\n\n'
           '香港海關於2024年獲選出任世界海關組織亞太區副主席，'
           '並於2026年成功連任。\n\n'
           '參與國際組織嘅工作包括協調區域合作、'
           '交流最佳做法同推動貿易便利。\n\n'
           '我認為呢啲工作有助香港維持國際商貿中心地位，'
           '亦令部門人員接觸到不同海關嘅經驗。',
 'follow': ['副主席角色有咩實際工作？', '國際合作對前線有咩幫助？', '點樣將國際經驗帶回本地？'],
 'framework': '組織成員 → 領導角色 → 工作內容 → 香港利益',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣利用科技改善服務？',
 'answer': '長官，海關運用科技嘅例子包括電子文件驗證平台同影像分析系統。\n\n'
           '電子服務可以減少業界重複提交資料，'
           '影像分析可以協助前線識別可疑情況。\n\n'
           '我認為科技嘅價值在於提升效率同準確性，'
           '但唔可以取代人員嘅判斷同問責。\n\n'
           '督察需要確保團隊懂得使用科技工具，'
           '同時理解其限制同資料保障要求。',
 'follow': ['科技故障點算？', '點樣保障個人資料？', '前線點反映科技工具嘅問題？'],
 'framework': '科技例子 → 效益 → 限制 → 督察角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '咩係「慧盾」同「ValidAP」？',
 'answer': '長官，根據香港海關資料，'
           '「慧盾」係影像分析系統，'
           '協助前線分析影像資料。\n\n'
           '「ValidAP」係電子文件驗證平台，'
           '用於驗證相關文件嘅真確性。\n\n'
           '我認為呢兩項工具反映海關推動智慧海關嘅方向，'
           '即利用科技提升查驗效率同可靠性。\n\n'
           '督察需要了解呢啲工具嘅用途同限制，'
           '並確保團隊正確使用。',
 'follow': ['呢啲工具取代咗咩人手工作？', '驗證失敗點處理？', '點樣防止系統被濫用？'],
 'framework': '工具功能 → 智慧海關方向 → 督察理解',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理貿易單一窗口嘅用戶支援？',
 'answer': '長官，貿易單一窗口係電子平台，'
           '讓業界提交貿易文件。\n\n'
           '用戶支援可以包括指引、常見問題、'
           '技術協助同培訓。\n\n'
           '我認為支援嘅重點係令不同規模嘅企業都能使用，'
           '特別係資源較少嘅中小企。\n\n'
           '督察可以透過前線接觸使用者，'
           '反映平台嘅實際問題同改善建議。',
 'follow': ['中小企最常遇到咩困難？', '點樣支援唔熟悉科技嘅用戶？', '平台故障時點維持服務？'],
 'framework': '平台功能 → 支援範圍 → 中小企需要 → 督察反饋角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理跨境電商帶嚟嘅執法挑戰？',
 'answer': '長官，跨境電商涉及大量小包裹，'
           '對海關嘅風險管理同查驗能力帶來挑戰。\n\n'
           '我認為海關需要以風險為本，'
           '結合情報同數據分析，'
           '識別高風險貨物，'
           '同時便利低風險貿易。\n\n'
           '平台亦可以提供可辨識資料，'
           '協助海關區分正常交易同可疑活動。\n\n'
           '督察需要理解呢種平衡，'
           '避免一刀切嘅執法思維。',
 'follow': ['點樣決定邊啲包裹查驗？', '平台責任同海關責任點分工？', '低價值貨物點監管？'],
 'framework': '挑戰 → 風險為本 → 平台資料 → 平衡思維 → 督察格局',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣保障知識產權喺網上市場嘅執法？',
 'answer': '長官，網上市場嘅知識產權執法涉及監察、'
           '投訴處理同與平台合作。\n\n'
           '海關可以根據情報同投訴，'
           '跟進懷疑侵權活動。\n\n'
           '與平台合作可以包括要求提供資料、'
           '移除侵權內容或協助調查。\n\n'
           '我認為督察需要了解網上執法嘅限制，'
           '例如跨境因素同匿名賣家，'
           '並確保團隊按程序收集證據。',
 'follow': ['平台唔合作點算？', '網上證據點保存？', '點樣向消費者宣傳正版意識？'],
 'framework': '執法範圍 → 情報投訴 → 平台合作 → 限制 → 督察證據要求',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理涉及未成年人嘅執法個案？',
 'answer': '長官，處理涉及未成年人嘅個案需要特別謹慎。\n\n'
           '海關會注意保障未成年人嘅私隱同權益，'
           '並按適用程序通知適當人士。\n\n'
           '溝通方式需要適齡，'
           '避免令未成年人感到過度壓力或不必要嘅標籤。\n\n'
           '我認為督察需要確保團隊了解相關程序要求，'
           '並喺執法同時考慮長遠影響。',
 'follow': ['幾時需要通知家長？', '未成年人有冇緘默權？', '點樣避免校園標籤效應？'],
 'framework': '特別謹慎 → 私隱權益 → 程序通知 → 適齡溝通 → 督察監督',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理涉及精神健康狀況人士嘅個案？',
 'answer': '長官，處理涉及精神健康狀況人士嘅個案，'
           '需要兼顧執法程序同當事人嘅實際需要。\n\n'
           '前線人員應該保持冷靜，'
           '避免刺激對方，'
           '並在適當時候尋求醫療或專業支援。\n\n'
           '海關亦需要按程序記錄同轉介。\n\n'
           '我認為督察需要確保團隊知道幾時應該優先處理安全同醫療需要，'
           '而唔係只顧程序。',
 'follow': ['點判斷對方有精神健康狀況？', '如果對方拒絕合作呢？', '點樣保障其他在場人士安全？'],
 'framework': '兼顧執法與需要 → 冷靜 → 尋求支援 → 記錄轉介 → 督察判斷',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理傳媒查詢？',
 'answer': '長官，傳媒查詢需要按部門既定程序處理。\n\n'
           '前線人員通常唔應該自行回應，'
           '而係轉交指定發言人或新聞組。\n\n'
           '如果涉及正在調查嘅個案，'
           '更加需要避免披露影響調查或侵犯私隱嘅資料。\n\n'
           '我認為督察需要確保團隊清楚傳媒應對界線，'
           '並喺需要時協助提供準確事實。',
 'follow': ['如果傳媒已經拍到片段呢？', '點樣回應唔准確嘅報道？', '前線人員可以講咩？'],
 'framework': '既定程序 → 轉交發言人 → 調查保密 → 私隱 → 督察提醒角色',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣處理市民嘅表揚或感謝？',
 'answer': '長官，市民表揚可以係對團隊嘅正面反饋，'
           '但需要按部門程序處理。\n\n'
           '如果表揚涉及禮物或金錢，'
           '必須拒絕並按利益申報要求處理。\n\n'
           '如果只係口頭或書面感謝，'
           '可以按程序記錄或轉達。\n\n'
           '我認為督察需要確保團隊明白，'
           '接受表揚唔等於可以接受利益，'
           '界線需要清晰。',
 'follow': ['表揚信應唔應該公開？', '如果市民堅持送禮呢？', '點樣用表揚鼓勵團隊？'],
 'framework': '正面反饋 → 程序處理 → 禮物拒絕 → 界線清晰',
 'published': '', 'source': ''},

{'section': 'department',
 'question': '海關點樣確保前線人員嘅安全？',
 'answer': '長官，前線安全涉及裝備、培訓、程序同風險評估。\n\n'
           '海關會提供必要裝備同訓練，'
           '並訂明不同情況嘅安全程序。\n\n'
           '督察嘅角色係確保團隊了解程序、'
           '唔會因為趕時間或習慣而忽略安全步驟。\n\n'
           '我認為安全唔係阻止執法，'
           '而係令執法可以持續同專業咁進行。',
 'follow': ['如果安全程序影響效率呢？', '點樣鼓勵人員報告安全隱患？', '督察點處理違反安全程序嘅行為？'],
 'framework': '裝備培訓程序 → 督察確保 → 安全與效率 → 報告文化',
 'published': '', 'source': ''},

# ============================================================
# SECTION: NATIONAL (原 4 题 + 新增 12 题 = 16 题)
# ============================================================

{'section': 'national',
 'question': '香港海關可以點樣配合粵港澳大灣區發展？',
 'answer': '長官，我認為香港海關可以從三方面配合大灣區發展。\n'
           '\n'
           '第一，便利跨境物流。\n'
           '例如改善貿易文件提交安排，\n'
           '減少業界重複處理相同資料嘅時間。\n'
           '\n'
           '第二，加強兩地及三地海關之間嘅溝通，\n'
           '令企業同旅客更加容易了解不同地方嘅要求。\n'
           '\n'
           '第三，維護公平及可靠嘅商貿環境，\n'
           '確保便利措施同合規責任可以同時落實。\n'
           '\n'
           '我認為大灣區發展唔單止係增加交通基建，\n'
           '更加需要改善制度同服務之間嘅銜接。\n'
           '\n'
           '海關作為連接業界同政府嘅其中一個部門，\n'
           '可以透過前線經驗提出改善建議。',
 'follow': ['一單兩報點樣配合大灣區發展？', '你認為制度銜接最大困難係咩？', '點樣避免中小企被忽略？'],
 'framework': '物流便利 → 區域合作 → 合規要求 → 制度銜接',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '你點樣理解『一國兩制』下香港維持單獨關稅區嘅意義？',
 'answer': '長官，我認為單獨關稅區嘅安排，\n'
           '令香港能夠按照自身嘅經濟及貿易制度，\n'
           '處理相關對外商貿事務。\n'
           '\n'
           '呢個安排有助香港維持國際貿易中心嘅角色，\n'
           '亦令香港可以發揮連接內地同海外市場嘅優勢。\n'
           '\n'
           '對香港海關而言，\n'
           '重要嘅地方係既要準確執行香港適用嘅規定，\n'
           '亦需要同內地及海外合作夥伴保持溝通。\n'
           '\n'
           '我認為制度上嘅差異唔一定係障礙，\n'
           '只要有清晰安排同有效合作，\n'
           '就可以為守法企業提供更便利嘅服務。',
 'follow': ['單獨關稅區同自由港有咩分別？', '點解香港同內地仍然需要貨物申報？', '你會點向海外商人解釋？'],
 'framework': '制度定位 → 國際貿易 → 海關責任 → 合作價值',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關可以點樣配合國家『一帶一路』倡議？',
 'answer': '長官，我認為香港海關可以透過便利商貿、\n'
           '國際合作同專業交流三方面作出貢獻。\n'
           '\n'
           '首先，可以協助企業了解不同市場嘅貿易要求，\n'
           '減少因資料不足而造成嘅行政困難。\n'
           '\n'
           '其次，可以同合適嘅海關合作夥伴\n'
           '探討互認安排及其他貿易便利措施。\n'
           '\n'
           '第三，可以透過培訓及專業交流，\n'
           '加強不同地區之間嘅互信。\n'
           '\n'
           '我認為香港嘅優勢係擁有國際商貿經驗，\n'
           '亦同內地市場有密切聯繫。\n'
           '海關可以協助合法貨物更加順暢流動，\n'
           '同時維持香港嘅商貿信譽。',
 'follow': ['你點理解香港嘅超級聯繫人角色？', '國際合作有咩實際困難？', '中轉易可以發揮咩作用？'],
 'framework': '國家發展 → 香港優勢 → 海關措施 → 實際效益',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '十五五規劃下，香港海關可以點支持經濟發展？',
 'answer': '長官，我認為可以從貿易數字化、\n'
           '區域合作同經濟安全三個角度分析。\n'
           '\n'
           '貿易數字化方面，\n'
           '香港可以透過電子貿易服務\n'
           '降低企業處理文件所需嘅行政成本。\n'
           '\n'
           '區域合作方面，\n'
           '可以進一步改善大灣區不同地方之間\n'
           '嘅商貿資訊銜接。\n'
           '\n'
           '經濟安全方面，\n'
           '保障知識產權、消費者權益同公平交易，\n'
           '有助建立可靠嘅營商環境。\n'
           '\n'
           '我認為前線督察可以透過準確執行工作、\n'
           '了解業界困難同反映改善建議，\n'
           '將宏觀發展方向落實到日常公共服務。',
 'follow': ['你認為最值得優先推動邊一方面？', '點樣衡量貿易數字化成效？', '經濟發展同有效監管有冇矛盾？'],
 'framework': '國家方向 → 香港定位 → 海關工作 → 督察貢獻',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '維護國家安全同保障香港經濟安全有咩關係？',
 'answer': '長官，我理解經濟安全涉及市場穩定、\n'
           '公平競爭、金融秩序同供應鏈可靠性等方面。\n'
           '\n'
           '例如冒牌貨品會損害品牌信譽，\n'
           '亦會令正當商戶面對不公平競爭。\n'
           '\n'
           '而洗錢活動可能削弱市場誠信，\n'
           '影響香港作為國際金融中心嘅信譽。\n'
           '\n'
           '香港海關可以喺自身職責範圍內，\n'
           '透過依法履行監管責任、\n'
           '保障知識產權同推動業界合規，\n'
           '為維持穩定營商環境作出貢獻。\n'
           '\n'
           '我認為履行呢啲責任時，\n'
           '同樣需要重視法律依據、\n'
           '公平程序同專業操守。',
 'follow': ['可唔可以用一個生活例子解釋？', '保障知識產權點解同經濟安全有關？', '你認為公務員應該具備咩態度？'],
 'framework': '經濟安全定義 → 市場例子 → 海關職能 → 專業原則',
 'published': '', 'source': ''},

{'section': 'national',
 'question': 'What role can Hong Kong Customs play in the development of the Greater Bay Area?',
 'answer': 'Hong Kong Customs can contribute by making legitimate\n'
           'cross-boundary trade more efficient and predictable.\n'
           '\n'
           'For example, digital trade services can reduce repeated\n'
           'data entry and help businesses manage their documentation\n'
           'more effectively.\n'
           '\n'
           'Co-operation between Customs administrations can also\n'
           'help traders understand requirements in different\n'
           'jurisdictions.\n'
           '\n'
           'At the same time, trade facilitation should not remove\n'
           'the responsibility of businesses to provide accurate\n'
           'information and comply with applicable regulations.\n'
           '\n'
           'I believe Hong Kong can contribute its experience in\n'
           'international trade while continuing to improve regional\n'
           'connectivity and public service.',
 'follow': ['What difficulties might small businesses encounter?',
            'How would you measure the success of digital services?',
            'Why is international trading integrity important?'],
 'framework': 'Regional development → Facilitation → Cooperation → Compliance → Value',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關點樣維護國家安全？',
 'answer': '長官，根據海關嘅抱負使命信念，'
           '維護國家安全係部門嘅重要職責。\n\n'
           '具體工作包括喺口岸堵截槍械、武器及煽動物品流入香港，'
           '打擊販運危險藥物，'
           '以及配合其他部門制止有害廢品同瀕危物種走私。\n\n'
           '海關亦透過保障知識產權同消費者權益，'
           '鞏固經濟安全。\n\n'
           '我認為督察需要確保團隊理解日常工作同國家安全嘅聯繫，'
           '而唔係將國家安全視為抽象概念。',
 'follow': ['前線點識別危害國家安全嘅物品？', '經濟安全同國家安全有咩關係？', '督察點培訓團隊嘅國家安全意識？'],
 'framework': '部門職責 → 具體工作 → 經濟安全 → 督察培訓角色',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關嘅抱負、使命同信念新增咗咩元素？',
 'answer': '長官，香港海關近年修訂咗抱負、使命同信念。\n\n'
           '抱負新增咗「致力維護國家安全」。\n\n'
           '使命新增咗「維護國家安全」作為獨立項目。\n\n'
           '信念新增咗「愛國和忠誠」。\n\n'
           '我認為呢啲修訂反映部門對國家安全同國民身份認同嘅重視，'
           '亦令前線人員更清楚工作嘅價值基礎。',
 'follow': ['點解要將國家安全放入抱負？', '愛國同專業有冇衝突？', '督察點將呢啲價值觀落實到日常工作？'],
 'framework': '修訂內容 → 意義 → 前線落實',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '你點理解香港海關喺「十五五」規劃下嘅角色？',
 'answer': '長官，根據香港海關新聞公報，'
           '國家「十五五」規劃下嘅口岸發展賦予香港海關新使命。\n\n'
           '包括皇崗口岸智慧化升級、'
           '大灣區口岸「軟硬聯通」同通關機制優化，'
           '以及人工智能、大數據同智慧裝備嘅應用。\n\n'
           '我認為香港海關嘅角色係喺維護安全嘅同時，'
           '透過科技同制度銜接提升通關效率。\n\n'
           '督察需要確保團隊適應新科技同新流程，'
           '並反映前線實際問題。',
 'follow': ['智慧口岸對前線有咩影響？', '點樣平衡效率同安全？', '督察點帶領團隊適應變化？'],
 'framework': '規劃背景 → 口岸發展 → 科技應用 → 督察適應角色',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關點樣支持香港融入大灣區？',
 'answer': '長官，香港海關可以透過貿易便利、'
           '資訊互通同執法合作支持大灣區融合。\n\n'
           '例如「一單兩報」減少企業重複提交資料，'
           '「中轉易」協助企業利用香港中轉優勢。\n\n'
           '海關亦可以同大灣區其他海關機構交流培訓同最佳做法。\n\n'
           '我認為督察可以透過前線經驗，'
           '反映跨境運作嘅實際困難，'
           '協助改善制度銜接。',
 'follow': ['大灣區融合最大挑戰係咩？', '中小企點受惠？', '點樣避免規則差異造成混亂？'],
 'framework': '貿易便利 → 資訊互通 → 執法合作 → 督察反饋',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '你點理解「國家所需、香港所長」喺海關工作嘅體現？',
 'answer': '長官，我理解「國家所需、香港所長」'
           '係指香港發揮自身優勢配合國家發展方向。\n\n'
           '香港嘅優勢包括國際商貿經驗、'
           '法治環境同連接內地與海外市場嘅角色。\n\n'
           '海關可以透過貿易便利、'
           '國際合作同專業培訓貢獻國家所需。\n\n'
           '例如香港海關擔任世界海關組織亞太區副主席，'
           '就係發揮國際聯繫優勢嘅例子。\n\n'
           '我認為督察需要理解本地工作同國家發展嘅聯繫。',
 'follow': ['香港海關有咩獨特優勢？', '點樣將優勢轉化為實際貢獻？', '前線督察點參與？'],
 'framework': '概念解釋 → 香港優勢 → 海關貢獻 → 督察理解',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關點樣參與「一帶一路」貿易便利？',
 'answer': '長官，香港海關可以透過與沿線海關機構嘅合作安排，'
           '促進貿易便利。\n\n'
           '香港海關已同多個海外海關機構簽訂合作安排，'
           '涵蓋不同地區。\n\n'
           '具體工作可以包括交流最佳做法、'
           '探討互認安排同協助企業了解不同市場要求。\n\n'
           '我認為督察可以透過準確執行本地程序，'
           '維護香港作為可靠貿易夥伴嘅信譽。',
 'follow': ['合作安排有咩實際作用？', '企業點樣受益？', '點樣確保合作唔影響本地執法標準？'],
 'framework': '合作網絡 → 具體工作 → 企業效益 → 督察角色',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '你點理解經濟安全同海關工作嘅關係？',
 'answer': '長官，經濟安全涉及市場穩定、'
           '公平競爭同供應鏈可靠性。\n\n'
           '海關透過保障知識產權、'
           '打擊冒牌貨品同不良營商手法，'
           '維護公平營商環境。\n\n'
           '海關亦透過監管金錢服務同貴金屬交易，'
           '支持打擊洗錢。\n\n'
           '我認為經濟安全唔係抽象概念，'
           '而係體現喺日常執法同監管工作。',
 'follow': ['冒牌貨點影響經濟安全？', '洗錢同經濟安全有咩關係？', '督察點確保團隊理解呢個連結？'],
 'framework': '定義 → 知識產權 → 營商環境 → 洗錢監管 → 日常體現',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關點樣保護生態安全？',
 'answer': '長官，海關透過堵截瀕危物種、'
           '有害廢品同非法進口動物嘅走私活動，'
           '參與保護生態安全。\n\n'
           '前線工作包括檢查旅客行李同貨物，'
           '識別懷疑受管制物品。\n\n'
           '海關亦與漁農自然護理署等部門合作跟進個案。\n\n'
           '我認為督察需要確保團隊了解常見嘅受管制物種同偽裝方式，'
           '並重視跨部門合作。',
 'follow': ['點樣識別偽裝嘅瀕危物種？', '生態安全同公共衛生有咩關係？', '點樣加強公眾教育？'],
 'framework': '職責範圍 → 前線檢查 → 跨部門 → 督察培訓角色',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '你點看待公務員嘅政治中立同愛國情懷？',
 'answer': '長官，我認為兩者可以並存。\n\n'
           '政治中立係指公務員喺執行職務時，'
           '唔會因為個人政治立場而偏袒任何一方，'
           '並忠誠執行合法政策。\n\n'
           '愛國情懷係指對國家嘅認同同承擔，'
           '體現喺維護國家安全、'
           '遵守法律同服務社會。\n\n'
           '海關信念中嘅「愛國和忠誠」'
           '正正反映呢種價值。\n\n'
           '我認為督察需要以身作則，'
           '同時確保團隊明白專業執行同個人信念嘅界線。',
 'follow': ['如果政策涉及政治爭議呢？', '愛國同批評政府有冇衝突？', '督察點處理下屬嘅政治表達？'],
 'framework': '中立定義 → 愛國定義 → 海關信念 → 督察以身作則',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關點樣配合國家反走私戰略？',
 'answer': '長官，香港海關透過邊境執法、'
           '情報交流同聯合行動配合國家反走私工作。\n\n'
           '例如海關與內地海關緝私局及公安部門'
           '曾展開聯合行動打擊海上走私。\n\n'
           '我認為合作嘅關鍵係情報共享同行動協調，'
           '同時尊重兩地法律同程序要求。\n\n'
           '督察需要確保團隊了解聯合行動嘅指揮同紀錄要求。',
 'follow': ['聯合行動點樣協調？', '情報交流有咩限制？', '點樣確保行動安全？'],
 'framework': '邊境執法 → 情報交流 → 聯合行動 → 法律尊重 → 督察協調',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '你點理解香港海關喺維護國際貿易信譽方面嘅角色？',
 'answer': '長官，香港作為國際貿易中心，'
           '信譽建立在可靠嘅制度同執法之上。\n\n'
           '海關透過保障知識產權、'
           '打擊不良營商手法同便利合法貿易，'
           '維護市場秩序。\n\n'
           '海關亦透過國際合作同互認安排，'
           '提升香港作為貿易夥伴嘅可信度。\n\n'
           '我認為督察需要確保前線執法一致同專業，'
           '因為個別個案嘅處理方式可能影響整體觀感。',
 'follow': ['個別個案點影響整體信譽？', '點樣平衡執法同便利？', '督察點確保團隊一致性？'],
 'framework': '信譽基礎 → 執法保障 → 國際合作 → 前線一致性',
 'published': '', 'source': ''},

{'section': 'national',
 'question': '香港海關點樣支持中小企適應貿易新規？',
 'answer': '長官，中小企資源有限，'
           '對新規嘅適應能力可能較弱。\n\n'
           '海關可以透過簡明指引、'
           '專題講座同網上資訊，'
           '協助中小企了解要求。\n\n'
           '貿易單一窗口等電子服務亦可以降低行政負擔。\n\n'
           '我認為督察可以透過前線接觸，'
           '反映中小企常見困難，'
           '協助改善支援措施。',
 'follow': ['中小企最常犯咩錯誤？', '點樣接觸唔活躍嘅中小企？', '支援同執法點平衡？'],
 'framework': '中小企限制 → 支援措施 → 電子服務 → 督察反饋',
 'published': '', 'source': ''},

# ============================================================
# SECTION: NEWS (原 13 题 + 新增 18 题 = 31 题)
# ============================================================

{'section': 'news',
 'question': '香港海關於2026年12月公布一宗涉及活龜嘅案件。你點睇海關喺生態保育方面嘅角色？',
 'answer': '長官，根據2026年12月9日嘅政府新聞公報，\n'
           '香港海關喺機場檢獲二十隻\n'
           '懷疑受管制屬瀕危物種嘅活龜，\n'
           '案件交由漁農自然護理署跟進。\n'
           '\n'
           '我認為事件反映海關嘅工作\n'
           '並唔只涉及傳統商貿同稅收，\n'
           '亦同生態保育及動物福祉有關。\n'
           '\n'
           '香港作為國際物流中心，\n'
           '需要履行相關保育責任，\n'
           '同時協助公眾了解購買及運送野生動物\n'
           '可能涉及嘅規管問題。\n'
           '\n'
           '除咗依法跟進，\n'
           '我亦會建議透過網購平台及學校教育，\n'
           '提醒市民唔好單憑網上賣家嘅說法\n'
           '就假設動物來源合法。\n'
           '\n'
           '我認為跨部門合作同公眾教育，\n'
           '對減少相關問題同樣重要。',
 'follow': ['漁護署同海關可以點樣合作？', '網購平台應該承擔咩責任？', '點解生態安全同香港有關？'],
 'framework': '新聞事實 → 生態影響 → 部門角色 → 公眾教育 → 建議',
 'published': '2026-12-09',
 'source': 'https://www.info.gov.hk/gia/general/202612/09/P2026120900825.htm'},

{'section': 'news',
 'question': '香港海關喺2026年12月珠寶展提供現場諮詢服務，呢個安排有咩意義？',
 'answer': '長官，香港海關於2026年12月9日公布，\n'
           '會喺香港國際珠寶節設立服務櫃枱，\n'
           '向業界介紹貴金屬及寶石交易商監管制度，\n'
           '並為相關交易商提供現場協助。\n'
           '\n'
           '我認為呢個安排值得支持，\n'
           '因為監管工作唔應該只喺問題發生後先處理，\n'
           '亦可以事先協助業界了解要求。\n'
           '\n'
           '對短期來港參展嘅海外商戶而言，\n'
           '現場諮詢可以減少語言、\n'
           '資訊同時間方面嘅困難。\n'
           '\n'
           '對香港而言，\n'
           '有效合規有助維持珠寶貿易市場嘅信譽，\n'
           '亦支持打擊洗錢方面嘅工作。\n'
           '\n'
           '如果由我提出改善建議，\n'
           '我會考慮提供多語言簡介、\n'
           '常見問題及展覽前網上簡介會，\n'
           '令更多商戶可以預早準備。',
 'follow': ['點解珠寶業需要重視打擊洗錢？', '合規推廣同執法有咩關係？', '你會點評估現場服務成效？'],
 'framework': '事件 → 監管目的 → 業界需要 → 香港利益 → 改善建議',
 'published': '2026-12-09',
 'source': 'https://www.info.gov.hk/gia/general/202612/09/P2026120900567.htm'},

{'section': 'news',
 'question': '2026年11月香港海關學員結業會操提到智慧口岸發展。你認為新一代督察需要具備咩能力？',
 'answer': '長官，2026年11月4日政府公布嘅海關學員結業會操消息，\n'
           '提及大灣區口岸發展、\n'
           '通關機制改善同科技應用。\n'
           '\n'
           '我認為新一代海關督察需要具備三方面能力。\n'
           '\n'
           '第一，數碼素養。\n'
           '需要理解電子服務嘅用途同限制，\n'
           '亦要懂得向同事提供適當支援。\n'
           '\n'
           '第二，跨部門溝通能力。\n'
           '口岸服務涉及不同政府部門同業界，\n'
           '督察需要清楚交代工作要求，\n'
           '避免資訊不一致。\n'
           '\n'
           '第三，專業判斷同問責能力。\n'
           '即使科技令工作更加方便，\n'
           '人員仍然需要對自己嘅決定負責。\n'
           '\n'
           '我會透過持續學習、\n'
           '實際工作反思同接受同事意見，\n'
           '逐步建立相關能力。',
 'follow': ['你認為人工智能有咩限制？', '點樣協助唔熟悉科技嘅同事？', '科技發展會唔會削弱人員判斷力？'],
 'framework': '新聞背景 → 數碼素養 → 溝通能力 → 問責 → 個人準備',
 'published': '2026-11-04',
 'source': 'https://www.info.gov.hk/gia/general/202611/04/P2026110400628.htm'},

{'section': 'news',
 'question': '2026年9月香港海關與國家海關總署舉行業務聯繫會議，兩地合作有咩重要性？',
 'answer': '長官，根據2026年9月24日政府新聞公報，\n'
           '香港海關同國家海關總署\n'
           '回顧咗兩地海關合作計劃嘅落實情況，\n'
           '涉及通關便利、執法合作及培訓交流等範疇。\n'
           '\n'
           '我認為兩地合作有三方面重要性。\n'
           '\n'
           '第一，可以協助處理跨境商貿需要，\n'
           '減少制度銜接方面嘅困難。\n'
           '\n'
           '第二，可以透過培訓交流，\n'
           '提升人員對不同工作環境嘅理解。\n'
           '\n'
           '第三，可以令業界更加清楚兩地要求，\n'
           '有助維持穩定同可靠嘅物流服務。\n'
           '\n'
           '不過，合作過程亦需要尊重兩地適用規定，\n'
           '特別係資料使用、授權同責任分工。\n'
           '\n'
           '我認為前線督察可以透過收集實際工作意見，\n'
           '協助部門持續改善合作安排。',
 'follow': ['你認為兩地合作最大挑戰係咩？', '培訓交流有咩實際價值？', '你會點樣向業界解釋兩地規定嘅差異？'],
 'framework': '會議背景 → 商貿需要 → 培訓交流 → 合作界線 → 前線角色',
 'published': '2026-09-24',
 'source': 'https://www.info.gov.hk/gia/general/202609/24/P2026092200286.htm'},

{'section': 'news',
 'question': '2026年12月海關打擊藥店不良營商手法。你點睇喬裝試購嘅執法方式？',
 'answer': '長官，根據2026年12月10日新聞公報，'
           '海關人員喬裝顧客喺尖沙咀藥店試購，'
           '拘捕一名涉嫌應用虛假商品說明銷售影射藥物嘅店員。\n\n'
           '我認為喬裝試購係針對特定類型違規嘅有效方法，'
           '因為不良營商手法往往喺顧客不知情下發生，'
           '常規巡查未必能夠發現。\n\n'
           '同時，呢種方式需要嚴格按程序進行，'
           '確保證據嘅可靠性同公平性。\n\n'
           '督察需要確保團隊了解試購行動嘅程序要求同紀錄責任。',
 'follow': ['喬裝執法有咩風險？', '點樣確保試購過程公平？', '點樣向公眾解釋呢種執法方式？'],
 'framework': '新聞事實 → 方法有效性 → 程序要求 → 督察角色',
 'published': '2026-12-10',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5826.html'},

{'section': 'news',
 'question': '海關喺黃金周期間加強巡查購物熱點。你認為呢種預防性工作有咩價值？',
 'answer': '長官，根據2026年4月新聞公報，'
           '海關喺內地勞動節黃金周前加強巡查購物熱點，'
           '提醒商戶遵守《商品說明條例》。\n\n'
           '我認為預防性工作嘅價值在於：\n'
           '第一，喺旅客集中來港前減少不良營商機會；\n'
           '第二，向商戶傳達執法部門關注嘅信息；\n'
           '第三，透過宣傳教育提醒消費者。\n\n'
           '呢種工作未必即時產生檢控數字，'
           '但對維護香港購物環境有長期作用。\n\n'
           '督察可以透過前線經驗，'
           '協助識別需要重點巡查嘅區域同手法。',
 'follow': ['預防性工作點衡量成效？', '巡查會唔會擾民？', '點樣針對性選擇巡查地點？'],
 'framework': '新聞事實 → 預防價值 → 長期作用 → 督察貢獻',
 'published': '2026-04-30',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5267.html'},

{'section': 'news',
 'question': '2026年12月海關與內地聯合行動檢獲私煙同未完稅汽油。你點睇跨境合作嘅重要性？',
 'answer': '長官，根據2026年12月11日新聞公報，'
           '香港海關聯同內地海關緝私局及廣東省公安廳展開聯合行動，'
           '檢獲約二百九十三萬支懷疑私煙同約七百三十五升未完稅汽油，'
           '估計市值約一千三百萬元。\n\n'
           '我認為跨境合作對打擊走私至關重要，'
           '因為走私活動往往涉及多個司法管轄區，'
           '單靠一個地方嘅執法難以全面堵截。\n\n'
           '聯合行動可以實現情報共享同協調行動，'
           '提升整體效果。\n\n'
           '督察需要確保團隊了解聯合行動嘅指揮同安全要求。',
 'follow': ['聯合行動點樣協調指揮？', '情報共享有咩限制？', '點樣防止走私集團轉移路線？'],
 'framework': '新聞事實 → 跨境必要性 → 合作效益 → 督察協調',
 'published': '2026-12-11',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5833.html'},

{'section': 'news',
 'question': '2026年12月海關偵破非法進口活兔子案件。你點睇海關喺動物福利方面嘅角色？',
 'answer': '長官，根據2026年12月14日新聞公報，'
           '海關喺羅湖管制站截查一名抵港旅客，'
           '喺其行李內檢獲一隻懷疑非法進口活兔子，'
           '案件轉交漁農自然護理署跟進。\n\n'
           '我認為事件反映海關工作同動物福利及公共衛生有關。\n\n'
           '非法進口動物可能帶來疾病傳播風險，'
           '亦涉及動物在運輸過程中嘅福利問題。\n\n'
           '督察需要確保團隊謹慎處理動物，'
           '並了解轉介漁護署嘅程序。',
 'follow': ['點樣處理檢獲動物嘅安全？', '點樣向旅客解釋規定？', '點樣加強公眾教育？'],
 'framework': '新聞事實 → 動物福利公共衛生 → 督察謹慎處理',
 'published': '2026-12-14',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5837.html'},

{'section': 'news',
 'question': '2026年11月海關學員結業會操提及智慧口岸。你認為前線人員需要咩新技能？',
 'answer': '長官，根據2026年11月4日新聞公報，'
           '結業會操提及皇崗口岸智慧化升級、'
           '大灣區口岸「軟硬聯通」同人工智能、大數據應用。\n\n'
           '我認為前線人員需要：\n'
           '第一，基本數碼素養，能夠使用同理解新科技工具；\n'
           '第二，適應能力，面對流程同工具變化；\n'
           '第三，判斷力，唔會盲目依賴科技。\n\n'
           '督察需要確保團隊獲得適當培訓同支援，'
           '並反映實際使用問題。',
 'follow': ['年長同事點適應科技？', '科技故障點維持服務？', '點樣確保科技唔會取代判斷？'],
 'framework': '新聞背景 → 新技能 → 督察支援角色',
 'published': '2026-11-04',
 'source': 'https://www.info.gov.hk/gia/general/202611/04/P2026110400628.htm'},

{'section': 'news',
 'question': '2026年9月香港海關與國家海關總署業務聯繫會議。你點睇兩地培訓交流嘅價值？',
 'answer': '長官，根據2026年9月24日新聞公報，'
           '會議回顧兩地海關合作計劃，'
           '涉及通關便利、執法合作及培訓交流。\n\n'
           '我認為培訓交流嘅價值包括：\n'
           '第一，讓人員了解對方嘅工作方式同要求；\n'
           '第二，建立互信同人際網絡；\n'
           '第三，促進最佳做法嘅分享。\n\n'
           '呢啲交流未必即時產生具體成果，'
           '但對長期合作有基礎作用。\n\n'
           '督察可以鼓勵團隊參與交流後分享所學。',
 'follow': ['培訓交流點衡量成效？', '點樣將所學應用喺前線？', '兩地要求差異點處理？'],
 'framework': '會議背景 → 培訓價值 → 長期作用 → 督察鼓勵分享',
 'published': '2026-09-24',
 'source': 'https://www.info.gov.hk/gia/general/202609/24/P2026092200286.htm'},

{'section': 'news',
 'question': '2026年3月香港海關主辦亞太區智慧海關會議。你點睇香港喺國際海關事務嘅角色？',
 'answer': '長官，根據2026年3月新聞公報，'
           '香港海關以世界海關組織亞太區副主席身份主辦智慧海關會議，'
           '匯聚超過二百位來自世界海關組織、各地海關機構同創科界代表。\n\n'
           '我認為呢個角色反映香港喺國際海關事務中有一定影響力，'
           '亦顯示香港可以作為區域合作平台。\n\n'
           '會議聚焦智能數據、貿易單一窗口、智能查驗同多邊互聯，'
           '呢啲都係海關發展方向。\n\n'
           '督察可以透過前線經驗，'
           '協助將國際最佳做法落實到本地工作。',
 'follow': ['副主席角色有咩實際工作？', '會議成果點樣落實？', '前線點參與智慧海關發展？'],
 'framework': '會議背景 → 香港角色 → 會議主題 → 督察落實角色',
 'published': '2026-03-13',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5145.html'},

{'section': 'news',
 'question': '海關喺2026年加強打擊藥店影射藥物。你認為呢類手法點解持續出現？',
 'answer': '長官，根據2026年12月新聞公報，'
           '海關拘捕一名涉嫌以影射藥物冒充品牌產品嘅店員。\n\n'
           '我認為呢類手法持續出現嘅原因包括：\n'
           '第一，利潤高而風險相對較低；\n'
           '第二，旅客對本地品牌認識有限；\n'
           '第三，影射手法不斷變化，增加識別難度。\n\n'
           '海關嘅快速行動隊同加強巡查有助應對，'
           '但長遠需要消費者教育同業界合規推廣配合。\n\n'
           '督察可以確保團隊了解常見影射手法。',
 'follow': ['點樣識別影射藥物？', '旅客點保護自己？', '點樣加強藥店合規？'],
 'framework': '新聞事實 → 原因分析 → 應對措施 → 督察培訓角色',
 'published': '2026-12-10',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5826.html'},

{'section': 'news',
 'question': '海關喺2026年黃金周期間派發宣傳單張提醒旅客。你認為旅客教育應聚焦咩重點？',
 'answer': '長官，根據2026年4月新聞公報，'
           '海關喺陸路口岸派發宣傳單張，'
           '提醒旅客光顧信譽良好商戶、'
           '留意規格、確認價格同保留單據。\n\n'
           '我認為旅客教育應聚焦：\n'
           '第一，購物前確認計價單位同總價；\n'
           '第二，保留單據同交易紀錄；\n'
           '第三，對貨品真偽有懷疑時向商標持有人查詢；\n'
           '第四，知道舉報渠道。\n\n'
           '呢啲信息簡單直接，'
           '適合喺旅客短暫停留期間傳達。',
 'follow': ['單張效果點衡量？', '點樣接觸唔取單張嘅旅客？', '旅客最常忽略邊項？'],
 'framework': '新聞事實 → 教育重點 → 簡潔信息 → 督察支持',
 'published': '2026-04-30',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5267.html'},

{'section': 'news',
 'question': '2026年12月海關檢獲大量私煙同汽油。你點睇私煙活動對社會嘅影響？',
 'answer': '長官，根據2026年12月新聞公報，'
           '聯合行動檢獲約二百九十三萬支私煙同未完稅汽油。\n\n'
           '私煙活動嘅影響包括：\n'
           '第一，政府稅收損失；\n'
           '第二，守法零售商面對不公平競爭；\n'
           '第三，私煙可能涉及其他犯罪活動。\n\n'
           '我認為海關嘅執法工作有助維護公平市場同保障稅收。\n\n'
           '督察需要確保團隊了解私煙活動嘅常見模式同情報收集方法。',
 'follow': ['私煙同完稅煙點分辨？', '點樣追查私煙來源？', '點樣鼓勵市民舉報？'],
 'framework': '新聞事實 → 社會影響 → 執法價值 → 督察培訓',
 'published': '2026-12-11',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5833.html'},

{'section': 'news',
 'question': '海關喺2026年與內地聯合行動中檢獲配備四個舷外引擎嘅快艇。你點睇走私集團嘅裝備升級？',
 'answer': '長官，根據2026年12月新聞公報，'
           '聯合行動中檢獲一艘配備四個舷外引擎嘅大馬力快艇。\n\n'
           '我認為走私集團裝備升級反映執法工作面臨嘅挑戰，'
           '包括速度同機動性方面嘅優勢。\n\n'
           '海關需要透過情報主導、'
           '科技輔助同跨部門合作應對。\n\n'
           '督察需要確保團隊了解風險評估同安全程序，'
           '唔會因為追截而忽略人員安全。',
 'follow': ['點樣應對高速快艇？', '情報點樣協助堵截？', '追截行動嘅安全界線係咩？'],
 'framework': '新聞事實 → 裝備升級挑戰 → 應對策略 → 督察安全角色',
 'published': '2026-12-11',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5833.html'},

{'section': 'news',
 'question': '2026年12月海關打擊藥店行動中提及「快速行動隊」。你認為呢個機制點樣運作最有效？',
 'answer': '長官，根據新聞公報，'
           '海關設有快速行動隊處理短期留港旅客嘅緊急投訴，'
           '並即時轉介個案俾調查人員作優先處理。\n\n'
           '我認為機制有效運作嘅關鍵包括：\n'
           '第一，清晰嘅轉介標準，令前線知道邊啲個案優先；\n'
           '第二，快速嘅內部溝通渠道；\n'
           '第三，足夠嘅調查人手配合。\n\n'
           '督察可以確保團隊了解標準同流程，'
           '並反映實際運作中嘅瓶頸。',
 'follow': ['點決定邊啲個案優先？', '如果投訴唔成立點跟進？', '點樣避免濫用快速行動隊？'],
 'framework': '機制功能 → 有效關鍵 → 督察協調角色',
 'published': '2026-12-10',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5826.html'},

{'section': 'news',
 'question': '海關喺2026年強調聖誕及元旦假期加強巡查。你點睇節日期間嘅執法重點？',
 'answer': '長官，根據2026年12月新聞公報，'
           '海關表示聖誕及元旦假期將至，'
           '會繼續加強巡查及執法，嚴厲打擊不良營商。\n\n'
           '我認為節日期間嘅執法重點包括：\n'
           '第一，旅客購物高峰期嘅不良營商手法；\n'
           '第二，涉及節日禮品嘅冒牌貨品；\n'
           '第三，應課稅品嘅違規活動。\n\n'
           '呢啲重點反映海關根據風險同季節性調整資源。\n\n'
           '督察需要確保團隊了解節日期間嘅工作優先次序。',
 'follow': ['節日執法點樣分配人手？', '點樣避免過度針對旅客？', '節日後點檢視成效？'],
 'framework': '新聞事實 → 節日重點 → 風險調整 → 督察資源分配角色',
 'published': '2026-12-10',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5826.html'},

{'section': 'news',
 'question': '2026年12月海關非法進口動物案件涉及旅客行李。你點睇口岸檢查嘅挑戰？',
 'answer': '長官，根據2026年12月新聞公報，'
           '海關喺羅湖管制站截查一名旅客，'
           '喺其行李內檢獲一隻活兔子。\n\n'
           '我認為口岸檢查嘅挑戰包括：\n'
           '第一，旅客流量大，難以逐一詳細檢查；\n'
           '第二，動物可能被隱藏或鎮靜；\n'
           '第三，旅客可能唔了解規定。\n\n'
           '海關需要結合風險評估、情報同抽查。\n\n'
           '督察需要確保團隊保持警覺，'
           '同時以專業態度處理旅客。',
 'follow': ['點樣識別可疑行李？', '點樣處理受驚動物？', '點樣向旅客解釋規定？'],
 'framework': '新聞事實 → 檢查挑戰 → 應對方法 → 督察警覺角色',
 'published': '2026-12-14',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5837.html'},

{'section': 'news',
 'question': '2026年海關智慧海關會議提及「多邊互聯」。你點理解呢個概念？',
 'answer': '長官，根據2026年3月新聞公報，'
           '智慧海關嘅四大支柱包括智能數據驅動、'
           '貿易單一窗口、智能查驗同多邊互聯。\n\n'
           '我理解「多邊互聯」係指不同海關機構之間'
           '透過數碼標準協調同資訊交換，'
           '提升跨境貿易嘅連通性。\n\n'
           '呢個概念嘅前提係互信同標準協調。\n\n'
           '我認為督察可以透過確保本地程序一致同可靠，'
           '為互聯合作提供基礎。',
 'follow': ['多邊互聯有咩實際例子？', '標準協調最大困難係咩？', '點樣保障資料安全？'],
 'framework': '會議背景 → 概念解釋 → 前提條件 → 督察基礎角色',
 'published': '2026-03-13',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5145.html'},

{'section': 'news',
 'question': '海關喺2026年提到人工智能同大數據應用。你認為前線人員點樣避免過度依賴科技？',
 'answer': '長官，根據2026年11月新聞公報，'
           '結業會操提及人工智能、大數據同智慧裝備嘅應用。\n\n'
           '我認為避免過度依賴科技嘅方法包括：\n'
           '第一，理解科技工具嘅原理同限制；\n'
           '第二，保持基本判斷能力，唔會因為系統建議就唔思考；\n'
           '第三，當系統出現異常時，知道如何按程序處理。\n\n'
           '督察需要以身作則，'
           '並確保團隊明白人員問責唔會因為使用科技而轉移。',
 'follow': ['系統建議錯誤點處理？', '點樣培訓團隊嘅判斷力？', '科技同人手點分工？'],
 'framework': '新聞背景 → 避免依賴方法 → 督察以身作則',
 'published': '2026-11-04',
 'source': 'https://www.info.gov.hk/gia/general/202611/04/P2026110400628.htm'},

{'section': 'news',
 'question': '2026年海關與內地合作會議提及「通關便利」。你點平衡便利同監管？',
 'answer': '長官，根據2026年9月新聞公報，'
           '兩地海關合作涉及通關便利。\n\n'
           '我認為平衡嘅關鍵係風險為本：\n'
           '對低風險貨物或旅客提供便利，'
           '對高風險對象加強監管。\n\n'
           '呢種做法需要可靠嘅情報同數據支持，'
           '亦需要清晰嘅標準。\n\n'
           '督察需要確保團隊理解風險評估嘅依據，'
           '避免一刀切嘅處理方式。',
 'follow': ['點決定風險高低？', '便利措施會唔會被濫用？', '督察點確保團隊一致應用風險標準？'],
 'framework': '會議背景 → 風險為本 → 支持條件 → 督察一致性角色',
 'published': '2026-09-24',
 'source': 'https://www.info.gov.hk/gia/general/202609/24/P2026092200286.htm'},

{'section': 'news',
 'question': '2026年12月海關行動中提及「喬裝顧客」。你認為呢種執法方式點樣取得公眾理解？',
 'answer': '長官，根據2026年12月新聞公報，'
           '海關人員喬裝顧客進行試購行動。\n\n'
           '我認為取得公眾理解嘅關鍵係：\n'
           '第一，清楚說明呢種方式針對嘅係特定類型違規，'
           '而唔係隨意針對商戶；\n'
           '第二，確保程序公平同證據可靠；\n'
           '第三，透過案例說明成效。\n\n'
           '督察可以確保團隊了解程序要求，'
           '並在合適時候向公眾解釋執法依據。',
 'follow': ['喬裝會唔會令人覺得唔光明正大？', '點樣確保唔會誘導違規？', '點樣向業界解釋？'],
 'framework': '新聞事實 → 公眾理解關鍵 → 督察程序角色',
 'published': '2026-12-10',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5826.html'},

{'section': 'news',
 'question': '海關喺2026年黃金周前加強巡查。你認為呢種周期性工作點樣與日常執法配合？',
 'answer': '長官，根據2026年4月新聞公報，'
           '海關喺黃金周前加強巡查購物熱點。\n\n'
           '我認為周期性工作同日常執法嘅配合可以體現喺：\n'
           '第一，周期性工作針對特定風險時段集中資源；\n'
           '第二，日常執法提供基礎情報同經驗；\n'
           '第三，周期性行動後檢視成效，調整日常策略。\n\n'
           '督察可以確保團隊了解兩者嘅關係，'
           '唔會將周期性工作視為額外負擔。',
 'follow': ['周期性行動會唔會令日常工作中斷？', '點樣評估周期性行動成效？', '點樣避免形式化？'],
 'framework': '新聞事實 → 周期性與日常配合 → 督察團隊理解',
 'published': '2026-04-30',
 'source': 'https://www.customs.gov.hk/tc/customs-announcement/press-release/index_id_5267.html'},

]


# ============================================================
# HELPER FUNCTIONS
# ============================================================

def get_bank():
    """Return the full question bank."""
    return BANK


def by_section(section):
    """Return all questions in a given section."""
    return [c for c in BANK if c["section"] == section]


def count_by_section():
    """Return a dict of section -> count."""
    counts = {}
    for c in BANK:
        counts[c["section"]] = counts.get(c["section"], 0) + 1
    return counts


if __name__ == "__main__":
    print("Total questions:", len(BANK))
    print("By section:", count_by_section())
# ============================================================
# DATABASE INITIALIZATION AND MIGRATION
# ============================================================

REPAIR_KEY = "migration_free_trial_repair_v2"


def initialize_database():
    conn = db()

    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY,
        name TEXT UNIQUE NOT NULL,
        pwd TEXT NOT NULL,
        trial_used INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS orders (
        ref TEXT PRIMARY KEY,
        uid INTEGER NOT NULL REFERENCES users(id),
        amount INTEGER NOT NULL,
        paid INTEGER NOT NULL DEFAULT 0,
        checkout TEXT UNIQUE
    );

    CREATE TABLE IF NOT EXISTS runs (
        uid INTEGER PRIMARY KEY REFERENCES users(id),
        start REAL NOT NULL,
        cards TEXT NOT NULL,
        finished INTEGER NOT NULL DEFAULT 0,
        is_trial INTEGER NOT NULL DEFAULT 0,
        skipped TEXT NOT NULL DEFAULT '[]',
        time_offset REAL NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        section TEXT NOT NULL,
        question TEXT NOT NULL,
        answer TEXT NOT NULL,
        follow TEXT NOT NULL DEFAULT '[]',
        framework TEXT NOT NULL DEFAULT '',
        published TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS responses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL REFERENCES users(id),
        run_start REAL NOT NULL,
        card_idx INTEGER NOT NULL,
        text TEXT NOT NULL DEFAULT '',
        audio_file TEXT NOT NULL DEFAULT '',
        updated REAL NOT NULL,
        score INTEGER,
        comment TEXT NOT NULL DEFAULT '',
        scored_by INTEGER REFERENCES users(id),
        scored_at REAL,
        question_text TEXT NOT NULL DEFAULT ''
    );

    CREATE UNIQUE INDEX IF NOT EXISTS resp_key
    ON responses(uid,run_start,card_idx);

    CREATE TABLE IF NOT EXISTS payment_proofs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL REFERENCES users(id),
        filename TEXT NOT NULL,
        original_name TEXT NOT NULL DEFAULT '',
        mime TEXT NOT NULL DEFAULT '',
        amount INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        created REAL NOT NULL,
        reviewed_by INTEGER REFERENCES users(id),
        reviewed_at REAL
    );

    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    );
    """)

    migrations = {
        "users": {
            "trial_used": "INTEGER NOT NULL DEFAULT 0",
        },
        "runs": {
            "is_trial": "INTEGER NOT NULL DEFAULT 0",
            "skipped": "TEXT NOT NULL DEFAULT '[]'",
            "time_offset": "REAL NOT NULL DEFAULT 0",
        },
        "questions": {
            "framework": "TEXT NOT NULL DEFAULT ''",
            "published": "TEXT NOT NULL DEFAULT ''",
            "source": "TEXT NOT NULL DEFAULT ''",
            "enabled": "INTEGER NOT NULL DEFAULT 1",
        },
        "responses": {
            "score": "INTEGER",
            "comment": "TEXT NOT NULL DEFAULT ''",
            "scored_by": "INTEGER REFERENCES users(id)",
            "scored_at": "REAL",
            "question_text": "TEXT NOT NULL DEFAULT ''",
        },
    }

    with conn:
        conn.execute("BEGIN IMMEDIATE")

        for table, fields in migrations.items():
            columns = {
                row["name"]
                for row in conn.execute(
                    f"PRAGMA table_info({table})"
                )
            }

            for column, definition in fields.items():
                if column not in columns:
                    conn.execute(
                        f"ALTER TABLE {table} "
                        f"ADD COLUMN {column} {definition}"
                    )

        defaults = {
            "support_email": "",
            "support_hours":
                "星期一至五 10:00–18:00（香港時間）",
            "support_response_time":
                "一般於 1–2 個工作日內回覆。",
            "privacy_updated": "2026-01-01",

            "payment_instructions":
                "請先由管理員設定轉數快收款資料。",
            "payment_qr": "",
            "demo_video": "",
            "demo_title": "模擬面試示範影片",
            "demo_description":
                "觀看示範，了解模擬面試流程及作答方法。",
        }

        for key, value in defaults.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO settings(key,value)
                VALUES (?,?)
                """,
                (key, value)
            )

       # ====================================================
        # IMPORT ORIGINAL FULL QUESTION BANK
        # ====================================================

        bank_import_key = "ci_full_question_bank_import_v1"

        imported = conn.execute(
            """
            SELECT value
            FROM settings
            WHERE key=?
            """,
            (bank_import_key,)
        ).fetchone()

        if not imported:

            existing_questions = {
                (
                    row["section"],
                    row["question"].strip()
                )
                for row in conn.execute(
                    """
                    SELECT section, question
                    FROM questions
                    """
                ).fetchall()
            }

            added_count = 0

            for c in BANK:

                section = c.get("section", "").strip()
                question = c.get("question", "").strip()
                answer = c.get("answer", "").strip()

                follow = parse_follow(
                    c.get("follow", [])
                )

                framework = c.get("framework", "")
                published = c.get("published", "")
                source = c.get("source", "")

                if section not in SECTIONS:
                    continue

                if not question or not answer:
                    continue

                question_key = (section, question)

                if question_key in existing_questions:
                    continue

                conn.execute(
                    """
                    INSERT INTO questions(
                        section,
                        question,
                        answer,
                        follow,
                        framework,
                        published,
                        source,
                        enabled
                    )
                    VALUES (?,?,?,?,?,?,?,1)
                    """,
                    (
                        section,
                        question,
                        answer,
                        encode(follow),
                        framework,
                        published,
                        source
                    )
                )

                existing_questions.add(question_key)

                added_count += 1

            conn.execute(
                """
                INSERT OR REPLACE INTO settings(key,value)
                VALUES (?,?)
                """,
                (
                    bank_import_key,
                    encode({
                        "completed": datetime.now(HK).isoformat(),
                        "questions_added": added_count
                    })
                )
            )

            print(
                f"[QUESTION BANK] Successfully imported "
                f"{added_count} questions.",
                flush=True
            )

        # Create an administrator on a new installation only
        # when an administrator password has been configured.
        if ADMIN_PASSWORD and not one(
            "SELECT id FROM users WHERE name=?",
            (ADMIN_USER,)
        ):
            if len(ADMIN_PASSWORD) < 12:
                raise RuntimeError(
                    "ADMIN_PASSWORD must be at least 12 characters."
                )

            conn.execute(
                "INSERT INTO users(name,pwd) VALUES (?,?)",
                (
                    ADMIN_USER,
                    generate_password_hash(ADMIN_PASSWORD)
                )
            )

# ============================================================
# EMAIL DATABASE UPGRADE
# ============================================================

def initialize_email_database():
    conn = db()

    with conn:
        conn.execute("BEGIN IMMEDIATE")

        columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(users)"
            ).fetchall()
        }

        # Existing users initially have no linked email.
        if "email" not in columns:
            conn.execute(
                """
                ALTER TABLE users
                ADD COLUMN email TEXT
                """
            )

        if "email_verified" not in columns:
            conn.execute(
                """
                ALTER TABLE users
                ADD COLUMN email_verified
                INTEGER NOT NULL DEFAULT 0
                """
            )

        if "auth_version" not in columns:
            conn.execute(
                """
                ALTER TABLE users
                ADD COLUMN auth_version
                INTEGER NOT NULL DEFAULT 0
                """
            )

        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS
            unique_registered_email
            ON users(email COLLATE NOCASE)
            WHERE email IS NOT NULL AND email != ''
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_codes (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                purpose TEXT NOT NULL,
                uid INTEGER REFERENCES users(id),
                code_hash TEXT NOT NULL,
                created REAL NOT NULL,
                expires REAL NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                used INTEGER NOT NULL DEFAULT 0
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            email_codes_lookup
            ON email_codes(email, purpose, created)
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                created REAL NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            email_requests_lookup
            ON email_requests(email, created)
            """
        )

        # Delete old verification records.
        conn.execute(
            """
            DELETE FROM email_codes
            WHERE expires < ?
            """,
            (time.time() - 86400,)
        )

        conn.execute(
            """
            DELETE FROM email_requests
            WHERE created < ?
            """,
            (time.time() - 86400,)
        )

    print(
        "[EMAIL] Email database initialized.",
        flush=True
    )
def repair_trials_once():
    """
    OPTION B:
    Restore unpaid users who have no interview record
    but were marked as having used their trial.
    """

    if setting(REPAIR_KEY):
        return

    conn = db()

    stamp = datetime.now(HK).strftime(
        "%Y%m%d_%H%M%S_%f"
    )

    backup_path = BACKUP_DIR / (
        f"before_trial_repair_{stamp}_{os.getpid()}.sqlite3"
    )

    backup = sqlite3.connect(backup_path)

    try:
        conn.backup(backup)
    finally:
        backup.close()

    with conn:
        conn.execute("BEGIN IMMEDIATE")

        if setting(REPAIR_KEY):
            return

        result = conn.execute(
            """
            UPDATE users
            SET trial_used=0

            WHERE trial_used=1

            AND NOT EXISTS (
                SELECT 1 FROM runs
                WHERE runs.uid=users.id
            )

            AND NOT EXISTS (
                SELECT 1 FROM orders
                WHERE orders.uid=users.id
                AND orders.paid=1
            )
            """
        )

        count = result.rowcount

        save_setting(
            REPAIR_KEY,
            encode({
                "completed": datetime.now(HK).isoformat(),
                "restored": count,
                "backup": backup_path.name,
            })
        )

    print(
        f"[FREE TRIAL REPAIR] Restored {count} accounts.",
        flush=True
    )



with app.app_context():

    if DB.exists():

        existing_tables = {
            row["name"]
            for row in db().execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table'"
            )
        }

        if "settings" in existing_tables:

            old_io_bank = one(
                "SELECT 1 FROM settings WHERE key=?",
                ("full_question_bank_import_v1",)
            )

            if old_io_bank:
                raise RuntimeError(
                    "An IO database was selected. "
                    "Set DB_PATH to a separate CI database."
                )

    initialize_database()
    initialize_email_database()
    repair_trials_once()



# ============================================================
# AUTHENTICATION AND PERMISSIONS
# ============================================================

def user():
    uid = session.get("uid")

    if uid is None:
        return None

    row = one(
        """
        SELECT *
        FROM users
        WHERE id=?
        """,
        (uid,)
    )

    if not row:
        session.clear()
        return None

    if session.get("auth_version") != row["auth_version"]:
        session.clear()
        return None

    return row


def login_user(row):
    session.clear()

    session["uid"] = row["id"]

    session["auth_version"] = row["auth_version"]


def require_user():
    u = user()

    if not u:
        abort(401, "請先登入。")

    return u


def is_admin(u):
    return bool(
        u and u["name"] == ADMIN_USER
    )


def require_admin():
    u = require_user()

    if not is_admin(u):
        abort(403, "沒有管理員權限。")

    return u


def paid(uid):
    return one(
        """
        SELECT 1 FROM orders
        WHERE uid=? AND paid=1 LIMIT 1
        """,
        (uid,)
    ) is not None


def trial_available(uid):
    row = one(
        "SELECT trial_used FROM users WHERE id=?",
        (uid,)
    )

    return bool(
        row and row["trial_used"] in (0, None)
    )


def get_run(uid):
    return one(
        "SELECT * FROM runs WHERE uid=?",
        (uid,)
    )


def elapsed(run):
    return max(
        0,
        time.time()
        - run["start"]
        + float(run["time_offset"] or 0)
    )


def finished(run):
    return bool(
        run["finished"]
        or elapsed(run) >= TOTAL
    )


def accessible_run():
    u = require_user()
    uid = u["id"]
    run = get_run(uid)

    if not run:
        return u, None

    # A consumed free trial may access its own interview.
    if paid(uid) or run["is_trial"] == 1:
        return u, run

    abort(403, "請購買練習通行證。")


def current_index(cards, passed):
    end = 0

    for index, card in enumerate(cards):
        end += card["seconds"]

        if passed < end:
            return index, end

    return None, end


def active_run():
    u, run = accessible_run()

    if not run or finished(run):
        abort(400, "面試已結束，請返回面試回顧。")

    if request.form.get("run_start") != str(run["start"]):
        abort(400, "面試記錄已更新，請重新整理頁面。")

    cards = json.loads(run["cards"])
    idx, end = current_index(cards, elapsed(run))

    submitted = request.form.get(
        "idx",
        type=int
    )

    if idx is None or idx != submitted:
        abort(400, "此題作答時間已結束。")

    return u, run, cards, idx, end


# ============================================================
# REQUEST PROTECTION
# ============================================================

@app.before_request
def check_requests():
    if request.method != "POST":
        return

    if request.endpoint == "webhook":
        return

    if request.endpoint == "admin_video_save":
        require_admin()

    elif (
        request.content_length is not None
        and request.content_length > FILE_LIMIT + 1024 * 1024
    ):
        abort(413)

    expected = session.get("csrf", "")
    given = request.form.get("csrf", "")

    if not expected or not secrets.compare_digest(
        expected.encode(),
        given.encode()
    ):
        abort(400, "表格已失效，請重新整理頁面。")


@app.after_request
def response_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"

    return response


@app.template_filter("hktime")
def hktime(value):
    try:
        return datetime.fromtimestamp(
            float(value), HK
        ).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError):
        return "-"


# ============================================================
# WEBSITE DESIGN
# ============================================================

LAYOUT = """
<!doctype html>
<html lang="zh-HK">
<head>
<meta charset="utf-8">
<meta name="viewport"
      content="width=device-width,initial-scale=1">

<title>CI 面試練習室 | CI Interview Room</title>

<style>
:root{
    --primary:#10665c;
    --dark:#123b38;
    --muted:#617873;
    --border:#d5e4df;
    --bg:#f2f7f5;
}

*{box-sizing:border-box}

body{
    margin:0;
    background:var(--bg);
    color:#193f3b;
    font:17px/1.7 system-ui,sans-serif;
}

main{
    max-width:920px;
    margin:auto;
    padding:20px;
}
/* ==========================================================
   NAVIGATION BAR
   ========================================================== */

nav{
    background:#103f3b;
    color:white;
    padding:14px 22px;
    box-shadow:0 3px 12px #103f3b20;
}

.nav-container{
    max-width:880px;
    margin:auto;
    display:flex;
    justify-content:space-between;
    align-items:center;
    gap:15px;
    flex-wrap:wrap;
}

.nav-brand{
    color:white;
    text-decoration:none;
    font-weight:800;
    font-size:20px;
    letter-spacing:.5px;
}

.nav-actions{
    display:flex;
    align-items:center;
    justify-content:flex-end;
    gap:15px;
    flex-wrap:wrap;
}

.nav-username{
    color:#d9eee9;
    font-size:15px;
    font-weight:500;
    overflow-wrap:anywhere;
}

.nav-link{
    color:white;
    text-decoration:none;
    font-weight:600;
    font-size:15px;
}

.nav-link:hover{
    color:#b9f5df;
    text-decoration:underline;
}

.nav-logout-form{
    display:inline-flex;
    align-items:center;
    margin:0;
    padding:0;
}

.nav-logout-button{
    background:#ffffff18;
    color:white;
    border:1px solid #ffffff65;
    padding:7px 16px;
    border-radius:8px;
    font-size:15px;
    font-weight:600;
    margin:0;
    cursor:pointer;
    transition:background .2s;
}

.nav-logout-button:hover{
    background:#b43d3d;
    border-color:#b43d3d;
}

@media(max-width:600px){

    nav{
        padding:12px 15px;
    }

    .nav-container{
        gap:12px;
    }

    .nav-brand{
        font-size:18px;
    }

    .nav-actions{
        gap:12px;
        justify-content:flex-start;
    }

    .nav-username{
        font-size:14px;
    }

    .nav-link{
        font-size:14px;
    }

    .nav-logout-button{
        padding:6px 12px;
        font-size:14px;
    }
}

h1,h2,h3{
    line-height:1.4;
    margin-top:0;
}

a{
    color:var(--primary);
    overflow-wrap:anywhere;
}

article{
    background:white;
    padding:23px;
    border:1px solid var(--border);
    border-radius:16px;
    margin:18px 0;
    box-shadow:0 4px 18px #163c3507;
}

.hero{
    background:linear-gradient(130deg,#103f3b,#16786a);
    color:white;
    padding:30px;
    border-radius:18px;
    margin:15px 0;
}

.hero small{color:#d9eee9}

.hero h1{font-size:30px}

button,.btn{
    background:var(--primary);
    color:white;
    border:0;
    border-radius:9px;
    padding:11px 18px;
    font:inherit;
    cursor:pointer;
    text-decoration:none;
    display:inline-block;
    margin:4px 2px;
}

button:hover,.btn:hover{
    background:#084d45;
}

button:disabled{
    opacity:.5;
    cursor:not-allowed;
}

.danger{background:#a43d3d}
.secondary{background:#506b67}

input,textarea,select{
    border:1px solid #bfd2cc;
    padding:11px;
    border-radius:8px;
    font:inherit;
    max-width:100%;
    background:white;
}

input:not([type=checkbox]):not([type=hidden]),
textarea{
    width:100%;
}

textarea{
    resize:vertical;
}

label{
    display:block;
    margin:12px 0;
}

small{
    color:var(--muted);
}

.notice{
    padding:15px;
    border-radius:10px;
    margin:15px 0;
    background:#e3f5ec;
    color:#166348;
}

.warning{
    background:#fff3d9;
    color:#80570c;
}

.price{
    color:var(--primary);
    font-size:28px;
    font-weight:bold;
}

.grid{
    display:grid;
    grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
    gap:14px;
}

.stat{
    background:#e8f3ef;
    border-radius:12px;
    padding:16px;
    text-align:center;
}

.stat strong{
    font-size:24px;
    display:block;
}

video{
    display:block;
    width:100%;
    max-height:530px;
    border-radius:12px;
    background:#102927;
}

audio{
    width:100%;
    margin:10px 0;
}

.video-wrap{
    overflow:hidden;
    border-radius:12px;
    margin:14px 0;
}

.timer{
    position:sticky;
    top:8px;
    z-index:5;
    background:#103f3b;
    color:white;
    padding:15px;
    border-radius:12px;
    display:flex;
    justify-content:space-between;
    gap:10px;
    flex-wrap:wrap;
}

.timer b{
    font-size:21px;
}

details{
    background:#f0f7f4;
    border-radius:10px;
    margin:12px 0;
    padding:12px;
}

summary{
    cursor:pointer;
    font-weight:bold;
}

.pre{
    white-space:pre-wrap;
    overflow-wrap:anywhere;
}

table{
    width:100%;
    border-collapse:collapse;
    font-size:15px;
}

td,th{
    border:1px solid var(--border);
    padding:10px;
    text-align:left;
    vertical-align:top;
}

th{background:#e2f0eb}

.table-wrap{
    overflow-x:auto;
}

.inline{
    display:inline-block;
}

.qr{
    max-width:250px;
    width:100%;
    border-radius:12px;
}

.score{
    color:#14655d;
    font-weight:bold;
    font-size:20px;
}

footer{
    text-align:center;
    margin:35px 0;
    color:#637e77;
    font-size:13px;
}

@media(max-width:600px){
    main{padding:12px}
    article{padding:17px}
    .hero{padding:22px}
    .hero h1{font-size:25px}
    body{font-size:16px}
    h2{font-size:21px}
    .timer{font-size:14px}
}

</style>
</head>

<body>

<nav>
    <div class="nav-container">

        <a href="/" class="nav-brand">
            CI 面試練習室
        </a>

        {% if viewer %}

            <div class="nav-actions">

                <span class="nav-username">
                    👤 {{ viewer.name }}
                </span>

                <a href="/" class="nav-link">
                    首頁
                </a>

                {% if admin_access %}

                    <a href="/admin" class="nav-link">
                        ⚙️ 管理介面
                    </a>

                {% endif %}

                <form method="post"
                      action="/logout"
                      class="nav-logout-form"
                      onsubmit="return confirm('確定要登出嗎？')">

                    <input type="hidden"
                           name="csrf"
                           value="{{ csrf }}">

                    <button type="submit"
                            class="nav-logout-button">
                        登出
                    </button>

                </form>

            </div>

        {% else %}

            <a href="/" class="nav-link">
                登入 / 免費註冊
            </a>

        {% endif %}

    </div>
</nav>

<main>

{% macro token() %}
<input type="hidden" name="csrf" value="{{ csrf }}">
{% endmacro %}

{% macro action(path,label) %}
<form method="post" action="{{ path }}" class="inline">
    {{ token() }}
    <button>{{ label }}</button>
</form>
{% endmacro %}

{% for message in get_flashed_messages() %}
<div class="notice">{{ message }}</div>
{% endfor %}
"""

# ============================================================
# WEBSITE FOOTER — WITH VISIBLE PRIVACY POLICY LINK
# ============================================================

FOOTER = """
<footer style="
    margin-top:40px;
    padding:28px 16px;
    border-top:1px solid #d5e4df;
    text-align:center;
    line-height:1.9;
">

    <div style="
        font-size:19px;
        font-weight:bold;
        color:#10665c;
        margin-bottom:12px;
    ">
        CI 面試練習室
    </div>

    <div style="
        background:#e8f3ef;
        border:1px solid #d5e4df;
        border-radius:14px;
        padding:20px;
        margin:15px auto;
        max-width:520px;
    ">

        <div style="
            font-size:17px;
            font-weight:bold;
            color:#103f3b;
            margin-bottom:8px;
        ">
            📧 客戶支援及查詢
        </div>

        <p style="
            font-size:14px;
            color:#506b67;
            margin:8px 0 12px;
        ">
            如有任何帳戶、付款或使用上的問題，
            歡迎透過電郵聯絡我們。
        </p>

        {% if support_email %}

            <a href="mailto:{{ support_email }}?subject=CI面試練習室查詢"
               style="
                   display:inline-block;
                   background:#10665c;
                   color:white;
                   padding:12px 20px;
                   border-radius:9px;
                   text-decoration:none;
                   font-size:16px;
                   font-weight:bold;
                   overflow-wrap:anywhere;
                   max-width:100%;
               ">
                ✉️ {{ support_email }}
            </a>

        {% else %}

            <p style="color:#506b67;">
                支援電郵暫未設定，請稍後再試。
            </p>

        {% endif %}

        {% if support_hours %}

            <p style="
                font-size:13px;
                color:#617873;
                margin:14px 0 0;
            ">
                <strong>支援時間：</strong>
                {{ support_hours }}
            </p>

        {% endif %}

        {% if support_response_time %}

            <p style="
                font-size:13px;
                color:#617873;
                margin:8px 0 0;
            ">
                <strong>回覆時間：</strong>
                {{ support_response_time }}
            </p>

        {% endif %}

        <p style="
            font-size:13px;
            color:#617873;
            margin:14px 0 0;
        ">
            查詢時請提供你的用戶名稱，
            以便我們盡快跟進。
        </p>

        <hr style="
            border:0;
            border-top:1px solid #c9dfd7;
            margin:16px 0;
        ">

        <div style="
            font-size:14px;
            color:#80570c;
        ">
            🕐 轉數快（FPS）付款審核

            <br>

            審核及開通程序可能需時最多
            <strong>24小時（1日）</strong>。

            <br>

            如超過24小時仍未獲開通，
            請透過以上電郵聯絡我們。
        </div>

    </div>

    <!-- PRIVACY POLICY LINK -->

    <div style="
        margin:22px auto;
        padding:18px;
        max-width:520px;
        background:white;
        border:1px solid #d5e4df;
        border-radius:12px;
    ">

        <div style="
            font-size:16px;
            font-weight:bold;
            color:#103f3b;
            margin-bottom:8px;
        ">
            🔒 私隱及個人資料保障
        </div>

        <p style="
            margin:8px 0 14px;
            color:#506b67;
            font-size:14px;
        ">
            了解我們如何收集、使用、儲存及保護你的個人資料，
            以及如何提出查閱、更正或刪除資料的要求。
        </p>

        <a href="{{ url_for('privacy') }}"
           style="
               display:inline-block;
               background:#10665c;
               color:white;
               padding:10px 22px;
               border-radius:8px;
               text-decoration:none;
               font-size:15px;
               font-weight:bold;
           ">
            查看私隱政策
        </a>

    </div>

    <div style="
        font-size:13px;
        color:#617873;
        margin-top:20px;
    ">

        © {{ current_year }} CI 面試練習室

        <br>

        All Rights Reserved.

        <br><br>

        <a href="{{ url_for('privacy') }}"
           style="
               color:#10665c;
               text-decoration:underline;
           ">
            私隱政策 Privacy Policy
        </a>

        <br><br>

        本平台為獨立備試工具，

        <br>

        並非香港海關官方教材，
        亦與香港海關沒有任何隸屬關係。

    </div>

</footer>

</main>
</body>
</html>
"""

def page(template, **values):
    csrf = session.setdefault(
        "csrf",
        secrets.token_urlsafe(32)
    )

    viewer = user()

    return render_template_string(
        LAYOUT + template + FOOTER,
        csrf=csrf,
        viewer=viewer,
        admin_access=is_admin(viewer),
        **values
    )


# ============================================================
# HOMEPAGE
# ============================================================

@app.get("/")
def home():
    u = user()

    run = get_run(u["id"]) if u else None

    unlocked = bool(u and paid(u["id"]))

    trial_left = bool(
        u and not unlocked and trial_available(u["id"])
    )

    trial_run = bool(
        run and run["is_trial"] and not unlocked
    )

    done = bool(run and finished(run))

    minutes = (
        max(0, math.ceil((TOTAL - elapsed(run)) / 60))
        if run else 0
    )

    pending = bool(
        u and one(
            """
            SELECT 1 FROM payment_proofs
            WHERE uid=? AND status='pending'
            LIMIT 1
            """,
            (u["id"],)
        )
    )

    video = setting("demo_video")

    return page("""
    <section class="hero">
        <h1>海關督察模擬面試</h1>

        <p>
            有系統地準備香港海關督察遴選面試，
            掌握海關知識、領導技巧及臨場應變能力。
        </p>

        <small>
            自我介紹 · 個人題 · 情景題 · 時事題 ·
            部門題 · 國情題
        </small>
    </section>

    <div class="grid">
        <div class="stat">
            <strong>{{ bank_total }} 題</strong>
            海關督察面試題庫
        </div>

        <div class="stat">
            <strong>28 分鐘</strong>
            限時作答
        </div>

        <div class="stat">
            <strong>6 大範疇</strong>
            全面練習
        </div>
    </div>

    {% if video %}
    <article>
        <h2>▶ {{ video_title }}</h2>

        <div class="video-wrap">
            <video
                controls
                playsinline
                preload="metadata"
                src="/demo-video?v={{ video }}">
                你的瀏覽器不支援影片播放。
            </video>
        </div>

        <p class="pre">{{ video_description }}</p>

        <small>
            觀看示範影片不會扣除免費試用次數。
        </small>
    </article>
    {% endif %}


<!-- =====================================================
         FREE SELF-INTRODUCTION SAMPLE SECTION
         ===================================================== -->

    <article id="self-introduction"
             style="
                padding:0;
                overflow:hidden;
                border:1px solid #c8dfd7;
                box-shadow:0 5px 20px #103f3b10;
             ">

        <!-- HEADER -->

        <div style="
            background:linear-gradient(135deg,#103f3b,#16786a);
            padding:26px 22px;
            color:white;
        ">

            <span style="
                display:inline-block;
                background:#ffffff25;
                border:1px solid #ffffff50;
                color:white;
                padding:5px 14px;
                border-radius:30px;
                font-size:13px;
                font-weight:bold;
                margin-bottom:12px;
            ">
                ⭐ 免費示範 · FREE SAMPLE
            </span>

            <h2 style="
                color:white;
                margin:0 0 10px;
                font-size:25px;
                line-height:1.5;
            ">
                優秀自我介紹示範
            </h2>

            <p style="
                color:#e0f4ed;
                margin:0;
                font-size:16px;
                line-height:1.8;
            ">
                面試的第一印象，由自我介紹開始。
                學習如何透過真實經歷，
                展示你的個人能力、投考動機及適合海關督察的特質。
            </p>

        </div>

        <div style="padding:22px;">

            <!-- QUICK INFORMATION -->

            <div class="grid">

                <div class="stat">

                    <strong>3</strong>

                    語言示範

                </div>

                <div class="stat">

                    <strong>2–3 分鐘</strong>

                    建議練習長度

                </div>

                <div class="stat">

                    <strong>4</strong>

                    核心作答部分

                </div>

            </div>

            <!-- INTRODUCTION NOTICE -->

            <div class="notice">

                <strong>
                    💡 自我介紹唔係背履歷
                </strong>

                <p style="margin-bottom:0">

                    一個有說服力的自我介紹，
                    不應只列出學歷及工作經驗，
                    更應透過具體事例，
                    展示你的判斷力、責任感、
                    溝通能力及投考動機。

                </p>

            </div>

            <!-- =================================================
                 SAMPLE CANDIDATE PROFILE
                 ================================================= -->

            <div style="
                border:1px solid #d5e4df;
                border-radius:12px;
                padding:18px;
                margin:18px 0;
                background:#fafdfc;
            ">

                <h3 style="
                    color:#10665c;
                    margin:0 0 12px;
                ">
                    👤 示範考生背景
                </h3>

                <p style="margin:7px 0">
                    <b>姓名：</b>陳俊熙（Jason Chan）
                </p>

                <p style="margin:7px 0">
                    <b>學歷：</b>工商管理學士
                </p>

                <p style="margin:7px 0">
                    <b>工作經驗：</b>兩年銀行客戶服務經驗
                </p>

                <p style="margin:7px 0">
                    <b>個人特質：</b>
                    冷靜、細心、有責任感、具團隊精神
                </p>

                <p style="margin:7px 0">
                    <b>投考職位：</b>海關督察
                </p>

                <small>
                    以下人物及經歷均為虛構示範，
                    並非真實考生資料。
                </small>

            </div>

            <!-- =================================================
                 CANTONESE SAMPLE
                 ================================================= -->

            <details style="
                border:1px solid #c9dfd7;
                padding:0;
                overflow:hidden;
                margin:15px 0;
            ">

                <summary style="
                    padding:18px;
                    background:#e3f5ec;
                    color:#10665c;
                    font-size:18px;
                    cursor:pointer;
                ">

                    🇭🇰 廣東話自我介紹示範

                    <br>

                    <small style="
                        font-weight:normal;
                        color:#506b67;
                    ">
                        點擊展開完整示範答案
                    </small>

                </summary>

                <div style="
                    background:white;
                    padding:20px;
                    line-height:2;
                ">

                    <div style="
                        padding:15px;
                        background:#f2f7f5;
                        border-left:4px solid #10665c;
                        border-radius:6px;
                        margin-bottom:20px;
                    ">

                        <b>考官：</b>

                        <br>

                        請你用廣東話介紹一下自己，
                        同埋講下點解你想投考海關督察。

                    </div>

                    <h3 style="color:#10665c">
                        🎤 示範答案
                    </h3>

                    <p>

                        各位長官早晨，多謝各位俾我今次面試嘅機會。
                        我叫陳俊熙，畢業於工商管理學系，
                        過去兩年一直喺銀行從事前線客戶服務工作，
                        主要負責處理客戶查詢、核對申請資料，
                        以及協助處理一啲比較複雜嘅個案。

                    </p>

                    <p>

                        如果要用一個工作習慣去形容自己，
                        我會話自己係一個習慣先了解事實，
                        再作判斷嘅人。
                        呢個習慣亦係我考慮投考海關督察嘅其中一個原因。

                    </p>

                    <p>

                        我記得有一次，一位客戶因為趕住出外公幹，
                        希望我哋可以即日完成一項銀行服務申請。
                        不過喺核對資料嘅過程中，
                        我發現佢提交嘅文件同系統紀錄有出入。
                        當時客戶情緒比較激動，
                        仲質疑我哋點解唔可以彈性處理。

                    </p>

                    <p>

                        面對呢個情況，
                        我首先耐心聆聽客戶嘅需要，
                        了解佢實際上最急切想解決嘅問題。
                        之後，我重新核對相關紀錄同內部指引，
                        並向主管確認可以採取嘅處理方法。
                        確認之後，我用簡單嘅說話向客戶解釋，
                        點解我哋需要進一步核實資料，
                        同時為佢列出可以接受嘅補充文件，
                        協助佢盡快完成申請。

                    </p>

                    <p>

                        最後，客戶成功喺當日補交所需文件，
                        我哋亦喺符合程序嘅情況下完成申請。
                        呢次經歷令我明白，
                        堅持原則同提供良好服務並唔係互相矛盾。
                        關鍵在於我哋能否喺壓力之下保持冷靜，
                        作出有根據嘅判斷，
                        同時令對方明白我哋嘅決定。

                    </p>

                    <p>

                        除咗前線工作之外，
                        我亦曾經負責協助培訓新同事。
                        我會按照佢哋嘅學習進度，
                        將複雜嘅工作程序拆解成唔同部分，
                        並透過實際個案同定期回饋，
                        協助佢哋逐步建立獨立處理問題嘅能力。
                        呢段經歷令我體會到，
                        領導唔單止係分配工作，
                        更加係了解團隊成員嘅需要，
                        同埋對團隊嘅表現負責。

                    </p>

                    <p>

                        至於點解我選擇投考海關督察，
                        係因為香港海關嘅工作結合咗執法、
                        監管同公共服務三個範疇。

                        例如打擊冒牌貨品，
                        唔單止保障商標持有人嘅權益，
                        亦保障消費者同守法商戶，
                        維護香港作為國際商貿中心嘅信譽。

                        我亦了解到，海關督察除咗參與前線工作，
                        仲需要監督下屬、安排工作、
                        協助處理人事及行政事務，
                        並對團隊嘅工作質素負責。

                        呢種結合專業判斷、團隊管理
                        同公共服務嘅工作，
                        正正係我希望長遠發展嘅方向。

                    </p>

                    <p>

                        我明白由銀行前線工作轉到紀律部隊，
                        喺工作性質、紀律要求、體能同輪班安排方面，
                        都會面對唔少新挑戰。
                        所以我一直有留意部門嘅工作同最新發展，
                        亦有透過恆常運動、語言練習及模擬面試，
                        為自己做好準備。

                    </p>

                    <p>

                        如果有機會加入香港海關，
                        我希望將過去累積嘅前線經驗、
                        處理問題嘅能力同團隊合作精神帶入部門，
                        同時保持謙虛學習嘅態度，
                        逐步成為一位能夠獨立判斷、
                        帶領團隊，並且值得市民信任嘅海關督察。

                    </p>

                    <p>

                        多謝各位長官。

                    </p>

                    <div class="notice">

                        <strong>
                            ⭐ 值得學習的地方
                        </strong>

                        <ul>

                            <li>
                                開場簡潔，迅速交代個人背景。
                            </li>

                            <li>
                                透過具體工作經歷展示個人能力，
                                而非單純形容自己細心。
                            </li>

                            <li>
                                展示如何平衡程序、公平及服務態度。
                            </li>

                            <li>
                                加入培訓新同事的經歷，
                                展示領導潛質。
                            </li>

                            <li>
                                將個人經驗與海關督察的工作要求連繫。
                            </li>

                            <li>
                                主動承認未來挑戰，
                                展示成熟及務實的心態。
                            </li>

                        </ul>

                    </div>

                </div>

            </details>

            <!-- =================================================
                 ENGLISH SAMPLE
                 ================================================= -->

            <details style="
                border:1px solid #c9dfd7;
                padding:0;
                overflow:hidden;
                margin:15px 0;
            ">

                <summary style="
                    background:#e3f5ec;
                    padding:18px;
                    color:#10665c;
                    font-size:18px;
                    cursor:pointer;
                ">

                    🇬🇧 English Self-introduction

                    <br>

                    <small style="
                        font-weight:normal;
                        color:#506b67;
                    ">
                        點擊展開英文自我介紹示範
                    </small>

                </summary>

                <div style="
                    background:white;
                    padding:20px;
                    line-height:1.9;
                ">

                    <div style="
                        padding:15px;
                        background:#f2f7f5;
                        border-left:4px solid #10665c;
                        border-radius:6px;
                    ">

                        <b>Interviewer:</b>

                        <br>

                        Please introduce yourself and explain why
                        you would like to become an Inspector of Customs and Excise.

                    </div>

                    <h3 style="color:#10665c">
                        🎤 Model Answer
                    </h3>

                    <p>

                        Good morning, members of the interview panel.
                        Thank you for giving me this opportunity
                        to introduce myself.

                    </p>

                    <p>

                        My name is Jason Chan.
                        I graduated with a bachelor's degree in
                        Business Administration and have spent
                        the past two years working in frontline
                        customer service in the banking industry.

                    </p>

                    <p>

                        My responsibilities include handling customer
                        enquiries, verifying application documents
                        and resolving complicated cases.
                        Through these experiences, I have developed
                        a strong sense of responsibility and the
                        ability to make reasoned decisions under pressure.

                    </p>

                    <p>

                        One particular experience has had a significant
                        influence on my decision to pursue a career
                        in the Customs and Excise Department.

                    </p>

                    <p>

                        On one occasion, a customer urgently needed
                        to complete a banking application before
                        travelling overseas.
                        However, I discovered a discrepancy between
                        the documents he submitted and our existing records.
                        The customer became frustrated and requested
                        that I make an exception.

                    </p>

                    <p>

                        Instead of simply rejecting his request,
                        I listened carefully to his concerns,
                        reviewed the relevant procedures and consulted
                        my supervisor about the available options.

                    </p>

                    <p>

                        I then explained the reasons for the verification
                        requirements in plain language and provided
                        him with a clear list of acceptable
                        supporting documents.

                    </p>

                    <p>

                        Eventually, the customer provided the required
                        documents, and we were able to complete
                        the application that day without compromising
                        our procedures.

                    </p>

                    <p>

                        This experience taught me that professionalism
                        involves more than following rules.
                        It also requires sound judgement, empathy
                        and the ability to communicate difficult
                        decisions effectively.

                    </p>

                    <p>

                        In addition, I have assisted in training
                        new colleagues.
                        By adapting my guidance to their individual
                        learning needs, I helped them develop the
                        confidence to handle cases independently.
                        This experience strengthened my interest
                        in leadership and team development.

                    </p>

                    <p>

                        I am particularly attracted to the Immigration
                        Department because its work combines law
                        enforcement with public service.
                        I believe that an Inspector of Customs and Excise must
                        demonstrate integrity, exercise impartial
                        judgement and lead a team responsibly,
                        while remaining sensitive to the needs
                        of the public.

                    </p>

                    <p>

                        I understand that a career in a disciplined
                        service requires commitment, adaptability
                        and continuous learning.
                        I have been preparing myself through regular
                        physical exercise, language practice and
                        research into the Department's responsibilities.

                    </p>

                    <p>

                        If given the opportunity to join the Department,
                        I hope to build on my frontline experience,
                        develop my leadership abilities and become
                        an officer who serves the community with
                        integrity, professionalism and dedication.

                    </p>

                    <p>

                        Thank you for your time.

                    </p>

                    <div class="notice">

                        <strong>
                            ⭐ 值得學習的英文表達
                        </strong>

                        <p>

                            <b>Sound judgement</b>

                            <br>

                            良好的判斷力

                        </p>

                        <p>

                            <b>Make reasoned decisions under pressure</b>

                            <br>

                            在壓力下作出有理據的決定

                        </p>

                        <p>

                            <b>Without compromising our procedures</b>

                            <br>

                            在不違反既定程序的情況下

                        </p>

                        <p>

                            <b>Exercise impartial judgement</b>

                            <br>

                            作出公平及不偏不倚的判斷

                        </p>

                        <p>

                            <b>Serve the community with integrity</b>

                            <br>

                            以誠信服務社會

                        </p>

                    </div>

                </div>

            </details>

            <!-- =================================================
                 MANDARIN SAMPLE
                 ================================================= -->

            <details style="
                border:1px solid #c9dfd7;
                padding:0;
                overflow:hidden;
                margin:15px 0;
            ">

                <summary style="
                    background:#e3f5ec;
                    padding:18px;
                    color:#10665c;
                    font-size:18px;
                    cursor:pointer;
                ">

                    🇨🇳 普通話自我介紹示範

                    <br>

                    <small style="
                        font-weight:normal;
                        color:#506b67;
                    ">
                        點擊展開普通話完整示範
                    </small>

                </summary>

                <div style="
                    background:white;
                    padding:20px;
                    line-height:2;
                ">

                    <div style="
                        padding:15px;
                        background:#f2f7f5;
                        border-left:4px solid #10665c;
                        border-radius:6px;
                    ">

                        <b>考官：</b>

                        <br>

                        請你用普通話介紹一下自己，
                        並說明你為甚麼希望成為一名海關督察。

                    </div>

                    <h3 style="color:#10665c">
                        🎤 示範答案
                    </h3>

                    <p>

                        各位考官，早上好！
                        非常感謝各位給我這次面試的機會。

                    </p>

                    <p>

                        我叫陳俊熙，畢業於工商管理學系。
                        過去兩年，我一直在銀行從事前線客戶服務工作，
                        主要負責處理客戶查詢、核實申請資料，
                        以及協助處理較為複雜的個案。

                    </p>

                    <p>

                        這段工作經歷不但提升了我的溝通能力，
                        也培養了我在壓力下保持冷靜、
                        分析問題及作出判斷的能力。

                    </p>

                    <p>

                        我想分享一次令我印象深刻的工作經歷。

                    </p>

                    <p>

                        有一次，一位客戶因為即將出國公幹，
                        希望我們能夠在當天完成一項銀行服務申請。
                        然而，在核實資料的過程中，
                        我發現他所提交的文件與系統紀錄並不一致。
                        當時，客戶的情緒比較激動，
                        並希望我們能夠作出特別安排。

                    </p>

                    <p>

                        面對這個情況，
                        我首先耐心聆聽客戶的需要，
                        了解他最急切希望解決的問題。
                        隨後，我重新核對相關資料及內部指引，
                        並向主管確認可行的處理方法。

                    </p>

                    <p>

                        在確認相關程序後，
                        我以簡單清晰的語言向客戶解釋核實資料的必要性，
                        同時向他提供可以接受的補充文件清單，
                        協助他盡快完成申請。

                    </p>

                    <p>

                        最終，客戶成功在當天補交所需文件，
                        我們也在符合既定程序的情況下完成了申請。

                    </p>

                    <p>

                        這次經歷令我明白，
                        堅持原則與提供優質服務並不矛盾。
                        關鍵在於能否客觀地分析問題，
                        在壓力下作出合理的判斷，
                        並以適當的方式向對方解釋。

                    </p>

                    <p>

                        除了前線工作以外，
                        我也曾經協助培訓新同事。
                        在指導他們的過程中，
                        我學會了如何根據不同人的學習需要調整教學方式，
                        並透過定期回饋，
                        協助他們逐步建立獨立工作的能力。

                    </p>

                    <p>

                        我希望投考海關督察，
                        是因為香港海關的工作既涉及執法，
                        也涉及保障消費者權益、
                        保護知識產權及便利合法貿易。

                        我認為，海關督察除了需要具備
                        良好的分析能力和專業判斷力，
                        還需要懂得分配工作、指導下屬，
                        並對團隊的表現承擔責任。

                        過去的前線服務經驗，
                        讓我明白公平處理問題、
                        準確核實資料及清晰溝通的重要性。
                        我希望將這些經驗帶到海關，
                        在接受專業培訓後，
                        為維護香港的商貿秩序和市民利益作出貢獻。

                    </p>

                    <p>

                        我明白紀律部隊的工作具有一定的挑戰性，
                        因此，我一直透過體能訓練、語言練習，
                        以及了解部門的工作，
                        為自己做好準備。

                    </p>

                    <p>

                        如果有機會加入香港海關，
                        我希望能夠充分發揮自己的長處，
                        同時不斷學習和提升自己，
                        成為一名有責任感、具備專業判斷能力，
                        並且值得市民信任的海關督察。

                    </p>

                    <p>

                        謝謝各位考官。

                    </p>

                    <div class="notice">

                        <strong>
                            ⭐ 普通話作答技巧
                        </strong>

                        <ul>

                            <li>避免直接將廣東話逐字翻譯。</li>

                            <li>使用自然及完整的普通話句式。</li>

                            <li>保持適當語速及清晰發音。</li>

                            <li>善用「首先、隨後、最終」組織內容。</li>

                            <li>遇到不熟悉的詞語，可改用簡單的表達方式。</li>

                        </ul>

                    </div>

                </div>

            </details>

            <!-- =================================================
                 ANSWER FRAMEWORK
                 ================================================= -->

            <details style="
                margin-top:20px;
                border:1px solid #d5e4df;
            ">

                <summary style="
                    color:#10665c;
                    font-size:18px;
                    padding:5px;
                ">

                    📖 自我介紹黃金四段式框架

                </summary>

                <div style="
                    padding:10px 3px;
                ">

                    <div style="
                        background:white;
                        padding:16px;
                        border-radius:12px;
                        margin:12px 0;
                        border-left:5px solid #10665c;
                    ">

                        <b style="color:#10665c">
                            01｜個人背景
                        </b>

                        <p>
                            建議時間：20–30秒
                        </p>

                        <p>
                            姓名、學歷、工作經驗及
                            最具代表性的個人特質。
                        </p>

                        <small>
                            重點：簡潔直接，
                            不需要逐項背誦履歷。
                        </small>

                    </div>

                    <div style="
                        background:white;
                        padding:16px;
                        border-radius:12px;
                        margin:12px 0;
                        border-left:5px solid #10665c;
                    ">

                        <b style="color:#10665c">
                            02｜具體經歷
                        </b>

                        <p>
                            建議時間：60–75秒
                        </p>

                        <p>
                            選擇一件能夠展示你個人能力的真實經歷，
                            並使用 STAR 框架組織答案。
                        </p>

                        <ul>

                            <li>
                                <b>S – Situation：</b>
                                當時的情況
                            </li>

                            <li>
                                <b>T – Task：</b>
                                你的責任及目標
                            </li>

                            <li>
                                <b>A – Action：</b>
                                你採取的具體行動
                            </li>

                            <li>
                                <b>R – Result：</b>
                                最終結果及反思
                            </li>

                        </ul>

                        <small>
                            重點：考官需要知道你實際做了甚麼，
                            而不只是團隊完成了甚麼。
                        </small>

                    </div>

                    <div style="
                        background:white;
                        padding:16px;
                        border-radius:12px;
                        margin:12px 0;
                        border-left:5px solid #10665c;
                    ">

                        <b style="color:#10665c">
                            03｜投考動機
                        </b>

                        <p>
                            建議時間：30–45秒
                        </p>

                        <p>
                            說明為甚麼選擇香港海關，
                            以及你的個人能力如何配合職位要求。
                        </p>

                        <small>
                            重點：避免只提及薪酬、
                            福利或工作穩定性。
                        </small>

                    </div>

                    <div style="
                        background:white;
                        padding:16px;
                        border-radius:12px;
                        margin:12px 0;
                        border-left:5px solid #10665c;
                    ">

                        <b style="color:#10665c">
                            04｜準備及展望
                        </b>

                        <p>
                            建議時間：20–30秒
                        </p>

                        <p>
                            交代你為投考所作的準備，
                            並以清晰及具體的職業目標作結。
                        </p>

                        <small>
                            重點：展示你對工作挑戰有合理認識，
                            並願意持續學習。
                        </small>

                    </div>

                </div>

            </details>

            <!-- =================================================
                 COMMON MISTAKES
                 ================================================= -->

            <details style="
                background:#fff8e9;
                border:1px solid #f0dfb5;
                margin-top:15px;
            ">

                <summary style="
                    color:#80570c;
                    font-size:18px;
                    padding:5px;
                ">

                    ⚠️ 自我介紹常見五大失誤

                </summary>

                <div style="padding:10px 5px;">

                    <p>
                        <b>❌ 1. 只列出個人優點</b>
                    </p>

                    <p>
                        「我係一個有責任感、有領導能力、
                        同埋有團隊精神嘅人。」
                    </p>

                    <p style="color:#10665c">
                        ✅ 改善方法：透過一件真實事件，
                        證明自己如何承擔責任及解決問題。
                    </p>

                    <hr style="border:0;border-top:1px solid #e8d5a6;">

                    <p>
                        <b>❌ 2. 投考動機過於空泛</b>
                    </p>

                    <p>
                        「我由細到大都想服務市民。」
                    </p>

                    <p style="color:#10665c">
                        ✅ 改善方法：說明哪一段個人經歷，
                        令你對香港海關的工作產生興趣。
                    </p>

                    <hr style="border:0;border-top:1px solid #e8d5a6;">

                    <p>
                        <b>❌ 3. 花太多時間介紹學歷</b>
                    </p>

                    <p style="color:#10665c">
                        ✅ 改善方法：只保留與職位相關的學習、
                        工作或課外活動經驗。
                    </p>

                    <hr style="border:0;border-top:1px solid #e8d5a6;">

                    <p>
                        <b>❌ 4. 完全背誦預先準備的答案</b>
                    </p>

                    <p style="color:#10665c">
                        ✅ 改善方法：記住作答框架及關鍵字，
                        練習以自然方式表達。
                    </p>

                    <hr style="border:0;border-top:1px solid #e8d5a6;">

                    <p>
                        <b>❌ 5. 未能回應延伸追問</b>
                    </p>

                    <p style="color:#10665c">
                        ✅ 改善方法：確保所有經歷均屬真實，
                        並準備解釋自己的行動、決定及反思。
                    </p>

                </div>

            </details>

            <!-- =================================================
                 FOLLOW-UP QUESTIONS
                 ================================================= -->

            <details style="
                margin-top:15px;
                border:1px solid #d5e4df;
            ">

                <summary style="
                    color:#10665c;
                    font-size:18px;
                    padding:5px;
                ">

                    🎯 考官可能提出的延伸追問

                </summary>

                <div style="padding:10px 5px;">

                    <p>
                        完成自我介紹後，
                        嘗試回答以下問題：
                    </p>

                    <ol style="
                        padding-left:25px;
                        line-height:2;
                    ">

                        <li>
                            點解你想放棄銀行工作，
                            轉投紀律部隊？
                        </li>

                        <li>
                            點解你選擇香港海關，
                            而唔係其他紀律部隊？
                        </li>

                        <li>
                            你提到自己有領導能力，
                            可唔可以再舉一個例子？
                        </li>

                        <li>
                            如果當時客戶仍然拒絕合作，
                            你會點處理？
                        </li>

                        <li>
                            你認為自己有邊一方面
                            未能符合海關督察的要求？
                        </li>

                        <li>
                            如果獲派到一個你完全唔熟悉嘅崗位，
                            你會點適應？
                        </li>

                        <li>
                            如果今次投考失敗，
                            你會有咩打算？
                        </li>

                        <li>
                            Why should we select you
                            instead of other candidates?
                        </li>

                        <li>
                            What is the most difficult decision
                            you have ever made?
                        </li>

                        <li>
                            請用普通話說明你如何在壓力下
                            保持良好的工作表現。
                        </li>

                    </ol>

                    <div class="notice">

                        💡 建議每條追問嘗試以30至60秒回答，
                        並透過錄音檢視語速、
                        邏輯及表達方式。

                    </div>

                </div>

            </details>

            <!-- DISCLAIMER -->

            <div style="
                margin-top:20px;
                padding:15px;
                background:#f2f7f5;
                border-radius:10px;
                color:#617873;
                font-size:13px;
                line-height:1.8;
            ">

                <b>📌 使用提示</b>

                <br><br>

                以上內容為模擬面試練習示範，
                並非官方答案或評分準則。

                <br><br>

                建議根據自己的真實背景及經歷修改內容，
                切勿虛構個人經歷或直接背誦示範答案。

                <br><br>

                示範答案提供較完整的內容供學習，
                實際練習時請按語速及指定時間適當刪減。

            </div>

            <!-- =================================================
                 CALL TO ACTION
                 ================================================= -->

            <div style="
                margin-top:22px;
                padding:24px 18px;
                background:linear-gradient(135deg,#103f3b,#16786a);
                border-radius:14px;
                text-align:center;
                color:white;
            ">

                <h3 style="
                    margin:0 0 12px;
                    font-size:21px;
                    color:white;
                ">

                    準備好接受模擬面試挑戰？

                </h3>

                <p style="
                    color:#d9eee9;
                    font-size:15px;
                    margin:12px 0 20px;
                ">

                    從自我介紹到情景題、
                    時事題、部門題及國情題，
                    透過限時練習提升臨場表現。

                </p>

                {% if not u %}

                    <a href="#free-registration"
                       style="
                           background:white;
                           color:#10665c;
                           padding:13px 24px;
                           border-radius:10px;
                           text-decoration:none;
                           display:inline-block;
                           font-weight:bold;
                       ">

                        🎁 立即免費註冊

                    </a>

                    <p style="
                        margin:15px 0 0;
                        font-size:13px;
                        color:#d9eee9;
                    ">

                        免費體驗一次完整模擬面試

                    </p>

                {% elif unlocked %}

                    <p style="
                        margin:0;
                        font-weight:bold;
                    ">

                        ✅ 你已開通無限次模擬面試練習

                    </p>

                {% elif trial_left %}

                    <p style="
                        margin:0;
                        font-weight:bold;
                    ">

                        🎁 你尚有一次免費模擬面試機會

                    </p>

                {% elif pending %}

                    <p style="
                        margin:0;
                        font-weight:bold;
                    ">

                        ⏳ 你的付款證明正在等候審核

                    </p>

                {% else %}

                    <a href="/pay"
                       style="
                           background:white;
                           color:#10665c;
                           padding:13px 24px;
                           border-radius:10px;
                           text-decoration:none;
                           display:inline-block;
                           font-weight:bold;
                       ">

                        🔓 開通無限次練習 HK${{ price }}

                    </a>

                {% endif %}

            </div>

        <div style="
                text-align:center;
                margin-top:15px;
            ">

                <small>

                    ✅ 查看以上示範不會扣除免費試用次數。

                </small>

            </div>

        </div>

    </article>

    {% if not u %}

    <article>

        <h2>🎁 免費試用一次完整模擬面試</h2>

        <p>
            包括限時作答、思考框架、
            追問及參考答案。
        </p>

        <p class="price">
            HK${{ price }}
        </p>

        <p>
            一次付款，無限次重新抽題。
        </p>
    </article>

    <article>
        <h2>登入</h2>

        <form method="post" action="/account">

            {{ token() }}

            <label>
                電郵地址或用戶名稱

                <input
                    type="text"
                    name="name"
                    maxlength="254"
                    autocomplete="username"
                    placeholder="輸入電郵地址或用戶名稱"
                    required>
            </label>

            <label>
                密碼

                <input
                    type="password"
                    name="pwd"
                    maxlength="256"
                    autocomplete="current-password"
                    placeholder="輸入密碼"
                    required>
            </label>

            <button
                type="submit"
                name="op"
                value="login"
                style="width:100%">
                登入
            </button>

        </form>

        <p style="text-align:right">

            <a href="/forgot-password">
                忘記密碼？
            </a>

        </p>
    </article>

    <article id="free-registration">
        <h2>🎁 免費註冊</h2>

        <div class="notice">
            驗證電郵地址後，
            即可免費體驗一次完整模擬面試。
        </div>

        <form method="post" action="/email/request">

            {{ token() }}

            <input
                type="hidden"
                name="purpose"
                value="register">

            <label>
                電郵地址

                <input
                    type="email"
                    name="email"
                    maxlength="254"
                    autocomplete="email"
                    placeholder="example@gmail.com"
                    required>
            </label>

            <button
                type="submit"
                style="width:100%">
                發送電郵驗證碼
            </button>

        </form>

        <p>
            <small>
                系統將發送六位數驗證碼至你的電郵。
                完成驗證後即可設定用戶名稱及密碼。
            </small>
        </p>

       <small>
            電郵地址將用於帳戶驗證、登入及密碼重設，
            並透過第三方電郵服務發送驗證郵件。
        </small>

    </article>

    {% else %}

    <article>
        <h2>歡迎你，{{ u.name }}</h2>
        {% if not admin_access %}

            {% if u.email_verified and u.email %}

                <div class="notice">
                    ✅ 電郵地址已驗證
                    <br>
                    <small>{{ u.email }}</small>
                </div>

            {% else %}

                <div class="notice warning">
                    <b>尚未綁定電郵地址</b>

                    <p>
                        綁定電郵後，你可以使用電郵登入，
                        亦可以在忘記密碼時自行重設。
                    </p>

                    <a href="/link-email" class="btn">
                        📧 立即綁定電郵
                    </a>
                </div>

            {% endif %}

        {% endif %}

        {% if unlocked %}

            <div class="notice">
                ✅ 已開通無限次練習通行證
            </div>

            {% if run %}
                <p>
                    <a href="/practice" class="btn">
                        繼續練習／查看答案
                    </a>
                </p>
            {% endif %}

            <form method="post" action="/start"
                {% if run %}
                onsubmit="return confirm('開始新面試會取代上次練習，確定？')"
                {% endif %}>
                {{ token() }}
                <button>開始新模擬面試</button>
            </form>

        {% elif trial_left %}

            <div class="notice">
                🎁 你尚有一次免費模擬面試機會。
            </div>

            <p>
                開始後將自動計時，
                離開頁面期間亦會繼續計時。
            </p>

            {{ action('/start','▶ 開始免費試用面試') }}

        {% elif trial_run %}

            {% if done %}

                <div class="notice">
                    ✅ 免費模擬面試已完成。
                </div>

                <a class="btn" href="/practice">
                    查看面試回顧及參考答案
                </a>

            {% else %}

                <div class="notice warning">
                    ⏳ 免費面試進行中
                    · 剩餘約 {{ minutes }} 分鐘
                </div>

                <a class="btn" href="/practice">
                    ▶ 繼續免費模擬面試
                </a>

            {% endif %}

        {% else %}

            <div class="notice warning">
                免費試用已使用。
            </div>

        {% endif %}

        {% if not unlocked %}

            <hr>

            {% if pending %}

                <div class="notice">
                    付款證明已提交，等候管理員審核。
                </div>

            {% elif returned %}

                <div class="notice warning">
                    等候付款確認，請稍後重新整理。
                </div>

            {% endif %}

            <h3>升級至無限次練習</h3>

            <p class="price">HK${{ price }}</p>

            <a class="btn" href="/pay">
                購買練習通行證
            </a>

        {% endif %}

        <hr>

        {{ action('/logout','登出') }}

    </article>

    {% endif %}

    <article>
        <h3>練習功能</h3>

        <ul>
            <li>隨機抽取不同面試題目</li>
            <li>每題獨立倒數計時</li>
            <li>思考框架及延伸追問</li>
            <li>文字答案及自願錄音</li>
            <li>完成後查看參考答案</li>
            <li>管理員評分及評語</li>
        </ul>

        <small>
            本平台並非官方教材。
            你主動提交的文字答案及錄音會儲存於伺服器，
            供管理員批改及本人回顧。
        </small>
    </article>

    """,
        u=u,
        run=run,
        unlocked=unlocked,
        trial_left=trial_left,
        trial_run=trial_run,
        done=done,
        minutes=minutes,
        pending=pending,
        returned=request.args.get("returned"),
        price=f"{PRICE / 100:.2f}",
        video=video,
        video_title=setting("demo_title"),
        video_description=setting("demo_description"),
        bank_total=one(
            "SELECT COUNT(*) AS n "
            "FROM questions WHERE enabled=1"
        )["n"]
    )

# ============================================================
# EMAIL VERIFICATION HELPERS
# ============================================================

EMAIL_PURPOSES = {
    "register": "註冊帳戶",
    "reset": "重設密碼",
    "link": "綁定電郵地址",
}


def normalize_email(raw):
    try:
        result = validate_email(
            (raw or "").strip(),
            check_deliverability=False,
            allow_smtputf8=False
        )

        return result.normalized.casefold()

    except EmailNotValidError:
        abort(400, "請輸入有效的電郵地址。")


def find_email_user(email):
    return one(
        """
        SELECT *
        FROM users
        WHERE email=? COLLATE NOCASE
        AND email_verified=1
        """,
        (email,)
    )


def verification_hash(challenge_id, purpose, email, code):
    message = encode([
        challenge_id,
        purpose,
        email,
        code
    ]).encode("utf-8")

    return hmac.new(
        APP_SECRET.encode("utf-8"),
        message,
        hashlib.sha256
    ).hexdigest()


# ============================================================
# GMAIL API EMAIL SENDING SERVICE
# ============================================================

class GmailServiceError(Exception):

    def __init__(self, reason):

        self.reason = reason

        super().__init__(reason)


# ============================================================
# GOOGLE AUTHENTICATION ERROR DIAGNOSTICS
# ============================================================

def gmail_auth_reason(error):

    allowed_reasons = {

        "invalid_client",
        "invalid_grant",
        "invalid_scope",
        "invalid_request",
        "unauthorized_client",
        "access_denied",
        "deleted_client",
        "temporarily_unavailable",
        "server_error",

    }

    for item in getattr(error, "args", ()):

        if isinstance(item, dict):

            reason = item.get("error")

            if (
                isinstance(reason, str)
                and reason in allowed_reasons
            ):

                return reason

        elif isinstance(item, str):

            reason = item.split(
                ":",
                1
            )[0].strip()

            if reason in allowed_reasons:

                return reason

    return "authentication_failed"


# ============================================================
# GMAIL API HTTP ERROR DIAGNOSTICS
# ============================================================

def gmail_http_reason(response):

    allowed_reasons = {

        "authError",
        "forbidden",
        "insufficientPermissions",
        "accessNotConfigured",
        "domainPolicy",
        "dailyLimitExceeded",
        "userRateLimitExceeded",
        "rateLimitExceeded",
        "backendError",
        "invalidArgument",
        "badRequest",
        "failedPrecondition",
        "quotaExceeded",
        "PERMISSION_DENIED",
        "UNAUTHENTICATED",
        "RESOURCE_EXHAUSTED",
        "INVALID_ARGUMENT",
        "SERVICE_DISABLED",
        "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
        "UNAVAILABLE",

    }

    try:

        data = response.json()

        if not isinstance(data, dict):

            return "unknown"

        error_info = data.get(
            "error",
            {}
        )

        if not isinstance(error_info, dict):

            return "unknown"

        for key in ("errors", "details"):

            items = error_info.get(
                key,
                []
            )

            if not isinstance(items, list):

                continue

            for item in items:

                if not isinstance(item, dict):

                    continue

                reason = item.get("reason")

                if (
                    isinstance(reason, str)
                    and reason in allowed_reasons
                ):

                    return reason

        status = error_info.get("status")

        if (
            isinstance(status, str)
            and status in allowed_reasons
        ):

            return status

    except (
        ValueError,
        TypeError,
        AttributeError
    ):

        pass

    return "unknown"


# ============================================================
# SEND EMAIL THROUGH GMAIL API
# ============================================================

def send_gmail_message(
    recipient,
    subject,
    text_content,
    html_content
):

    if not EMAIL_ENABLED:

        app.logger.error(
            "[GMAIL ERROR] Configuration incomplete."
        )

        raise GmailServiceError(
            "configuration_missing"
        )

    try:

        # Validate recipient email address.

        recipient = validate_email(
            recipient,
            check_deliverability=False,
            allow_smtputf8=False
        ).normalized

        # Create Google OAuth credentials.

        credentials = Credentials(

            token=None,

            refresh_token=GOOGLE_REFRESH_TOKEN,

            token_uri=GMAIL_TOKEN_URI,

            client_id=GOOGLE_CLIENT_ID,

            client_secret=GOOGLE_CLIENT_SECRET,

            scopes=GMAIL_SCOPES,

        )

        # Create the email.

        message = EmailMessage(
            policy=SMTP
        )

        message["From"] = formataddr(
            (
                GMAIL_DISPLAY_NAME,
                GMAIL_SENDER
            )
        )

        message["To"] = recipient

        message["Subject"] = subject

        # Plain text email.

        message.set_content(
            text_content,
            charset="utf-8"
        )

        # HTML email.

        message.add_alternative(
            html_content,
            subtype="html",
            charset="utf-8"
        )

        # Encode the email for Gmail API.

        encoded_message = base64.urlsafe_b64encode(
            message.as_bytes()
        ).decode("ascii")

        # Automatically authenticate and send.

        with AuthorizedSession(
            credentials
        ) as client:

            response = client.post(

                GMAIL_SEND_ENDPOINT,

                json={
                    "raw": encoded_message
                },

                timeout=GMAIL_TIMEOUT,

            )

            if not response.ok:

                reason = gmail_http_reason(
                    response
                )

                app.logger.error(
                    "[GMAIL API ERROR] HTTP=%s Reason=%s",
                    response.status_code,
                    reason
                )

                raise GmailServiceError(
                    f"http_{response.status_code}_{reason}"
                )

            try:

                result = response.json()

            except ValueError:

                raise GmailServiceError(
                    "invalid_gmail_response"
                ) from None

            if (
                not isinstance(result, dict)
                or not result.get("id")
            ):

                raise GmailServiceError(
                    "submission_not_confirmed"
                )

        print(
            "[GMAIL SUCCESS] Gmail accepted the email.",
            flush=True
        )

        return True

    except GmailServiceError:

        raise

    except RefreshError as error:

        reason = gmail_auth_reason(
            error
        )

        app.logger.error(
            "[GMAIL AUTH ERROR] Reason=%s",
            reason
        )

        raise GmailServiceError(
            reason
        ) from None

    except requests.exceptions.Timeout:

        app.logger.error(
            "[GMAIL ERROR] Request timed out."
        )

        raise GmailServiceError(
            "timeout"
        ) from None

    except requests.exceptions.ConnectionError:

        app.logger.error(
            "[GMAIL ERROR] Connection failed."
        )

        raise GmailServiceError(
            "connection_failed"
        ) from None

    except TransportError:

        app.logger.error(
            "[GMAIL ERROR] Google transport failure."
        )

        raise GmailServiceError(
            "transport_error"
        ) from None

    except EmailNotValidError:

        app.logger.error(
            "[GMAIL ERROR] Invalid recipient format."
        )

        raise GmailServiceError(
            "invalid_recipient"
        ) from None

    except Exception as error:

        app.logger.error(
            "[GMAIL ERROR] Unexpected error type=%s",
            type(error).__name__
        )

        raise GmailServiceError(
            "unexpected_error"
        ) from None

# ============================================================
# AUTOMATIC ADMIN PAYMENT EMAIL NOTIFICATION
# ============================================================

def send_admin_payment_email(
    uid,
    username,
    customer_email,
    amount,
    payment_method,
    reference,
    notification_type="completed",
    notification_time=None
):

    if not PAYMENT_EMAIL_ENABLED:
        return False

    if not EMAIL_ENABLED or not ADMIN_EMAIL:

        app.logger.error(
            "[PAYMENT EMAIL] Gmail or admin email "
            "is not configured."
        )

        return False

    if notification_type not in (
        "completed",
        "pending"
    ):

        raise ValueError(
            "Invalid payment notification type."
        )

    if notification_time is None:

        notification_time = datetime.now(HK).strftime(
            "%Y-%m-%d %H:%M:%S"
        )

    formatted_amount = f"HK${amount / 100:,.2f}"

    customer_email = (
        customer_email or "未綁定電郵地址"
    )

    # ========================================================
    # PAYMENT STATUS
    # ========================================================

    if notification_type == "pending":

        subject = (
            "【CI 面試練習室】"
            "🔔 新付款證明待審核 "
            f"{formatted_amount}"
        )

        heading = "🔔 新付款證明待審核"

        status = "等候管理員審核"

        description = (
            "有用戶提交了轉數快付款證明，"
            "請登入管理介面核實實際收款。"
        )

        status_color = "#9a6700"

        status_background = "#fff3d9"

        button_text = "立即審核付款證明"

        dashboard_url = (
            BASE + "/admin/payments"
        )

        reference_label = "付款證明編號"

        amount_label = "應付金額"

        reminder = (
            "付款證明並不代表已成功收款。"
            "請先核實銀行交易紀錄才批准付款。"
        )

    else:

        subject = (
            "【CI 面試練習室】"
            "✅ 新付款成功 "
            f"{formatted_amount}"
        )

        heading = "✅ 新付款成功"

        status = "付款已確認"

        description = (
            "用戶付款已確認，"
            "無限次模擬面試練習通行證已開通。"
        )

        status_color = "#10665c"

        status_background = "#e3f5ec"

        button_text = "查看管理員控制台"

        dashboard_url = BASE + "/admin"

        reference_label = "訂單編號"

        amount_label = "付款金額"

        reminder = (
            "此訂單已完成付款確認。"
            "你可以登入管理員控制台查看訂單紀錄。"
        )

    # Clearly identify Stripe test payments.

    if payment_method.startswith("Stripe") and not LIVE:

        subject = "[測試付款] " + subject

        heading = "🧪 測試付款成功"

        status = "Stripe 測試模式"

        description = (
            "此為 Stripe 測試付款，"
            "並沒有實際收取款項。"
        )

        reminder = (
            "此通知只供測試用途，"
            "不應計入實際營業收入。"
        )

    # ========================================================
    # PLAIN TEXT EMAIL
    # ========================================================

    text_content = (
        "CI 面試練習室\n"
        "================================\n\n"

        f"{heading}\n\n"

        "管理員你好！\n\n"

        f"{description}\n\n"

        f"用戶名稱：{username}\n"

        f"用戶 ID：{uid}\n"

        f"註冊電郵：{customer_email}\n"

        f"{amount_label}：{formatted_amount}\n"

        f"付款方式：{payment_method}\n"

        f"付款狀態：{status}\n"

        f"{reference_label}：{reference}\n"

        f"通知時間：{notification_time}（香港時間）\n\n"

        "產品：無限次模擬面試練習通行證\n\n"

        f"{reminder}\n\n"

        f"管理介面：{dashboard_url}\n\n"

        "================================\n"

        "CI 面試練習室\n"

        "此電郵由系統自動發送。"
    )

    # ========================================================
    # ESCAPE DYNAMIC HTML VALUES
    # ========================================================

    safe_username = escape(str(username))

    safe_uid = escape(str(uid))

    safe_email = escape(str(customer_email))

    safe_reference = escape(str(reference))

    safe_method = escape(str(payment_method))

    safe_time = escape(str(notification_time))

    safe_url = escape(
        dashboard_url,
        quote=True
    )

    # ========================================================
    # PROFESSIONAL HTML PAYMENT EMAIL
    # ========================================================

    html_content = f"""
    <!doctype html>

    <html lang="zh-HK">

    <body style="
        margin:0;
        padding:20px;
        background:#f2f7f5;
        font-family:Arial,sans-serif;
        color:#193f3b;
    ">

        <div style="
            max-width:600px;
            margin:auto;
            background:white;
            border:1px solid #d5e4df;
            border-radius:18px;
            overflow:hidden;
        ">

            <div style="
                background:#103f3b;
                padding:28px;
                text-align:center;
                color:white;
            ">

                <h1 style="
                    margin:0;
                    font-size:26px;
                ">
                    CI 面試練習室
                </h1>

                <p style="
                    margin:8px 0 0;
                    color:#d9eee9;
                    font-size:15px;
                ">
                    管理員付款通知系統
                </p>

            </div>

            <div style="
                padding:25px;
                line-height:1.8;
            ">

                <div style="
                    background:{status_background};
                    color:{status_color};
                    border-radius:14px;
                    padding:22px;
                    text-align:center;
                ">

                    <h2 style="
                        margin:0 0 10px;
                        font-size:23px;
                    ">
                        {heading}
                    </h2>

                    <div style="
                        font-size:14px;
                        margin-bottom:4px;
                    ">
                        {amount_label}
                    </div>

                    <div style="
                        font-size:36px;
                        font-weight:bold;
                    ">
                        {formatted_amount}
                    </div>

                    <div style="
                        font-size:15px;
                        margin-top:8px;
                        font-weight:bold;
                    ">
                        {status}
                    </div>

                </div>

                <p>管理員你好！</p>

                <p>{description}</p>

                <h3 style="
                    color:#10665c;
                    margin-top:25px;
                ">
                    📋 訂單資料
                </h3>

                <table style="
                    width:100%;
                    border-collapse:collapse;
                    font-size:15px;
                ">

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                            width:32%;
                        ">
                            用戶名稱
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                            overflow-wrap:anywhere;
                        ">
                            <b>{safe_username}</b>
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            用戶 ID
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            {safe_uid}
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            註冊電郵
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                            word-break:break-all;
                        ">
                            {safe_email}
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            購買產品
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            無限次模擬面試練習通行證
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            {amount_label}
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                            color:#10665c;
                            font-weight:bold;
                        ">
                            {formatted_amount}
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            付款方式
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            {safe_method}
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            付款狀態
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                            color:{status_color};
                            font-weight:bold;
                        ">
                            {status}
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            {reference_label}
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                            word-break:break-all;
                            font-size:13px;
                        ">
                            {safe_reference}
                        </td>
                    </tr>

                    <tr>
                        <td style="
                            background:#edf7f3;
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            通知時間
                        </td>

                        <td style="
                            padding:12px;
                            border:1px solid #d5e4df;
                        ">
                            {safe_time}
                            <br>
                            <small>香港時間（UTC+8）</small>
                        </td>
                    </tr>

                </table>

                <div style="
                    margin-top:22px;
                    padding:15px;
                    background:{status_background};
                    color:{status_color};
                    border-radius:10px;
                    font-size:14px;
                ">

                    {reminder}

                </div>

                <div style="
                    text-align:center;
                    margin:30px 0;
                ">

                    <a href="{safe_url}"
                       style="
                           background:#10665c;
                           color:white;
                           padding:15px 25px;
                           text-decoration:none;
                           border-radius:10px;
                           display:inline-block;
                           font-size:16px;
                           font-weight:bold;
                       ">

                        {button_text} →

                    </a>

                </div>

                <hr style="
                    border:0;
                    border-top:1px solid #d5e4df;
                    margin:25px 0;
                ">

                <div style="
                    text-align:center;
                    color:#617873;
                    font-size:13px;
                    line-height:1.8;
                ">

                    CI 面試練習室

                    <br>

                    管理員自動付款通知

                    <br>

                    此電郵由系統自動發送

                    <br>

                    請妥善保管用戶及付款資料

                </div>

            </div>

        </div>

    </body>

    </html>
    """

    # ========================================================
    # SEND USING EXISTING GMAIL API
    # ========================================================

    return send_gmail_message(

        recipient=ADMIN_EMAIL,

        subject=subject,

        text_content=text_content,

        html_content=html_content

    )


# ============================================================
# BACKGROUND PAYMENT EMAIL WORKER
# ============================================================

def payment_email_worker(payload):

    try:

        sent = send_admin_payment_email(
            **payload
        )

        if sent:

            app.logger.info(
                "[PAYMENT EMAIL SUCCESS] "
                "UID=%s Type=%s",
                payload["uid"],
                payload["notification_type"]
            )

            print(
                "[PAYMENT EMAIL SUCCESS] "
                "Gmail accepted admin notification.",
                flush=True
            )

        else:

            app.logger.warning(
                "[PAYMENT EMAIL] Notification not sent."
            )

    except GmailServiceError as error:

        app.logger.error(
            "[PAYMENT EMAIL FAILED] "
            "UID=%s Reason=%s",
            payload["uid"],
            error.reason
        )

    except Exception as error:

        app.logger.error(
            "[PAYMENT EMAIL FAILED] "
            "UID=%s Error=%s",
            payload["uid"],
            type(error).__name__
        )


# ============================================================
# QUEUE ADMIN PAYMENT NOTIFICATION
# ============================================================

def notify_admin_payment(
    uid,
    amount,
    payment_method,
    reference,
    notification_type="completed"
):

    if not PAYMENT_EMAIL_ENABLED:
        return False

    if (
        notification_type == "pending"
        and not FPS_UPLOAD_EMAIL_ENABLED
    ):
        return False

    if not EMAIL_ENABLED or not ADMIN_EMAIL:

        app.logger.error(
            "[PAYMENT EMAIL] Email configuration missing."
        )

        return False

    try:

        # Read database information within the Flask request.
        # Do not share SQLite connections with background threads.

        customer = one(
            """
            SELECT
                id,
                name,
                email,
                email_verified
            FROM users
            WHERE id=?
            """,
            (uid,)
        )

        if not customer:

            app.logger.error(
                "[PAYMENT EMAIL] Customer not found. UID=%s",
                uid
            )

            return False

        customer_email = (

            customer["email"]

            if customer["email_verified"]
            and customer["email"]

            else "未綁定電郵地址"

        )

        payload = {

            "uid": customer["id"],

            "username": customer["name"],

            "customer_email": customer_email,

            "amount": int(amount),

            "payment_method": payment_method,

            "reference": str(reference),

            "notification_type": notification_type,

            "notification_time": datetime.now(HK).strftime(
                "%Y-%m-%d %H:%M:%S"
            )

        }

        PAYMENT_EMAIL_EXECUTOR.submit(
            payment_email_worker,
            payload
        )

        print(
            f"[PAYMENT EMAIL] Notification queued. "
            f"UID={uid} Type={notification_type}",
            flush=True
        )

        return True

    except Exception as error:

        app.logger.error(
            "[PAYMENT EMAIL QUEUE FAILED] "
            "UID=%s Error=%s",
            uid,
            type(error).__name__
        )

        # Email failure must not invalidate a payment.

        return False

# ============================================================
# AUTOMATIC SIX-DIGIT VERIFICATION EMAIL
# ============================================================

def send_verification_email(
    email,
    code,
    purpose
):

    if purpose not in EMAIL_PURPOSES:

        raise ValueError(
            "Invalid verification purpose."
        )

    if not re.fullmatch(
        r"[0-9]{6}",
        code
    ):

        raise ValueError(
            "Invalid verification code."
        )

    purpose_label = EMAIL_PURPOSES[purpose]

    expiry_minutes = EMAIL_CODE_EXPIRY // 60

    subject = (
        f"【CI 面試練習室】"
        f"{purpose_label}驗證碼"
    )

    # ========================================================
    # PLAIN TEXT EMAIL
    # ========================================================

    text_content = (
        "你好！\n\n"
        "多謝使用 CI 面試練習室。\n\n"
        f"你正在進行：{purpose_label}\n\n"
        f"你的六位數驗證碼為：{code}\n\n"
        f"驗證碼有效時間為{expiry_minutes}分鐘。\n\n"
        "請返回網站並輸入以上驗證碼。\n\n"
        "請勿向任何人提供此驗證碼。\n\n"
        "如果你沒有提出此要求，"
        "請忽略此電郵。\n\n"
        "CI 面試練習室\n"
        "海關督察模擬面試平台"
    )

    # ========================================================
    # PROFESSIONAL HTML EMAIL
    # ========================================================

    html_content = f"""
    <!doctype html>

    <html lang="zh-HK">

    <body style="
        margin:0;
        padding:24px;
        background:#f2f7f5;
        font-family:Arial,sans-serif;
    ">

    <div style="
        max-width:560px;
        margin:auto;
        background:white;
        border-radius:18px;
        overflow:hidden;
        border:1px solid #d5e4df;
    ">

        <div style="
            background:#103f3b;
            color:white;
            padding:28px;
            text-align:center;
        ">

            <h1 style="
                margin:0;
                font-size:25px;
            ">

                CI 面試練習室

            </h1>

            <p style="
                margin:8px 0 0;
                color:#d9eee9;
            ">

                海關督察模擬面試平台

            </p>

        </div>

        <div style="
            padding:28px;
            color:#193f3b;
            line-height:1.8;
        ">

            <h2 style="color:#10665c">

                {purpose_label}

            </h2>

            <p>你好！</p>

            <p>
                多謝使用 CI 面試練習室。
            </p>

            <p>
                請返回網站並輸入以下六位數驗證碼：
            </p>

            <div style="
                background:#e8f3ef;
                color:#10665c;
                border-radius:14px;
                padding:25px 10px;
                text-align:center;
                font-size:35px;
                font-weight:bold;
                letter-spacing:7px;
            ">

                {code}

            </div>

            <p style="
                text-align:center;
                color:#10665c;
                font-weight:bold;
            ">

                驗證碼將於{expiry_minutes}分鐘後失效

            </p>

            <div style="
                padding:15px;
                background:#fff5df;
                border-radius:10px;
                color:#755515;
                font-size:14px;
            ">

                <b>安全提示</b>

                <br><br>

                請勿向任何人提供此驗證碼，
                包括自稱平台職員的人士。

                <br><br>

                如果你沒有提出此要求，
                請忽略此電郵。

            </div>

            <hr style="
                margin:25px 0;
                border:0;
                border-top:1px solid #d5e4df;
            ">

            <p style="
                color:#617873;
                font-size:13px;
                text-align:center;
            ">

                CI 面試練習室

                <br>

                此電郵由系統自動發送

                <br>

                請勿直接回覆此電郵

                <br>

                本平台並非香港海關官方教材

            </p>

        </div>

    </div>

    </body>

    </html>
    """

    return send_gmail_message(

        recipient=email,

        subject=subject,

        text_content=text_content,

        html_content=html_content,

    )


# ============================================================
# CREATE EMAIL VERIFICATION REQUEST
# ============================================================

def create_email_challenge(
    email,
    purpose,
    link_uid=None
):

    if purpose not in EMAIL_PURPOSES:

        abort(
            400,
            "驗證類型不正確。"
        )

    if not EMAIL_ENABLED:

        abort(
            503,
            "電郵服務暫時未能使用，請稍後再試。"
        )

    now = time.time()

    challenge_id = secrets.token_urlsafe(32)

    code = f"{secrets.randbelow(1000000):06d}"

    digest = verification_hash(
        challenge_id,
        purpose,
        email,
        code
    )

    eligible = False

    uid = None

    conn = db()

    # ========================================================
    # VALIDATE REQUEST AND CHECK RATE LIMITS
    # ========================================================

    with conn:

        conn.execute(
            "BEGIN IMMEDIATE"
        )

        conn.execute(
            """
            DELETE FROM email_requests
            WHERE created < ?
            """,
            (now - 86400,)
        )

        conn.execute(
            """
            DELETE FROM email_codes
            WHERE expires < ?
            """,
            (now - 86400,)
        )

        recent = one(
            """
            SELECT
                COUNT(*) AS n,
                MAX(created) AS latest
            FROM email_requests
            WHERE email=?
            AND created>?
            """,
            (
                email,
                now - 3600
            )
        )

        global_count = one(
            """
            SELECT COUNT(*) AS n
            FROM email_requests
            WHERE created>?
            """,
            (now - 3600,)
        )["n"]

        # Check request cooldown.

        if (
            recent["latest"] is not None
            and now - recent["latest"]
            < EMAIL_CODE_COOLDOWN
        ):

            remaining = math.ceil(

                EMAIL_CODE_COOLDOWN
                - (now - recent["latest"])

            )

            abort(
                429,
                f"請等待{remaining}秒後再次要求驗證碼。"
            )

        # Check individual hourly limit.

        if recent["n"] >= EMAIL_HOURLY_LIMIT:

            abort(
                429,
                "驗證碼要求次數過多，請稍後再試。"
            )

        # Check website hourly limit.

        if global_count >= EMAIL_GLOBAL_HOURLY_LIMIT:

            abort(
                429,
                "電郵服務繁忙，請稍後再試。"
            )

        # Record request.

        conn.execute(
            """
            INSERT INTO email_requests(
                email,
                created
            )
            VALUES (?,?)
            """,
            (
                email,
                now
            )
        )

        existing = find_email_user(
            email
        )

        # ====================================================
        # NEW USER REGISTRATION
        # ====================================================

        if purpose == "register":

            eligible = existing is None

        # ====================================================
        # FORGOTTEN PASSWORD
        # ====================================================

        elif purpose == "reset":

            if (
                existing
                and not is_admin(existing)
            ):

                uid = existing["id"]

                eligible = True

        # ====================================================
        # LINK EXISTING ACCOUNT EMAIL
        # ====================================================

        elif purpose == "link":

            current = require_user()

            if (
                current["id"] == link_uid
                and not current["email"]
                and not is_admin(current)
                and existing is None
            ):

                uid = current["id"]

                eligible = True

        # ====================================================
        # CREATE INACTIVE VERIFICATION RECORD
        # ====================================================

        if eligible:

            conn.execute(
                """
                INSERT INTO email_codes(
                    id,
                    email,
                    purpose,
                    uid,
                    code_hash,
                    created,
                    expires,
                    attempts,
                    used
                )
                VALUES (?,?,?,?,?,?,?,0,1)
                """,
                (
                    challenge_id,
                    email,
                    purpose,
                    uid,
                    digest,
                    now,
                    now + EMAIL_CODE_EXPIRY
                )
            )

    # ========================================================
    # SEND AUTOMATIC VERIFICATION EMAIL
    # ========================================================

    # Email is sent outside the database transaction.

    if eligible:

        print(
            f"[EMAIL] Automatic email requested. "
            f"Purpose={purpose}",
            flush=True
        )

        try:

            sent = send_verification_email(
                email,
                code,
                purpose
            )

            if not sent:

                raise GmailServiceError(
                    "submission_not_confirmed"
                )

        except Exception as error:

            reason = (
                error.reason
                if isinstance(
                    error,
                    GmailServiceError
                )
                else type(error).__name__
            )

            app.logger.error(
                "[EMAIL FAILED] Purpose=%s Reason=%s",
                purpose,
                reason
            )

            # Preserve a previously delivered verification
            # code belonging to the same browser, email,
            # operation and account, if still valid.

            previous_id = session.get(
                "email_challenge"
            )

            if previous_id:

                previous = one(
                    """
                    SELECT id
                    FROM email_codes
                    WHERE id=?
                    AND email=?
                    AND purpose=?
                    AND uid IS ?
                    AND used=0
                    AND expires>?
                    AND attempts<?
                    """,
                    (
                        previous_id,
                        email,
                        purpose,
                        uid,
                        time.time(),
                        EMAIL_MAX_ATTEMPTS
                    )
                )

                if previous:

                    challenge_id = previous["id"]

        else:

            # Activate only after Gmail accepts submission.

            with conn:

                conn.execute(
                    "BEGIN IMMEDIATE"
                )

                newer = one(
                    """
                    SELECT 1
                    FROM email_codes
                    WHERE email=?
                    AND purpose=?
                    AND created>?
                    LIMIT 1
                    """,
                    (
                        email,
                        purpose,
                        now
                    )
                )

                if not newer:

                    # Invalidate previously active codes.

                    conn.execute(
                        """
                        UPDATE email_codes
                        SET used=1
                        WHERE email=?
                        AND purpose=?
                        AND used=0
                        """,
                        (
                            email,
                            purpose
                        )
                    )

                    # Activate the new code.

                    conn.execute(
                        """
                        UPDATE email_codes
                        SET used=0
                        WHERE id=?
                        AND expires>?
                        """,
                        (
                            challenge_id,
                            time.time()
                        )
                    )

            print(
                f"[EMAIL SUCCESS] Gmail accepted "
                f"verification email. Purpose={purpose}",
                flush=True
            )

    else:

        print(
            f"[EMAIL SKIPPED] Request not eligible. "
            f"Purpose={purpose}",
            flush=True
        )

    # Never store the six-digit code in the browser.

    session["email_challenge"] = challenge_id

    session["email_purpose"] = purpose

    return challenge_id


# ============================================================
# REQUEST REGISTRATION / RESET / LINK CODE
# ============================================================

@app.post("/email/request")
def request_email_code():

    purpose = request.form.get(
        "purpose",
        ""
    ).strip()

    if purpose not in EMAIL_PURPOSES:

        abort(
            400,
            "操作不正確。"
        )

    email = normalize_email(
        request.form.get(
            "email",
            ""
        )
    )

    link_uid = None

    # ========================================================
    # EXISTING USER EMAIL LINKING
    # ========================================================

    if purpose == "link":

        current = require_user()

        if is_admin(current):

            abort(
                403,
                "管理員帳戶請使用獨立管理設定。"
            )

        if current["email"]:

            abort(
                400,
                "此帳戶已綁定電郵。"
            )

        password = request.form.get(
            "current_password",
            ""
        )

        if not check_password_hash(
            current["pwd"],
            password
        ):

            abort(
                400,
                "目前密碼不正確。"
            )

        link_uid = current["id"]

    elif user():

        abort(
            400,
            "請先登出目前帳戶。"
        )

    # ========================================================
    # AUTOMATIC EMAIL REQUEST
    # ========================================================

    create_email_challenge(
        email,
        purpose,
        link_uid
    )

    # Keep the public message generic to protect account
    # privacy, even when an account is not eligible.

    flash(
        "如電郵地址符合要求，系統會自動發送六位數驗證碼。"
        "請檢查收件箱及垃圾郵件。"
        "如未收到，請等待60秒後再試。"
    )

    return redirect(
        "/email/verify",
        303
    )
# ============================================================
# FORGOT PASSWORD PAGE
# ============================================================

@app.get("/forgot-password")
def forgot_password():
    if user():
        return redirect("/", 303)

    return page("""
    <article>
        <h1>忘記密碼？</h1>

        <p>
            請輸入註冊時使用的電郵地址，
            系統將向符合資格的帳戶發送驗證碼。
        </p>

        <form method="post" action="/email/request">

            {{ token() }}

            <input type="hidden"
                name="purpose"
                value="reset">

            <label>
                已註冊的電郵地址

                <input type="email"
                    name="email"
                    autocomplete="email"
                    maxlength="254"
                    placeholder="example@gmail.com"
                    required>
            </label>

            <button type="submit">
                發送驗證碼
            </button>
        </form>

        <p>
            <a href="/">← 返回登入頁面</a>
        </p>

        <small>
            驗證碼有效時間為10分鐘。
            未綁定電郵的舊帳戶請聯絡管理員。
        </small>
    </article>
    """)


# ============================================================
# VERIFY EMAIL PAGE
# ============================================================

@app.get("/email/verify")
def email_verify():
    purpose = session.get("email_purpose")

    challenge_id = session.get("email_challenge")

    if (
        not challenge_id
        or purpose not in EMAIL_PURPOSES
    ):
        return redirect("/", 303)

    if purpose == "link":
        require_user()

    return page("""
    <article>

        <h1>📧 電郵驗證</h1>

        <h3>{{ purpose_label }}</h3>

        <p>
            請查看電郵信箱，
            並輸入收到的六位數驗證碼。
        </p>

        <div class="notice">
            驗證碼有效時間為10分鐘。
        </div>

        <form method="post"
              action="/email/confirm">

            {{ token() }}

            <label>
                六位數驗證碼

                <input type="text"
                    name="code"
                    inputmode="numeric"
                    autocomplete="one-time-code"
                    pattern="[0-9]{6}"
                    maxlength="6"
                    placeholder="000000"
                    style="
                        font-size:28px;
                        letter-spacing:8px;
                        text-align:center;
                    "
                    required>
            </label>

            {% if purpose == 'register' %}

                <label>
                    用戶名稱

                    <input name="name"
                        minlength="3"
                        maxlength="40"
                        autocomplete="username"
                        required>
                </label>

            {% endif %}

      {% if purpose in ['register','reset'] %}

                <label>

                    {{ '設定密碼' if purpose=='register'
                       else '新密碼' }}

                    <input type="password"
                        name="pwd"
                        minlength="8"
                        maxlength="256"
                        autocomplete="new-password"
                        placeholder="請輸入至少8個字元的密碼"
                        required>

                </label>

                <label>

                    確認密碼

                    <input type="password"
                        name="pwd2"
                        minlength="8"
                        maxlength="256"
                        autocomplete="new-password"
                        placeholder="請再次輸入密碼"
                        required>

                </label>

                <div class="notice"
                     style="
                         font-size:14px;
                         padding:12px 15px;
                         margin:12px 0;
                     ">

                    🔒 <strong>密碼要求</strong>

                    <br>

                    • 密碼至少需要8個字元。

                    <br>

                    • 建議使用英文字母、數字及特殊符號組合。

                    <br>

                    • 兩次輸入的密碼必須一致。

                </div>

            {% endif %}
            <p>
                <button type="submit">
                    {% if purpose=='register' %}
                        驗證並建立帳戶
                    {% elif purpose=='reset' %}
                        驗證並重設密碼
                    {% else %}
                        確認綁定電郵
                    {% endif %}
                </button>
            </p>
        </form>

        <hr>

        <p>沒有收到驗證碼？</p>

        <small>
            請檢查垃圾郵件，
            或等待60秒後重新申請。
        </small>

        {% if purpose=='reset' %}
            <p>
                <a href="/forgot-password">
                    重新申請驗證碼
                </a>
            </p>
        {% elif purpose=='link' %}
            <p>
                <a href="/link-email">
                    重新綁定電郵
                </a>
            </p>
        {% else %}
            <p>
                <a href="/">
                    返回首頁重新申請
                </a>
            </p>
        {% endif %}

    </article>
    """,
        purpose=purpose,
        purpose_label=EMAIL_PURPOSES[purpose]
    )


# ============================================================
# CONFIRM VERIFICATION CODE
# ============================================================

@app.post("/email/confirm")
def confirm_email():
    challenge_id = session.get(
        "email_challenge"
    )

    purpose = session.get(
        "email_purpose"
    )

    if (
        not challenge_id
        or purpose not in EMAIL_PURPOSES
    ):
        abort(400, "驗證要求已失效，請重新申請。")

    code = request.form.get(
        "code", ""
    ).strip()

    if not re.fullmatch(r"[0-9]{6}", code):
        abort(400, "請輸入六位數驗證碼。")

    password = ""
    name = ""

    if purpose in ("register", "reset"):
        password = request.form.get("pwd", "")

        confirm = request.form.get("pwd2", "")

        if not 8 <= len(password) <= 256:
            abort(400, "密碼須為8至256個字元。")

        if password != confirm:
            abort(400, "兩次輸入的密碼不一致。")

    if purpose == "register":
        name = request.form.get(
            "name", ""
        ).strip().casefold()

        if not re.fullmatch(r"[\w.-]{3,40}", name):
            abort(400, "用戶名稱須為3至40個字元。")

        if name == ADMIN_USER:
            abort(409, "此用戶名稱未能使用。")

    if purpose == "link":
        current = require_user()

        if is_admin(current):
            abort(403)

    elif user():
        abort(400, "請先登出目前帳戶。")

    now = time.time()

    success = False
    created_uid = None

    conn = db()

    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")

            row = one(
                """
                SELECT * FROM email_codes
                WHERE id=?
                AND purpose=?
                """,
                (challenge_id, purpose)
            )

            valid_record = bool(
                row
                and not row["used"]
                and row["expires"] > now
                and row["attempts"] < EMAIL_MAX_ATTEMPTS
            )

            if valid_record:
                expected_hash = verification_hash(
                    challenge_id,
                    purpose,
                    row["email"],
                    code
                )

                correct = hmac.compare_digest(
                    row["code_hash"],
                    expected_hash
                )

                if not correct:
                    conn.execute(
                        """
                        UPDATE email_codes
                        SET attempts=attempts+1,
                            used=CASE
                                WHEN attempts+1 >= ?
                                THEN 1
                                ELSE used
                            END
                        WHERE id=?
                        """,
                        (
                            EMAIL_MAX_ATTEMPTS,
                            challenge_id
                        )
                    )

                else:
                    email = row["email"]

                    if purpose == "register":
                        if (
                            find_email_user(email)
                            or one(
                                """
                                SELECT 1 FROM users
                                WHERE name=?
                                """,
                                (name,)
                            )
                        ):
                            abort(
                                409,
                                "此電郵或用戶名稱未能使用。"
                            )

                        result = conn.execute(
                            """
                            INSERT INTO users(
                                name,pwd,email,
                                email_verified,
                                trial_used,
                                auth_version
                            )
                            VALUES (?,?,?,1,0,0)
                            """,
                            (
                                name,
                                generate_password_hash(password),
                                email
                            )
                        )

                        created_uid = result.lastrowid

                        success = True

                    elif purpose == "reset":
                        account = one(
                            """
                            SELECT * FROM users
                            WHERE id=?
                            AND email=? COLLATE NOCASE
                            AND email_verified=1
                            """,
                            (row["uid"], email)
                        )

                        if account and not is_admin(account):
                            conn.execute(
                                """
                                UPDATE users
                                SET pwd=?,
                                    auth_version=auth_version+1
                                WHERE id=?
                                """,
                                (
                                    generate_password_hash(password),
                                    account["id"]
                                )
                            )

                            success = True

                    elif purpose == "link":
                        if current["id"] != row["uid"]:
                            abort(403, "帳戶不正確。")

                        result = conn.execute(
                            """
                            UPDATE users
                            SET email=?,
                                email_verified=1
                            WHERE id=?
                            AND (email IS NULL OR email='')
                            """,
                            (email, current["id"])
                        )

                        success = result.rowcount == 1

                    if success:
                        # Invalidate all pending codes for
                        # this email after successful verification.
                        conn.execute(
                            """
                            UPDATE email_codes
                            SET used=1
                            WHERE email=?
                            """,
                            (email,)
                        )

    except sqlite3.IntegrityError:
        abort(
            409,
            "此電郵或用戶名稱已被使用。"
        )

    # Handle incorrect codes outside the transaction
    # so the failed attempt is saved.
    if not success:
        flash(
            "驗證碼不正確、已過期或嘗試次數過多。"
            "請檢查後再試或重新申請。"
        )

        return redirect("/email/verify", 303)

    session.pop("email_challenge", None)
    session.pop("email_purpose", None)

    if purpose == "register":
        account = one(
            "SELECT * FROM users WHERE id=?",
            (created_uid,)
        )

        login_user(account)

        flash(
            "電郵驗證成功！"
            "帳戶已建立，你可以開始免費模擬面試。"
        )

    elif purpose == "reset":
        session.clear()

        flash(
            "密碼已成功重設，請使用新密碼登入。"
        )

    elif purpose == "link":
        flash("電郵地址已成功綁定。")

    return redirect("/", 303)


# ============================================================
# EXISTING USERS - LINK EMAIL
# ============================================================

@app.get("/link-email")
def link_email():
    current = require_user()

    if is_admin(current):
        abort(
            403,
            "管理員帳戶不使用公開電郵重設功能。"
        )

    if current["email"]:
        flash("此帳戶已綁定電郵地址。")
        return redirect("/", 303)

    return page("""
    <article>
        <h1>綁定電郵地址</h1>

        <p>
            綁定電郵後，你可以使用電郵登入，
            並在忘記密碼時自行重設。
        </p>

        <form method="post"
              action="/email/request">

            {{ token() }}

            <input type="hidden"
                name="purpose"
                value="link">

            <label>
                電郵地址

                <input type="email"
                    name="email"
                    maxlength="254"
                    autocomplete="email"
                    required>
            </label>

            <label>
                目前帳戶密碼

                <input type="password"
                    name="current_password"
                    maxlength="256"
                    autocomplete="current-password"
                    required>
            </label>

            <button type="submit">
                發送驗證碼
            </button>
        </form>

        <p>
            <a href="/">返回首頁</a>
        </p>
    </article>
    """)
# ============================================================
# LOGIN AND REGISTRATION
# ============================================================
# ============================================================
# LOGIN WITH EMAIL OR USERNAME
# ============================================================

@app.post("/account")
def account():
    identifier = request.form.get(
        "name", ""
    ).strip()

    password = request.form.get(
        "pwd", ""
    )

    operation = request.form.get(
        "op", ""
    )

    if operation != "login":
        abort(
            400,
            "請使用電郵驗證功能註冊新帳戶。"
        )

    if not identifier or not password:
        abort(
            400,
            "請輸入電郵地址或用戶名稱及密碼。"
        )

    if len(identifier) > 254 or len(password) > 256:
        abort(400, "登入資料格式不正確。")

    if "@" in identifier:
        email = normalize_email(identifier)

        row = find_email_user(email)

    else:
        name = identifier.casefold()

        row = one(
            """
            SELECT * FROM users
            WHERE name=?
            """,
            (name,)
        )

    if not row or not check_password_hash(
        row["pwd"],
        password
    ):
        abort(
            401,
            "電郵地址、用戶名稱或密碼不正確。"
        )

    login_user(row)

    return redirect("/", 303)

@app.post("/logout")
def logout():
    session.clear()
    return redirect("/", 303)


# ============================================================
# DEMONSTRATION VIDEO
# ============================================================

@app.get("/demo-video")
def demo_video():
    filename = setting("demo_video")

    if not filename:
        abort(404)

    return send_from_directory(
        VIDEO_DIR,
        filename,
        mimetype="video/mp4",
        conditional=True
    )


@app.get("/admin/video")
def admin_video():
    require_admin()

    return page("""
    <article>
        <h1>示範影片管理</h1>

        <p>
            <a href="/admin">← 返回管理介面</a>
        </p>

        {% if video %}

            <h2>現有示範影片</h2>

            <video controls playsinline
                preload="metadata"
                src="/demo-video?v={{ video }}">
            </video>

        {% else %}

            <div class="notice warning">
                尚未上載示範影片。
            </div>

        {% endif %}

        <form method="post"
              action="/admin/video/save"
              enctype="multipart/form-data">

            {{ token() }}

            <label>
                影片標題
                <input name="title"
                    maxlength="120"
                    value="{{ title }}"
                    required>
            </label>

            <label>
                影片介紹
                <textarea name="description"
                    rows="5"
                    maxlength="2000">{{ description }}</textarea>
            </label>

            <label>
                選擇示範影片（MP4）
                <input type="file"
                    name="video"
                    accept="video/mp4,.mp4"
                    {% if not video %}required{% endif %}>
            </label>

            <small>
                最大100MB。建議使用MP4格式。
                如只修改標題及介紹，毋須重新上載。
            </small>

            <p>
                <button type="submit">
                    儲存示範影片
                </button>
            </p>
        </form>

        {% if video %}

            <form method="post"
                  action="/admin/video/delete"
                  onsubmit="return confirm('確定移除示範影片？')">

                {{ token() }}

                <button class="danger">
                    移除示範影片
                </button>
            </form>

        {% endif %}

        <p>
            <a href="/">查看首頁效果</a>
        </p>
    </article>
    """,
        video=setting("demo_video"),
        title=setting("demo_title"),
        description=setting("demo_description")
    )


@app.post("/admin/video/save")
def admin_video_save():
    require_admin()

    title = request.form.get(
        "title", ""
    ).strip()[:120]

    description = request.form.get(
        "description", ""
    ).strip()[:2000]

    if not title:
        abort(400, "請填寫影片標題。")

    uploaded = request.files.get("video")

    new_filename = None
    new_path = None

    if uploaded and uploaded.filename:
        if Path(uploaded.filename).suffix.lower() != ".mp4":
            abort(400, "只接受MP4影片。")

        header = uploaded.stream.read(32)
        uploaded.stream.seek(0)

        if len(header) < 12 or header[4:8] != b"ftyp":
            abort(400, "未能識別MP4影片格式。")

        new_filename = (
            "demo_" + secrets.token_hex(16) + ".mp4"
        )

        new_path = VIDEO_DIR / new_filename

        try:
            total = 0

            with new_path.open("xb") as output:
                while True:
                    chunk = uploaded.stream.read(1024 * 1024)

                    if not chunk:
                        break

                    total += len(chunk)

                    if total > VIDEO_LIMIT:
                        abort(413)

                    output.write(chunk)

        except Exception:
            new_path.unlink(missing_ok=True)
            raise

    try:
        with db():
            db().execute("BEGIN IMMEDIATE")

            old_filename = setting("demo_video")

            if not new_filename and not old_filename:
                abort(400, "請先選擇示範影片。")

            save_setting("demo_title", title)

            save_setting(
                "demo_description",
                description
            )

            if new_filename:
                save_setting(
                    "demo_video",
                    new_filename
                )

    except Exception:
        if new_path:
            new_path.unlink(missing_ok=True)
        raise

    if new_filename and old_filename:
        try:
            old_path = VIDEO_DIR / Path(old_filename).name
            old_path.unlink(missing_ok=True)
        except OSError:
            app.logger.warning(
                "Unable to remove previous video."
            )

    flash("示範影片已成功更新。")

    return redirect("/admin/video", 303)


@app.post("/admin/video/delete")
def admin_video_delete():
    require_admin()

    with db():
        db().execute("BEGIN IMMEDIATE")
        previous = setting("demo_video")
        save_setting("demo_video", "")

    if previous:
        try:
            (VIDEO_DIR / Path(previous).name).unlink(
                missing_ok=True
            )
        except OSError:
            app.logger.warning(
                "Unable to remove old video file."
            )

    flash("示範影片已移除。")

    return redirect("/admin/video", 303)


# ============================================================
# QUESTION SELECTION
# ============================================================

def draw_interview():
    today = datetime.now(HK).date()

    rows = [
        dict(row)
        for row in all_rows(
            "SELECT * FROM questions WHERE enabled=1"
        )
    ]

    if EXTRA.exists():
        extra = json.loads(
            EXTRA.read_text(encoding="utf-8")
        )

        if not isinstance(extra, list):
            raise ValueError(
                "ci_extra_questions.json must contain a list."
            )

        rows.extend(
            row for row in extra
            if isinstance(row, dict)
            and row.get("enabled", 1)
        )

    chosen = []

    for section, label, count, seconds in PLAN:
        pool = {}

        for row in rows:
            if row.get("section") != section:
                continue

            question = str(
                row.get("question") or ""
            ).strip()

            answer = str(
                row.get("answer") or ""
            ).strip()

            if not question or not answer:
                continue

            if section == "news":
                try:
                    published = date.fromisoformat(
                        row.get("published") or ""
                    )

                except (ValueError, TypeError):
                    continue

                age = (today - published).days

                if not 0 <= age <= 90:
                    continue

                if not str(
                    row.get("source") or ""
                ).startswith("https://"):
                    continue

            pool[question] = row

        if section == "news" and not pool:
            pool["fallback"] = {
                "section": "news",
                "question":
                    "請分享一宗過去九十日內嘅新聞，"
                    "並分析事件同香港海關工作嘅關係。",
                "answer":
                    "先交代日期、可靠來源及已核實事實，"
                    "再分析對市民及部門工作嘅影響，"
                    "最後提出個人建議。",
                "framework":
                    "日期及來源 → 事實 → 影響 → 建議",
                "follow": [
                    "你點確認新聞內容準確？",
                    "你嘅建議有咩限制？"
                ],
                "published": "",
                "source": ""
            }

        if len(pool) < count:
            raise ValueError(
                f"Not enough questions in {section}"
            )

        selected = random.sample(
            list(pool.values()),
            count
        )

        for row in selected:
            chosen.append({
                **row,
                "label": label,
                "seconds": seconds,
                "follow": parse_follow(
                    row.get("follow")
                ),
                "framework": row.get("framework") or "",
            })

    return chosen


# ============================================================
# START INTERVIEW - FIXED FREE TRIAL
# ============================================================

@app.post("/start")
def start():
    u = require_user()
    uid = u["id"]

    if not paid(uid) and not trial_available(uid):
        previous = get_run(uid)

        if previous and previous["is_trial"] == 1:
            return redirect("/practice", 303)

        return redirect("/pay", 303)

    # Generate questions before consuming a trial.
    try:
        cards = draw_interview()

        if len(cards) != QUESTION_COUNT:
            raise ValueError("Incomplete interview.")

        cards_json = encode(cards)

    except Exception:
        app.logger.exception(
            "Unable to generate interview."
        )

        abort(
            500,
            "未能建立面試，免費試用次數未被扣除。"
        )

    # Trial consumption and interview creation are atomic.
    with db():
        db().execute("BEGIN IMMEDIATE")

        is_trial = 0 if paid(uid) else 1

        if is_trial:
            result = db().execute(
                """
                UPDATE users
                SET trial_used=1
                WHERE id=?
                AND (
                    trial_used=0
                    OR trial_used IS NULL
                )
                """,
                (uid,)
            )

            if result.rowcount != 1:
                previous = get_run(uid)

                if previous and previous["is_trial"]:
                    return redirect("/practice", 303)

                return redirect("/pay", 303)

        db().execute(
            """
            INSERT INTO runs(
                uid,start,cards,finished,
                is_trial,skipped,time_offset
            )
            VALUES (?,?,?,0,?,'[]',0)

            ON CONFLICT(uid) DO UPDATE SET
                start=excluded.start,
                cards=excluded.cards,
                finished=0,
                is_trial=excluded.is_trial,
                skipped='[]',
                time_offset=0
            """,
            (
                uid,
                time.time(),
                cards_json,
                is_trial
            )
        )

    return redirect("/practice", 303)


# ============================================================
# INTERVIEW PAGE
# ============================================================

@app.get("/practice")
def practice():
    u, run = accessible_run()

    if not run:
        return redirect("/", 303)

    cards = json.loads(run["cards"])
    skipped = set(json.loads(run["skipped"] or "[]"))

    answers = {
        row["card_idx"]: dict(row)
        for row in all_rows(
            """
            SELECT * FROM responses
            WHERE uid=? AND run_start=?
            """,
            (u["id"], run["start"])
        )
    }

    passed = elapsed(run)

    if run["finished"] or passed >= TOTAL:
        return page("""
        <h1>面試回顧</h1>

        <article>
            <p>
                已完成本次模擬面試。
                以下參考答案並非官方評分準則。
            </p>
        </article>

        {% for c in cards %}

            {% set idx = loop.index0 %}
            {% set response = answers.get(idx) %}

            <article>
                <small>
                    第 {{ loop.index }} 題 · {{ c.label }}

                    {% if idx in skipped %}
                        · 已跳過
                    {% endif %}
                </small>

                <h2>{{ c.question }}</h2>

                <details>
                    <summary>📖 思考框架</summary>
                    <p class="pre">
                        {{ c.framework or '此題尚未設定框架。' }}
                    </p>
                </details>

                <h3>參考答案</h3>

                <p class="pre">{{ c.answer }}</p>

                {% if c.follow %}
                    <h3>延伸追問</h3>

                    <ul>
                    {% for f in c.follow %}
                        <li>{{ f }}</li>
                    {% endfor %}
                    </ul>
                {% endif %}

                {% if response %}

                    <hr>

                    <h3>你的答案</h3>

                    <p class="pre">{{ response.text }}</p>

                    {% if response.audio_file %}
                        <audio controls
                            src="/audio/{{ response.id }}">
                        </audio>
                    {% endif %}

                    {% if response.score is not none %}
                        <p class="score">
                            管理員評分：
                            {{ response.score }} / 100
                        </p>
                    {% else %}
                        <small>尚未評分</small>
                    {% endif %}

                    {% if response.comment %}
                        <p class="pre">
                            評語：{{ response.comment }}
                        </p>
                    {% endif %}

                {% endif %}

                {% if c.source and c.source.startswith('https://') %}
                    <a href="{{ c.source }}"
                       target="_blank"
                       rel="noopener noreferrer">
                        參考來源 · {{ c.published }}
                    </a>
                {% endif %}
            </article>

        {% endfor %}

        <article>
            {% if unlocked %}
                {{ action('/start','重新抽題') }}
            {% else %}
                <p>免費試用已完成。</p>

                <a class="btn" href="/pay">
                    購買無限次練習通行證
                </a>
            {% endif %}

            <a href="/" class="btn secondary">
                返回首頁
            </a>
        </article>
        """,
            cards=cards,
            answers=answers,
            skipped=skipped,
            unlocked=paid(u["id"])
        )

    idx, end = current_index(cards, passed)

    if idx is None:
        return redirect("/practice", 303)

    card = cards[idx]

    response = answers.get(idx, {})

    return page("""
    <div class="timer">
        <span>
            第 {{ idx + 1 }} / {{ n }} 題
            · {{ card.label }}
        </span>

        <span>
            本題 <b id="slot"></b>
        </span>

        <span>
            全場 <b id="total"></b>
        </span>
    </div>

    <article>
        <small>
            {{ '免費試用' if trial else '已付款練習' }}
        </small>

        <h1>{{ card.question }}</h1>

        <details>
            <summary>📖 睇思考框架</summary>

            <p class="pre">{{ card.framework or '此題尚未設定框架。' }}</p>
        </details>

        <details>
            <summary>展開延伸追問</summary>

            <ul>
                {% for f in card.follow %}
                    <li>{{ f }}</li>
                {% endfor %}
            </ul>
        </details>

        <small>
            時間到會自動轉題。請在倒數結束前儲存答案。
        </small>
    </article>

    <article>
        <h2>你的文字答案</h2>

        <form method="post" action="/response">
            {{ token() }}

            <input type="hidden" name="idx" value="{{ idx }}">
            <input type="hidden" name="run_start"
                   value="{{ run.start }}">

            <textarea name="text" rows="7"
                maxlength="10000"
                placeholder="輸入你的答案…">{{ response.get('text','') }}</textarea>

            <button>儲存文字答案</button>
        </form>
    </article>

    <article>
        <h2>🎤 錄音作答</h2>

        <p>
            <button type="button" id="record">
                開始錄音
            </button>

            <button type="button"
                    id="stop"
                    class="danger"
                    disabled>
                停止錄音
            </button>
        </p>

        <p id="record-status">
            錄音為自願功能，須允許麥克風權限。
        </p>

        <audio id="preview" controls hidden></audio>

        <form method="post"
              action="/response/audio"
              enctype="multipart/form-data">

            {{ token() }}

            <input type="hidden" name="idx" value="{{ idx }}">

            <input type="hidden" name="run_start"
                   value="{{ run.start }}">

            <input type="file" name="audio"
                id="audio-file"
                accept="audio/*"
                required>

            <button>上載錄音</button>
        </form>

        <small>
            錄音上限15MB。請於本題結束前完成上載。
        </small>

        {% if response.get('audio_file') %}

            <p>已儲存錄音：</p>

            <audio controls
                src="/audio/{{ response.id }}">
            </audio>

        {% endif %}
    </article>

    <article>
        <form method="post"
              action="/skip"
              class="inline">

            {{ token() }}

            <input type="hidden" name="idx" value="{{ idx }}">

            <input type="hidden" name="run_start"
                   value="{{ run.start }}">

            <button class="secondary">
                跳過此題
            </button>
        </form>

        <form method="post"
              action="/finish"
              class="inline"
              onsubmit="return confirm('確定提早結束面試並查看答案？')">

            {{ token() }}

            <input type="hidden" name="run_start"
                   value="{{ run.start }}">

            <button class="danger">
                提早結束面試
            </button>
        </form>
    </article>

    <script>
    const started = Date.now();
    const slotSeconds = {{ left }};
    const totalSeconds = {{ remaining }};

    let submitting = false;

    document.querySelectorAll('form').forEach(form=>{
        form.addEventListener('submit',event=>{
            if(!event.defaultPrevented){
                submitting = true;
            }
        });
    });

    function formatSeconds(n){
        n = Math.max(0,n);

        return Math.floor(n/60)
            + ':'
            + String(n%60).padStart(2,'0');
    }

    function tick(){
        const passed = Math.floor(
            (Date.now()-started)/1000
        );

        const left = slotSeconds-passed;

        document.getElementById('slot').textContent =
            formatSeconds(left);

        document.getElementById('total').textContent =
            formatSeconds(totalSeconds-passed);

        if(left <= 15){
            document.getElementById('slot').style.color =
                '#ffcb80';
        }

        if(left <= 0 && !submitting){
            window.location.reload();
        }
    }

    tick();

    setInterval(tick,500);

    const recordButton = document.getElementById('record');
    const stopButton = document.getElementById('stop');
    const audioInput = document.getElementById('audio-file');
    const preview = document.getElementById('preview');
    const status = document.getElementById('record-status');

    let recorder;
    let stream;
    let chunks = [];
    let previewUrl;

    if(!navigator.mediaDevices || !window.MediaRecorder){
        recordButton.disabled = true;

        status.textContent =
            '此瀏覽器不支援即時錄音，可以直接選擇音訊檔案。';
    }

    recordButton.addEventListener('click', async ()=>{
        recordButton.disabled = true;

        try{
            stream = await navigator.mediaDevices.getUserMedia({
                audio:true
            });

            chunks = [];

            recorder = new MediaRecorder(stream);

            recorder.ondataavailable = event=>{
                if(event.data.size){
                    chunks.push(event.data);
                }
            };

            recorder.onstop = ()=>{
                stream.getTracks().forEach(t=>t.stop());

                const type = recorder.mimeType || 'audio/webm';

                const blob = new Blob(chunks,{type});

                if(previewUrl){
                    URL.revokeObjectURL(previewUrl);
                }

                previewUrl = URL.createObjectURL(blob);

                preview.src = previewUrl;
                preview.hidden = false;

                const extension =
                    type.includes('mp4') ? 'm4a' :
                    type.includes('ogg') ? 'ogg' : 'webm';

                try{
                    const file = new File(
                        [blob],
                        'recording.'+extension,
                        {type}
                    );

                    const transfer = new DataTransfer();

                    transfer.items.add(file);

                    audioInput.files = transfer.files;

                    status.textContent =
                        '錄音完成，請按「上載錄音」儲存。';

                }catch(error){
                    status.textContent =
                        '未能自動選取錄音，請使用手動上載。';
                }

                recordButton.disabled = false;
                stopButton.disabled = true;
            };

            recorder.start();

            stopButton.disabled = false;

            status.textContent = '🔴 錄音中…';

        }catch(error){
            if(stream){
                stream.getTracks().forEach(t=>t.stop());
            }

            recordButton.disabled = false;

            status.textContent =
                '未能啟用麥克風，請檢查瀏覽器權限。';
        }
    });

    stopButton.addEventListener('click',()=>{
        if(recorder && recorder.state==='recording'){
            stopButton.disabled = true;
            recorder.stop();
        }
    });

    window.addEventListener('pagehide',()=>{
        if(stream){
            stream.getTracks().forEach(t=>t.stop());
        }
    });
    </script>
    """,
        card=card,
        response=response,
        idx=idx,
        n=len(cards),
        run=run,
        trial=bool(run["is_trial"]),
        left=math.ceil(end - passed),
        remaining=math.ceil(TOTAL - passed)
    )


# ============================================================
# SAVE ANSWERS
# ============================================================

@app.post("/response")
def save_text():
    with db():
        db().execute("BEGIN IMMEDIATE")

        u, run, cards, idx, end = active_run()

        text = request.form.get(
            "text", ""
        ).strip()[:10000]

        db().execute(
            """
            INSERT INTO responses(
                uid,run_start,card_idx,
                text,updated,question_text
            )
            VALUES (?,?,?,?,?,?)

            ON CONFLICT(uid,run_start,card_idx)
            DO UPDATE SET
                text=excluded.text,
                updated=excluded.updated,
                question_text=excluded.question_text
            """,
            (
                u["id"],
                run["start"],
                idx,
                text,
                time.time(),
                cards[idx]["question"]
            )
        )

    flash("文字答案已儲存。")

    return redirect("/practice", 303)


def save_upload(upload, folder, allowed):
    if not upload or not upload.filename:
        abort(400, "請選擇檔案。")

    mime = (upload.mimetype or "").split(";")[0].lower()

    if mime not in allowed:
        abort(400, "不支援此檔案格式。")

    data = upload.stream.read(FILE_LIMIT + 1)

    if not data:
        abort(400, "檔案沒有內容。")

    if len(data) > FILE_LIMIT:
        abort(413)

    if mime == "image/png" and not data.startswith(
        b"\x89PNG\r\n\x1a\n"
    ):
        abort(400, "PNG圖片格式不正確。")

    if mime == "image/jpeg" and not data.startswith(
        b"\xff\xd8\xff"
    ):
        abort(400, "JPEG圖片格式不正確。")

    if mime == "application/pdf" and not data.startswith(
        b"%PDF-"
    ):
        abort(400, "PDF檔案格式不正確。")

    folder.mkdir(parents=True, exist_ok=True)

    filename = (
        secrets.token_hex(20)
        + "."
        + allowed[mime]
    )

    (folder / filename).write_bytes(data)

    return filename, mime


@app.post("/response/audio")
def save_audio():
    u, run, cards, idx, end = active_run()

    folder = AUDIO_DIR / str(u["id"])

    filename, mime = save_upload(
        request.files.get("audio"),
        folder,
        {
            "audio/webm": "webm",
            "audio/ogg": "ogg",
            "audio/mp4": "m4a",
            "audio/x-m4a": "m4a",
            "audio/mpeg": "mp3",
            "audio/wav": "wav",
            "audio/x-wav": "wav",
        }
    )

    try:
        with db():
            db().execute("BEGIN IMMEDIATE")

            u, run, cards, idx, end = active_run()

            db().execute(
                """
                INSERT INTO responses(
                    uid,run_start,card_idx,
                    audio_file,updated,question_text
                )
                VALUES (?,?,?,?,?,?)

                ON CONFLICT(uid,run_start,card_idx)
                DO UPDATE SET
                    audio_file=excluded.audio_file,
                    updated=excluded.updated,
                    question_text=excluded.question_text
                """,
                (
                    u["id"],
                    run["start"],
                    idx,
                    filename,
                    time.time(),
                    cards[idx]["question"]
                )
            )

    except Exception:
        (folder / filename).unlink(missing_ok=True)
        raise

    flash("錄音已成功上載。")

    return redirect("/practice", 303)


@app.get("/audio/<int:rid>")
def play_audio(rid):
    u = require_user()

    row = one(
        "SELECT * FROM responses WHERE id=?",
        (rid,)
    )

    if not row or not row["audio_file"]:
        abort(404)

    if row["uid"] != u["id"] and not is_admin(u):
        abort(403)

    return send_from_directory(
        AUDIO_DIR / str(row["uid"]),
        row["audio_file"],
        conditional=True
    )


# ============================================================
# SKIP AND FINISH
# ============================================================

@app.post("/skip")
def skip():
    with db():
        db().execute("BEGIN IMMEDIATE")

        u, run, cards, idx, end = active_run()

        skipped = set(
            json.loads(run["skipped"] or "[]")
        )

        skipped.add(idx)

        # Never modify run.start.
        # Saved responses remain associated with this interview.
        new_offset = max(
            float(run["time_offset"] or 0),
            end - (time.time() - run["start"])
        )

        db().execute(
            """
            UPDATE runs
            SET skipped=?,
                time_offset=?,
                finished=?
            WHERE uid=? AND start=?
            """,
            (
                encode(sorted(skipped)),
                new_offset,
                int(idx == len(cards) - 1),
                u["id"],
                run["start"]
            )
        )

    return redirect("/practice", 303)


@app.post("/finish")
def finish():
    u, run = accessible_run()

    if not run:
        return redirect("/", 303)

    if request.form.get("run_start") != str(run["start"]):
        abort(400, "面試記錄已更新。")

    with db():
        db().execute(
            """
            UPDATE runs
            SET finished=1
            WHERE uid=? AND start=?
            """,
            (u["id"], run["start"])
        )

    return redirect("/practice", 303)


# ============================================================
# PAYMENT PAGE
# ============================================================

@app.get("/pay")
def pay_page():
    u = require_user()

    if paid(u["id"]):
        return redirect("/", 303)

    proofs = all_rows(
        """
        SELECT * FROM payment_proofs
        WHERE uid=?
        ORDER BY created DESC
        """,
        (u["id"],)
    )

    return page("""
    <h1>購買練習通行證</h1>

    <article>
        <h2>無限次模擬面試</h2>

        <p class="price">
            HK${{ price }}
        </p>

        <p>一次付款，無限次重新抽題。</p>

        {% if stripe_enabled %}
            {{ action('/buy','信用卡付款') }}
        {% endif %}
    </article>

    <article>
        <h2>轉數快 FPS</h2>

        <p class="pre">{{ instructions }}</p>

        {% if qr %}
            <img src="/payment-qr"
                 class="qr"
                 alt="付款QR Code">
        {% endif %}
    </article>

    <article>
        <h2>上載付款證明</h2>

        <form method="post"
              action="/pay/proof"
              enctype="multipart/form-data">

            {{ token() }}

            <label>
                付款證明（PNG、JPG或PDF）
                <input type="file"
                    name="proof"
                    accept="image/png,image/jpeg,application/pdf"
                    required>
            </label>

            <label>
                備註
                <input name="note" maxlength="200">
            </label>

            <button>提交付款證明</button>
        </form>
    </article>

    {% for p in proofs %}
        <article>
            <p>提交時間：{{ p.created|hktime }}</p>

            <p>
                狀態：
                {% if p.status=='approved' %}
                    已批准
                {% elif p.status=='rejected' %}
                    已拒絕
                {% else %}
                    等候審核
                {% endif %}
            </p>

            <a href="/pay/proof/{{ p.id }}"
               target="_blank">
                查看付款證明
            </a>
        </article>
    {% endfor %}

    <a href="/">返回首頁</a>
    """,
        price=f"{PRICE / 100:.2f}",
        stripe_enabled=STRIPE_ENABLED,
        instructions=setting("payment_instructions"),
        qr=setting("payment_qr"),
        proofs=proofs
    )


@app.get("/payment-qr")
def payment_qr():
    filename = setting("payment_qr")

    if not filename:
        abort(404)

    return send_from_directory(
        QR_DIR,
        filename
    )


# ============================================================
# FPS PAYMENT PROOF UPLOAD WITH AUTOMATIC ADMIN EMAIL
# ============================================================

@app.post("/pay/proof")
def upload_proof():

    u = require_user()

    if paid(u["id"]):

        return redirect("/", 303)

    # ========================================================
    # CHECK EXISTING PENDING PAYMENT
    # ========================================================

    existing_proof = one(
        """
        SELECT id
        FROM payment_proofs

        WHERE uid=?
        AND status='pending'

        LIMIT 1
        """,
        (u["id"],)
    )

    if existing_proof:

        flash(
            "你已有付款證明正在等候審核，"
            "請勿重複提交。"
        )

        return redirect("/pay", 303)

    # ========================================================
    # SAVE UPLOADED FILE
    # ========================================================

    upload = request.files.get("proof")

    folder = PROOF_DIR / str(u["id"])

    filename, mime = save_upload(

        upload,

        folder,

        {
            "image/png": "png",
            "image/jpeg": "jpg",
            "application/pdf": "pdf"
        }

    )

    note = request.form.get(
        "note",
        ""
    ).strip()[:200]

    proof_id = None

    # ========================================================
    # SAVE PAYMENT PROOF TO DATABASE
    # ========================================================

    try:

        with db():

            db().execute(
                "BEGIN IMMEDIATE"
            )

            pending = one(
                """
                SELECT id
                FROM payment_proofs

                WHERE uid=?
                AND status='pending'

                LIMIT 1
                """,
                (u["id"],)
            )

            if not pending and not paid(u["id"]):

                result = db().execute(
                    """
                    INSERT INTO payment_proofs(
                        uid,
                        filename,
                        original_name,
                        mime,
                        amount,
                        note,
                        status,
                        created
                    )
                    VALUES (?,?,?,?,?,?,'pending',?)
                    """,
                    (
                        u["id"],
                        filename,
                        upload.filename[:200],
                        mime,
                        PRICE,
                        note,
                        time.time()
                    )
                )

                proof_id = result.lastrowid

    except Exception:

        (folder / filename).unlink(
            missing_ok=True
        )

        raise

    if proof_id is None:

        (folder / filename).unlink(
            missing_ok=True
        )

        flash(
            "付款記錄已更新，請勿重複提交。"
        )

        return redirect("/pay", 303)

    # ========================================================
    # ADMIN EMAIL NOTIFICATION
    # ========================================================

    print(
        f"[FPS PAYMENT] New proof received. "
        f"UID={u['id']} ProofID={proof_id}",
        flush=True
    )

    queued = notify_admin_payment(

        uid=u["id"],

        amount=PRICE,

        payment_method="轉數快 FPS",

        reference=f"FPS-{proof_id}",

        notification_type="pending"

    )

    print(
        f"[FPS EMAIL] Queued={queued}",
        flush=True
    )

    # ========================================================
    # CUSTOMER MESSAGE
    # ========================================================

    flash(
        "✅ 付款證明已成功提交，"
        "請等候管理員審核。"
    )

    return redirect("/pay", 303)

@app.get("/pay/proof/<int:pid>")
def proof_view(pid):
    u = require_user()

    row = one(
        "SELECT * FROM payment_proofs WHERE id=?",
        (pid,)
    )

    if not row:
        abort(404)

    if row["uid"] != u["id"] and not is_admin(u):
        abort(403)

    return send_from_directory(
        PROOF_DIR / str(row["uid"]),
        row["filename"],
        as_attachment=row["mime"] not in (
            "image/jpeg",
            "image/png"
        )
    )


# ============================================================
# STRIPE CHECKOUT
# ============================================================

@app.post("/buy")
def buy():
    u = require_user()

    if paid(u["id"]):
        return redirect("/", 303)

    if not STRIPE_ENABLED:
        abort(400, "信用卡付款暫未開通。")

    ref = secrets.token_hex(20)

    with db():
        db().execute(
            """
            INSERT INTO orders(ref,uid,amount)
            VALUES (?,?,?)
            """,
            (ref, u["id"], PRICE)
        )

    try:
        checkout = stripe.checkout.Session.create(
            mode="payment",
            payment_method_types=["card"],
            client_reference_id=ref,
            line_items=[
                {
                    "quantity": 1,
                    "price_data": {
                        "currency": "hkd",
                        "unit_amount": PRICE,
                        "product_data": {
                            "name": "CI 模擬面試練習通行證"
                        }
                    }
                }
            ],
            success_url=BASE + "/?returned=1",
            cancel_url=BASE + "/pay",
            idempotency_key=ref
        )

        with db():
            db().execute(
                """
                UPDATE orders
                SET checkout=?
                WHERE ref=?
                """,
                (checkout.id, ref)
            )

        return redirect(checkout.url, 303)

    except Exception:
        app.logger.exception(
            "Stripe checkout failed."
        )

        flash("信用卡付款暫時未能使用。")

        return redirect("/pay", 303)


# ============================================================
# STRIPE WEBHOOK WITH AUTOMATIC ADMIN EMAIL
# ============================================================

@app.post("/stripe/webhook")
def webhook():

    if not STRIPE_ENABLED:

        app.logger.error(
            "[STRIPE ERROR] Stripe is not configured."
        )

        return "", 503

    # ========================================================
    # VERIFY STRIPE WEBHOOK SIGNATURE
    # ========================================================

    try:

        event = stripe.Webhook.construct_event(

            request.get_data(),

            request.headers.get(
                "Stripe-Signature",
                ""
            ),

            WEBHOOK_SECRET

        )

    except (
        ValueError,
        stripe.SignatureVerificationError
    ):

        app.logger.error(
            "[STRIPE ERROR] Invalid webhook signature."
        )

        return "Invalid webhook", 400

    print(
        f"[STRIPE] Received event: {event['type']}",
        flush=True
    )

    # ========================================================
    # CHECK EVENT TYPE
    # ========================================================

    if event["type"] not in (

        "checkout.session.completed",

        "checkout.session.async_payment_succeeded"

    ):

        return "", 200

    # ========================================================
    # VERIFY LIVE OR TEST MODE
    # ========================================================

    if event["livemode"] != LIVE:

        app.logger.warning(
            "[STRIPE] Live/test mode mismatch."
        )

        return "", 200

    checkout = event["data"]["object"]

    # ========================================================
    # VERIFY PAYMENT STATUS
    # ========================================================

    if (

        checkout["mode"] != "payment"

        or checkout["payment_status"] != "paid"

        or checkout["currency"] != "hkd"

    ):

        print(
            "[STRIPE] Payment not confirmed or "
            "incorrect currency.",
            flush=True
        )

        return "", 200

    # ========================================================
    # FIND LOCAL ORDER
    # ========================================================

    order = one(
        """
        SELECT *
        FROM orders
        WHERE ref=?
        """,
        (
            checkout["client_reference_id"],
        )
    )

    if not order:

        app.logger.warning(
            "[STRIPE] Local order not found."
        )

        return "", 200

    if not order["checkout"]:

        return "Pending", 503

    # ========================================================
    # VERIFY CHECKOUT AND PAYMENT AMOUNT
    # ========================================================

    if (

        order["checkout"] != checkout["id"]

        or order["amount"] != checkout["amount_total"]

    ):

        app.logger.error(
            "[STRIPE ERROR] Payment details mismatch."
        )

        return "Mismatch", 400

    # ========================================================
    # UPDATE PAID ORDER
    # ========================================================

    with db():

        db().execute(
            "BEGIN IMMEDIATE"
        )

        result = db().execute(
            """
            UPDATE orders

            SET paid=1

            WHERE ref=?

            AND checkout=?

            AND amount=?

            AND paid=0
            """,
            (
                order["ref"],
                checkout["id"],
                checkout["amount_total"]
            )
        )

        newly_paid = result.rowcount == 1

    # ========================================================
    # AUTOMATIC ADMIN EMAIL NOTIFICATION
    # ========================================================

    if newly_paid:

        print(
            f"[STRIPE SUCCESS] "
            f"UID={order['uid']} "
            f"Amount=HK${order['amount'] / 100:.2f}",
            flush=True
        )

        queued = notify_admin_payment(

            uid=order["uid"],

            amount=order["amount"],

            payment_method="Stripe 信用卡付款",

            reference=order["ref"],

            notification_type="completed"

        )

        print(
            f"[STRIPE EMAIL] Queued={queued}",
            flush=True
        )

    else:

        print(
            "[STRIPE] Order already processed. "
            "No duplicate notification.",
            flush=True
        )

    return "", 200
# ============================================================
# ADMIN DASHBOARD
# ============================================================
# ============================================================
# ADMIN GMAIL CONNECTION TEST
# ============================================================

@app.post("/admin/test-email")
def admin_test_email():
    require_admin()

    if not EMAIL_ENABLED:
        flash(
            "Gmail API設定未完成，"
            "請檢查Render環境變數。"
        )

        return redirect("/admin", 303)

    now = time.time()

    with db():
        db().execute("BEGIN IMMEDIATE")

        last_test = float(
            setting("last_gmail_test", "0")
        )

        if now - last_test < 60:
            flash("請等待60秒後再次測試。")

            return redirect("/admin", 303)

        save_setting(
            "last_gmail_test",
            str(now)
        )

    try:
        send_gmail_message(
            recipient=GMAIL_SENDER,

            subject="【CI 面試練習室】Gmail API連接測試",

            text_content=(
                "Gmail API測試郵件。\n\n"
                "如你收到此電郵，代表平台已成功"
                "透過Gmail API提交測試郵件。"
            ),

            html_content="""
            <div style="
                background:#edf7f3;
                padding:30px;
                border-radius:15px;
                font-family:Arial,sans-serif;
            ">

                <h2 style="color:#10665c">
                    CI 面試練習室
                </h2>

                <h3>✅ Gmail API 測試成功</h3>

                <p>
                    你已收到平台發出的測試郵件。
                </p>

                <p>
                    下一步可以測試新用戶註冊及密碼重設。
                </p>

            </div>
            """
        )

        flash(
            "✅ Gmail已接受測試郵件，"
            "請檢查你的收件箱及垃圾郵件。"
        )

    except Exception as error:
        app.logger.error(
            "Gmail test failed. Error type: %s",
            type(error).__name__
        )

        flash(
            "❌ Gmail發送失敗。"
            "請檢查API設定及Google授權狀態。"
        )

    return redirect("/admin", 303)
@app.get("/admin")
def admin():
    require_admin()

    rows = all_rows(
        """
        SELECT * FROM users ORDER BY id
        """
    )

    users = []

    for row in rows:
        run = get_run(row["id"])

        if paid(row["id"]):
            status = "已付款"

        elif trial_available(row["id"]):
            status = "免費試用未使用"

        elif run and run["is_trial"]:
            status = (
                "免費試用已完成"
                if finished(run)
                else "免費試用進行中"
            )

        else:
            status = "免費試用已使用"

        users.append({
            "id": row["id"],
            "name": row["name"],
            "status": status
        })

    orders = all_rows(
        """
        SELECT * FROM orders
        ORDER BY rowid DESC LIMIT 100
        """
    )

    question_count = one(
        "SELECT COUNT(*) AS n FROM questions"
    )["n"]

    pending_count = one(
        """
        SELECT COUNT(*) AS n
        FROM payment_proofs
        WHERE status='pending'
        """
    )["n"]

    return page("""
    <h1>管理員控制台</h1>

    <div class="grid">
        <div class="stat">
            <strong>{{ users|length }}</strong>
            註冊用戶
        </div>

        <div class="stat">
            <strong>{{ question_count }}</strong>
            題庫數量
        </div>

        <div class="stat">
            <strong>{{ pending_count }}</strong>
            待審核付款
        </div>
    </div>
<article>

        <h2>📧 電郵服務管理</h2>

        <p>
            電郵服務供應商：Google Gmail API
        </p>

        <div class="notice">
            支援新用戶註冊驗證、
            電郵地址綁定及忘記密碼功能。
        </div>

        <form method="post"
              action="/admin/test-email">

            {{ token() }}

            <button type="submit">
                📧 發送測試電郵
            </button>

        </form>

        <small>
            測試電郵將發送至你的管理員寄件信箱。
        </small>

    </article>
    <article>
        <h2>管理功能</h2>

        <p>
            <a href="/admin/video" class="btn">
                🎬 示範影片管理
            </a>

            <a href="/admin/questions" class="btn">
                題目管理
            </a>

            <a href="/admin/responses" class="btn">
                批改用戶答案
            </a>

            <a href="/admin/payments" class="btn">
                付款審核
            </a>

            <a href="/admin/payment-instructions"
               class="btn">
                付款指示及QR Code
            </a>
        </p>
    </article>

    <article>
        <h2>用戶管理</h2>

        <div class="table-wrap">
        <table>
            <tr>
                <th>ID</th>
                <th>用戶名稱</th>
                <th>狀態</th>
                <th>操作</th>
            </tr>

            {% for x in users %}

            <tr>
                <td>{{ x.id }}</td>
                <td>{{ x.name }}</td>
                <td>{{ x.status }}</td>

                <td>
                    {% for op,label in [
                        ('grant','開通'),
                        ('revoke','取消開通'),
                        ('resettrial','重設免費試用'),
                        ('resetrun','清除目前練習')
                    ] %}

                    <form method="post"
                        action="/admin/user/{{ x.id }}/{{ op }}"
                        class="inline"
                        onsubmit="return confirm('確定執行此操作？')">

                        {{ token() }}

                        <button>{{ label }}</button>
                    </form>

                    {% endfor %}
                </td>
            </tr>

            {% endfor %}
        </table>
        </div>
    </article>

    <article>
        <h2>最近訂單</h2>

        <div class="table-wrap">
        <table>
            <tr>
                <th>訂單</th>
                <th>UID</th>
                <th>金額</th>
                <th>狀態</th>
            </tr>

            {% for o in orders %}
            <tr>
                <td>{{ o.ref[:14] }}…</td>
                <td>{{ o.uid }}</td>
                <td>HK${{ '%.2f' % (o.amount/100) }}</td>
                <td>
                    {{ '已開通' if o.paid==1
                       else ('已取消' if o.paid==-1 else '待付款') }}
                </td>
            </tr>
            {% endfor %}
        </table>
        </div>
    </article>

    <a href="/">返回首頁</a>
    """,
        users=users,
        orders=orders,
        question_count=question_count,
        pending_count=pending_count
    )


@app.post("/admin/user/<int:uid>/<op>")
def admin_user_action(uid, op):
    require_admin()

    if not one(
        "SELECT 1 FROM users WHERE id=?",
        (uid,)
    ):
        abort(404)

    with db():
        db().execute("BEGIN IMMEDIATE")

        if op == "grant":
            if not paid(uid):
                db().execute(
                    """
                    INSERT INTO orders(ref,uid,amount,paid)
                    VALUES (?,?,?,1)
                    """,
                    (
                        "admin-" + secrets.token_hex(12),
                        uid,
                        PRICE
                    )
                )

        elif op == "revoke":
            db().execute(
                """
                UPDATE orders SET paid=-1
                WHERE uid=? AND paid=1
                """,
                (uid,)
            )

        elif op == "resettrial":
            db().execute(
                """
                UPDATE users
                SET trial_used=0
                WHERE id=?
                """,
                (uid,)
            )

        elif op == "resetrun":
            db().execute(
                "DELETE FROM runs WHERE uid=?",
                (uid,)
            )

        else:
            abort(400, "操作不正確。")

    flash("用戶資料已更新。")

    return redirect("/admin", 303)


# ============================================================
# ADMIN PAYMENT MANAGEMENT
# ============================================================

@app.get("/admin/payment-instructions")
def payment_instructions():
    require_admin()

    return page("""
    <article>
        <h1>付款指示管理</h1>

        <a href="/admin">← 管理介面</a>

        <form method="post"
              action="/admin/payment-instructions"
              enctype="multipart/form-data">

            {{ token() }}

            <label>
                轉數快付款指示
                <textarea name="instructions"
                    rows="8">{{ instructions }}</textarea>
            </label>

            {% if qr %}
                <img class="qr"
                    src="/payment-qr"
                    alt="QR Code">

                <label>
                    <input type="checkbox"
                        name="remove_qr" value="1">
                    移除目前QR Code
                </label>
            {% endif %}

            <label>
                上載新QR Code
                <input type="file"
                    name="qr"
                    accept="image/png,image/jpeg">
            </label>

            <button>儲存付款指示</button>
        </form>
    </article>
    """,
        instructions=setting("payment_instructions"),
        qr=setting("payment_qr")
    )


@app.post("/admin/payment-instructions")
def payment_instructions_save():
    require_admin()

    file = request.files.get("qr")

    new_name = None

    if file and file.filename:
        new_name, mime = save_upload(
            file,
            QR_DIR,
            {
                "image/png": "png",
                "image/jpeg": "jpg"
            }
        )

    with db():
        save_setting(
            "payment_instructions",
            request.form.get(
                "instructions", ""
            )[:8000]
        )

        if request.form.get("remove_qr"):
            save_setting("payment_qr", "")

        if new_name:
            save_setting("payment_qr", new_name)

    flash("付款指示已儲存。")

    return redirect(
        "/admin/payment-instructions",
        303
    )


@app.get("/admin/payments")
def admin_payments():
    require_admin()

    rows = all_rows(
        """
        SELECT p.*,u.name AS uname
        FROM payment_proofs p
        JOIN users u ON p.uid=u.id
        ORDER BY p.created DESC
        LIMIT 300
        """
    )

    return page("""
    <h1>付款證明審核</h1>

    <a href="/admin">← 管理介面</a>

    {% for p in rows %}
    <article>

        <h2>{{ p.uname }}</h2>

        <p>提交時間：{{ p.created|hktime }}</p>
        <p>應付金額：HK${{ '%.2f' % (p.amount/100) }}</p>
        <p>備註：{{ p.note }}</p>
        <p>狀態：{{ p.status }}</p>

        {% if p.mime in ['image/png','image/jpeg'] %}
            <img src="/pay/proof/{{ p.id }}"
                style="max-width:100%;max-height:500px">
        {% else %}
            <a href="/pay/proof/{{ p.id }}">
                下載付款證明
            </a>
        {% endif %}

        {% if p.status=='pending' %}
            <p>
                請核實實際收款後才批准。
            </p>

            {{ action(
                '/admin/payments/' ~ p.id ~ '/approve',
                '批准並開通'
            ) }}

            {{ action(
                '/admin/payments/' ~ p.id ~ '/reject',
                '拒絕'
            ) }}
        {% endif %}

        <form method="post"
            action="/admin/payments/{{ p.id }}/delete"
            onsubmit="return confirm('確定刪除付款證明？')">

            {{ token() }}

            <button class="danger">刪除證明</button>
        </form>
    </article>

    {% else %}
        <article>目前沒有付款證明。</article>
    {% endfor %}
    """, rows=rows)


# ============================================================
# ADMIN FPS PAYMENT REVIEW WITH AUTOMATIC EMAIL NOTIFICATION
# ============================================================

@app.post("/admin/payments/<int:pid>/<op>")
def review_payment(pid, op):

    admin_user = require_admin()

    new_order_ref = None

    approved_amount = None

    # ========================================================
    # BEGIN DATABASE TRANSACTION
    # ========================================================

    with db():

        db().execute(
            "BEGIN IMMEDIATE"
        )

        row = one(
            """
            SELECT *
            FROM payment_proofs
            WHERE id=?
            """,
            (pid,)
        )

        if not row:

            abort(404)

        # ====================================================
        # DELETE PAYMENT PROOF
        # ====================================================

        if op == "delete":

            db().execute(
                """
                DELETE FROM payment_proofs
                WHERE id=?
                """,
                (pid,)
            )

        # ====================================================
        # APPROVE OR REJECT PAYMENT
        # ====================================================

        elif (

            op in ("approve", "reject")

            and row["status"] == "pending"

        ):

            status = (

                "approved"

                if op == "approve"

                else "rejected"

            )

            db().execute(
                """
                UPDATE payment_proofs

                SET status=?,
                    reviewed_by=?,
                    reviewed_at=?

                WHERE id=?
                AND status='pending'
                """,
                (
                    status,
                    admin_user["id"],
                    time.time(),
                    pid
                )
            )

            # =================================================
            # CREATE PAID ORDER AND ACTIVATE USER ACCOUNT
            # =================================================

            if (

                op == "approve"

                and not paid(row["uid"])

            ):

                new_order_ref = (
                    "proof-" + secrets.token_hex(12)
                )

                approved_amount = (
                    row["amount"]
                    if row["amount"] > 0
                    else PRICE
                )

                db().execute(
                    """
                    INSERT INTO orders(
                        ref,
                        uid,
                        amount,
                        paid
                    )
                    VALUES (?,?,?,1)
                    """,
                    (
                        new_order_ref,
                        row["uid"],
                        approved_amount
                    )
                )

        else:

            abort(
                400,
                "付款記錄已處理或操作不正確。"
            )

    # ========================================================
    # DELETE PHYSICAL FILE AFTER DATABASE COMMIT
    # ========================================================

    if op == "delete":

        path = (

            PROOF_DIR

            / str(row["uid"])

            / Path(row["filename"]).name

        )

        path.unlink(
            missing_ok=True
        )

    # ========================================================
    # AUTOMATIC ADMIN PAYMENT SUCCESS EMAIL
    # ========================================================

    if new_order_ref is not None:

        notify_admin_payment(

            uid=row["uid"],

            amount=approved_amount,

            payment_method="轉數快 FPS（管理員已核實）",

            reference=new_order_ref,

            notification_type="completed"

        )

        # ====================================================
        # SERVER LOG
        # ====================================================

        print(
            f"[FPS SUCCESS] Payment approved. "
            f"UID={row['uid']} "
            f"Amount=HK${approved_amount / 100:.2f}",
            flush=True
        )

        # ====================================================
        # ADMIN SUCCESS MESSAGE
        # ====================================================

        flash(
            "✅ 付款已批准，"
            "用戶已成功開通無限次練習通行證。"
        )

    elif op == "approve":

        flash(
            "付款證明已批准，"
            "該用戶已有有效通行證。"
        )

    elif op == "reject":

        flash(
            "付款證明已拒絕。"
        )

    else:

        flash(
            "付款記錄已刪除。"
        )

    return redirect(
        "/admin/payments",
        303
    )

# ============================================================
# ADMIN QUESTION MANAGEMENT
# ============================================================

@app.get("/admin/questions")
def admin_questions():
    require_admin()

    rows = all_rows(
        "SELECT * FROM questions ORDER BY section,id"
    )

    return page("""
    <h1>題目管理</h1>

    <a href="/admin">← 返回管理介面</a>

    <article>
        <p>題庫總數：{{ rows|length }} 題</p>

        <a class="btn" href="/admin/questions/new">
            ＋ 新增題目
        </a>
    </article>

    <article>
        <h2>AI 自動生成題目</h2>

        {% if ai_enabled %}

        <form method="post"
              action="/admin/questions/autogen">

            {{ token() }}

            <label>
                題目分類
                <select name="section">
                    {% for key,label in sections.items() %}
                        {% if key != 'news' %}
                            <option value="{{ key }}">
                                {{ label }}
                            </option>
                        {% endif %}
                    {% endfor %}
                </select>
            </label>

            <label>
                數量
                <input type="number" name="count"
                    min="1" max="5" value="3">
            </label>

            <button>生成題目草稿</button>

            <p>
                <small>
                    AI題目預設為停用，請核實內容後再啟用。
                    時事題請手動加入已核實日期及來源。
                </small>
            </p>
        </form>

        {% else %}
            <p>尚未設定 OPENAI_API_KEY。</p>
        {% endif %}
    </article>

    {% for key,label in sections.items() %}

    <article>
        <h2>{{ label }}</h2>

        <div class="table-wrap">
        <table>
            <tr>
                <th>ID</th>
                <th>題目</th>
                <th>狀態</th>
                <th>動作</th>
            </tr>

            {% for q in rows if q.section==key %}
            <tr>
                <td>{{ q.id }}</td>
                <td>{{ q.question }}</td>

                <td>
                    {{ '啟用' if q.enabled else '停用' }}
                </td>

                <td>
                    <a href="/admin/questions/{{ q.id }}/edit">
                        編輯
                    </a>

                    {{ action(
                        '/admin/questions/' ~ q.id ~ '/toggle',
                        '停用' if q.enabled else '啟用'
                    ) }}

                    <form method="post"
                        action="/admin/questions/{{ q.id }}/delete"
                        onsubmit="return confirm('確定刪除此題？')">

                        {{ token() }}
                        <button class="danger">刪除</button>
                    </form>
                </td>
            </tr>
            {% endfor %}
        </table>
        </div>
    </article>
    {% endfor %}
    """,
        rows=rows,
        sections=SECTIONS,
        ai_enabled=bool(OPENAI_API_KEY)
    )


@app.get("/admin/questions/new")
@app.get("/admin/questions/<int:qid>/edit")
def question_form(qid=None):
    require_admin()

    q = {
        "id": 0,
        "section": "intro",
        "question": "",
        "answer": "",
        "follow": "",
        "framework": "",
        "published": "",
        "source": "",
        "enabled": 1
    }

    if qid is not None:
        row = one(
            "SELECT * FROM questions WHERE id=?",
            (qid,)
        )

        if not row:
            abort(404)

        q = dict(row)

        q["follow"] = "\n".join(
            parse_follow(q["follow"])
        )

    return page("""
    <article>
        <h1>{{ '編輯題目' if q.id else '新增題目' }}</h1>

        <a href="/admin/questions">← 題目管理</a>

        <form method="post" action="/admin/questions/save">

            {{ token() }}

            <input type="hidden" name="id" value="{{ q.id }}">

            <label>
                分區
                <select name="section">
                    {% for key,label in sections.items() %}
                    <option value="{{ key }}"
                        {% if q.section==key %}selected{% endif %}>
                        {{ label }}
                    </option>
                    {% endfor %}
                </select>
            </label>

            <label>
                題目
                <textarea name="question"
                    rows="3" required>{{ q.question }}</textarea>
            </label>

            <label>
                參考答案
                <textarea name="answer"
                    rows="8" required>{{ q.answer }}</textarea>
            </label>

            <label>
                追問（每行一條）
                <textarea name="follow"
                    rows="5">{{ q.follow }}</textarea>
            </label>

            <label>
                思考框架
                <textarea name="framework"
                    rows="6">{{ q.framework }}</textarea>
            </label>

            <label>
                新聞日期
                <input type="date" name="published"
                    value="{{ q.published }}">
            </label>

            <label>
                來源
                <input type="url" name="source"
                    value="{{ q.source }}">
            </label>

            <label>
                <input type="checkbox" name="enabled"
                    value="1"
                    {% if q.enabled %}checked{% endif %}>
                啟用題目
            </label>

            <button>儲存題目</button>
        </form>
    </article>
    """, q=q, sections=SECTIONS)


@app.post("/admin/questions/save")
def question_save():
    require_admin()

    qid = request.form.get("id", 0, type=int)

    section = request.form.get("section", "")

    question = request.form.get(
        "question", ""
    ).strip()

    answer = request.form.get(
        "answer", ""
    ).strip()

    framework = request.form.get(
        "framework", ""
    ).strip()

    follow = parse_follow(
        request.form.get("follow", "")
    )

    published = request.form.get(
        "published", ""
    ).strip()

    source = request.form.get(
        "source", ""
    ).strip()

    enabled = int(bool(request.form.get("enabled")))

    if section not in SECTIONS:
        abort(400, "分類不正確。")

    if not question or not answer:
        abort(400, "題目及答案不能留空。")

    if source and not source.startswith("https://"):
        abort(400, "來源必須使用HTTPS。")

    if section == "news":
        try:
            pub_date = date.fromisoformat(published)
        except ValueError:
            abort(400, "請填寫有效新聞日期。")

        if pub_date > datetime.now(HK).date():
            abort(400, "新聞日期不能是未來日期。")

        if not source:
            abort(400, "時事題必須填寫來源。")

    values = (
        section,
        question,
        answer,
        encode(follow),
        framework,
        published,
        source,
        enabled
    )

    with db():
        if qid:
            db().execute(
                """
                UPDATE questions
                SET section=?,question=?,answer=?,
                    follow=?,framework=?,published=?,
                    source=?,enabled=?
                WHERE id=?
                """,
                values + (qid,)
            )

        else:
            db().execute(
                """
                INSERT INTO questions(
                    section,question,answer,follow,
                    framework,published,source,enabled
                )
                VALUES (?,?,?,?,?,?,?,?)
                """,
                values
            )

    flash("題目已成功儲存。")

    return redirect("/admin/questions", 303)


@app.post("/admin/questions/<int:qid>/<op>")
def question_action(qid, op):
    require_admin()

    with db():
        if op == "toggle":
            db().execute(
                """
                UPDATE questions
                SET enabled=1-enabled
                WHERE id=?
                """,
                (qid,)
            )

        elif op == "delete":
            db().execute(
                "DELETE FROM questions WHERE id=?",
                (qid,)
            )

        else:
            abort(400)

    return redirect("/admin/questions", 303)


# ============================================================
# AI QUESTION GENERATION
# ============================================================

@app.post("/admin/questions/autogen")
def generate_questions():
    require_admin()

    if not OPENAI_API_KEY:
        abort(400, "未設定AI功能。")

    section = request.form.get("section", "")

    count = request.form.get(
        "count", 3, type=int
    )

    if section not in SECTIONS or section == "news":
        abort(400, "請選擇有效分區。")

    count = max(1, min(5, count))

    existing = [
        row["question"]
        for row in all_rows(
            """
            SELECT question FROM questions
            WHERE section=? LIMIT 60
            """,
            (section,)
        )
    ]


    prompt = f"""
Generate {count} original mock selection interview questions
for candidates applying to become an Inspector of Customs
and Excise in Hong Kong.

Write in Traditional Chinese using natural Hong Kong Cantonese.

Interview section: {SECTIONS[section]}.

Section guidance:

intro:
Self-introduction, motivation, transferable experience,
leadership potential and personal development.

personal:
Career choices, Customs Inspector motivation, academic
background, shift work, integrity, resilience, responsibility,
communication and teamwork.

situation:
Supervisory judgement, staff management, customer complaints,
workplace disagreements, public service, confidentiality,
professional conduct and responsible escalation.

department:
Hong Kong Customs responsibilities, consumer protection,
intellectual property, legitimate trade, public education,
revenue protection and digital public services.

national:
Greater Bay Area development, national economic development,
international trade cooperation, public responsibilities
and Hong Kong's role as a trading centre.

Each model answer should:

- Directly answer the question.
- Use a realistic, well-organised interview format.
- Demonstrate Inspector-level judgement where appropriate.
- Include a practical example or explanation.
- Avoid pretending that fictional personal experiences
  belong to the candidate.
- Include three meaningful follow-up questions.
- Include a structured thinking framework.
- Avoid invented statistics, officials, legal powers,
  penalties, current events and internal procedures.
- Keep enforcement topics at the level of public duties,
  ethics and professional judgement.
- Do not provide tactical enforcement instructions,
  weapon handling advice, evasion methods or sensitive
  operational details.

Return only a valid JSON object:

{{
    "questions": [
        {{
            "question": "面試問題",
            "answer": "詳細參考答案",
            "follow": [
                "延伸追問一",
                "延伸追問二",
                "延伸追問三"
            ],
            "framework": "思考框架"
        }}
    ]
}}

Avoid repeating the following existing questions:

{encode(existing)}
"""

    payload = {
        "model": OPENAI_MODEL,
        "messages": [
            {
                "role": "user",
                "content": prompt
            }
        ],
        "response_format": {
            "type": "json_object"
        }
    }

    api_request = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=encode(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + OPENAI_API_KEY,
            "Content-Type": "application/json"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            api_request,
            timeout=25
        ) as result:
            response = json.loads(result.read())

        content = response["choices"][0]["message"]["content"]

        generated = json.loads(content)["questions"]

        if not isinstance(generated, list):
            raise ValueError("Invalid question list.")

        saved = 0

        with db():
            for item in generated[:count]:
                if not isinstance(item, dict):
                    continue

                question = str(
                    item.get("question") or ""
                ).strip()

                answer = str(
                    item.get("answer") or ""
                ).strip()

                if not question or not answer:
                    continue

                if one(
                    """
                    SELECT 1 FROM questions
                    WHERE section=? AND question=?
                    """,
                    (section, question)
                ):
                    continue

                db().execute(
                    """
                    INSERT INTO questions(
                        section,question,answer,follow,
                        framework,enabled
                    )
                    VALUES (?,?,?,?,?,0)
                    """,
                    (
                        section,
                        question,
                        answer,
                        encode(parse_follow(
                            item.get("follow")
                        )),
                        str(item.get("framework") or "")
                    )
                )

                saved += 1

        flash(
            f"已生成 {saved} 題草稿，請核實後啟用。"
        )

    except Exception:
        app.logger.exception(
            "AI question generation failed."
        )

        flash("AI生成失敗，請檢查模型設定及API服務。")

    return redirect("/admin/questions", 303)


# ============================================================
# ADMIN GRADING
# ============================================================

@app.get("/admin/responses")
def admin_responses():
    require_admin()

    rows = all_rows(
        """
        SELECT r.*,u.name AS uname
        FROM responses r
        JOIN users u ON u.id=r.uid
        ORDER BY r.updated DESC
        LIMIT 300
        """
    )

    results = []

    for row in rows:
        item = dict(row)

        if not item["question_text"]:
            run = one(
                """
                SELECT cards FROM runs
                WHERE uid=? AND start=?
                """,
                (row["uid"], row["run_start"])
            )

            if run:
                try:
                    cards = json.loads(run["cards"])

                    item["question_text"] = (
                        cards[row["card_idx"]]["question"]
                    )

                except (
                    ValueError,
                    IndexError,
                    TypeError,
                    KeyError
                ):
                    pass

        results.append(item)

    return page("""
    <h1>批改用戶答案</h1>

    <a href="/admin">← 返回管理介面</a>

    {% for r in rows %}
    <article>

        <small>
            {{ r.uname }} ·
            {{ r.updated|hktime }} ·
            第 {{ r.card_idx+1 }} 題
        </small>

        <h2>
            {{ r.question_text or '舊題目記錄未能取得' }}
        </h2>

        {% if r.text %}
            <p class="pre">{{ r.text }}</p>
        {% endif %}

        {% if r.audio_file %}
            <audio controls src="/audio/{{ r.id }}"></audio>
        {% endif %}

        <form method="post"
              action="/admin/responses/{{ r.id }}/score">

            {{ token() }}

            <label>
                評分（0至100）
                <input type="number" name="score"
                    min="0" max="100"
                    value="{{ r.score if r.score is not none else '' }}">
            </label>

            <label>
                評語
                <textarea name="comment"
                    rows="5">{{ r.comment }}</textarea>
            </label>

            <button>儲存評分</button>
        </form>

        {{ action(
            '/admin/responses/' ~ r.id ~ '/clear',
            '清除評分'
        ) }}

        <form method="post"
            action="/admin/responses/{{ r.id }}/delete"
            onsubmit="return confirm('確定刪除此答案？')">

            {{ token() }}

            <button class="danger">刪除答案</button>
        </form>
    </article>

    {% else %}
        <article>目前沒有用戶答案。</article>
    {% endfor %}
    """, rows=results)


@app.post("/admin/responses/<int:rid>/<op>")
def grade_response(rid, op):
    admin_user = require_admin()

    row = one(
        "SELECT * FROM responses WHERE id=?",
        (rid,)
    )

    if not row:
        abort(404)

    with db():
        if op == "score":
            raw = request.form.get(
                "score", ""
            ).strip()

            score = None

            if raw:
                try:
                    score = int(raw)
                except ValueError:
                    abort(400, "分數格式不正確。")

                if not 0 <= score <= 100:
                    abort(400, "分數必須為0至100。")

            comment = request.form.get(
                "comment", ""
            ).strip()[:4000]

            db().execute(
                """
                UPDATE responses
                SET score=?,comment=?,
                    scored_by=?,scored_at=?
                WHERE id=?
                """,
                (
                    score,
                    comment,
                    admin_user["id"],
                    time.time(),
                    rid
                )
            )

        elif op == "clear":
            db().execute(
                """
                UPDATE responses
                SET score=NULL,
                    comment='',
                    scored_by=NULL,
                    scored_at=NULL
                WHERE id=?
                """,
                (rid,)
            )

        elif op == "delete":
            db().execute(
                "DELETE FROM responses WHERE id=?",
                (rid,)
            )

        else:
            abort(400)

    if op == "delete" and row["audio_file"]:
        path = (
            AUDIO_DIR
            / str(row["uid"])
            / Path(row["audio_file"]).name
        )

        path.unlink(missing_ok=True)

    flash("答案記錄已更新。")

    return redirect("/admin/responses", 303)


# ============================================================
# ERROR PAGES
# ============================================================

@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(413)
@app.errorhandler(429)
@app.errorhandler(503)
def error_page(error):
    message = error.description

    if error.code == 413:
        message = (
            "檔案太大。示範影片上限100MB，"
            "其他上載檔案上限15MB。"
        )

    return page("""
    <article>
        <h1>未能完成操作</h1>

        <p>{{ message }}</p>

        <a class="btn" href="/">返回首頁</a>
    </article>
    """, message=message), error.code


@app.errorhandler(500)
def server_error(error):
    return page("""
    <article>
        <h1>系統暫時未能完成操作</h1>

        <p>
            請稍後再試。
            如問題持續，請聯絡管理員。
        </p>

        <a class="btn" href="/">返回首頁</a>
    </article>
    """), 500


@app.get("/health")
def health():
    one("SELECT 1")

    return {
        "status": "ok",
        "version": "3.0"
    }


# ============================================================
# START APPLICATION
# ============================================================

if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))

    app.run(
        host="0.0.0.0",
        port=port,
        debug=False
    )
