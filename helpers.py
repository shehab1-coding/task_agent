# -*- coding: utf-8 -*-
"""Shared helpers — extracted from app.py in the Blueprint split
(2026-12-11, stage 1). Everything here is used by more than one route
group; app.py re-exports these names so existing references keep
working while route groups move into blueprints/.
"""
import hashlib
import json
import os
import re

from flask import jsonify, session

APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"

import agent_tools
import faculties
from curriculum import ALL_PROGRAMS, SPECIALIZATIONS
import route_common
import route_lookup
from models import (AdminAccount, AdminData, AttendanceRecord, AuditLog,
                    Course, CourseContent,
                    DeletedAccountNotice, FacultyAttendanceRule,
                    CoursePrerequisite, FacultyDate, Notification,
                    PasswordResetCode, UploadDraft, User,
                    Enrollment, LoginLock,
                    FacultySubscription, PlatformConnection,
                    StudentProfile, db, get_site_setting)

def _dedup(seq):
    """Order-preserving dedupe. Prerequisite rows can repeat the same
    prereq for one course (duplicate source rows), and every list built
    from them — above all «متطلبات سابقة ناقصة» — showed it twice
    (GEN002، GEN002). All prereq-code lists go through here."""
    return list(dict.fromkeys(seq))

def self_registration_open():
    """سياسة الدخول: True = التسجيل الذاتي مفتوح (الوضع الافتراضي/التجريبي).
    False = وضع الجامعة المتعاقدة: الدخول بحساب الجامعة (SSO) فقط."""
    return get_site_setting("self_registration_open", "true") != "false"

def record_is_official():
    """Review note 6: in the contracted-university mode (self-registration
    closed) the student's academic record is OFFICIAL data received from the
    university platform — the student cannot add/edit/delete grades by hand.
    In the open mode the record is trial data entered by the student himself,
    and the UI labels it as such."""
    return not self_registration_open()

RECORD_OFFICIAL_MSG = ("السجل الأكاديمي في هذا التشغيل رسمي ومُستلم من منصة "
                       "الجامعة، ولا يمكن تعديله يدوياً. عند وجود خطأ في "
                       "بياناتك تواصل مع إدارة الكلية أو مرشدك الأكاديمي.")

PLATFORM_NOT_CONNECTED_MSG = ("الدخول بحساب الجامعة غير مفعّل حالياً — "
                              "لا توجد منصة جامعة مربوطة بهذا النظام بعد.")

def connected_platforms():
    """Slugs of universities with an active platform connection."""
    try:
        return [c.university for c in
                PlatformConnection.query.filter_by(is_active=True).all()
                if c.university]
    except Exception:
        return []

def platform_connected(slug=None):
    plats = connected_platforms()
    return (slug in plats) if slug else bool(plats)

_EMAIL_RX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_ARABIC_RX = re.compile(r"[\u0600-\u06FF]")

_LATIN_RX = re.compile(r"[A-Za-z]")

def validate_username(value):
    if len((value or "").strip()) < 4:
        return "اسم المستخدم يجب أن يكون 4 أحرف على الأقل"
    return None

def validate_password(value):
    v = value or ""
    if len(v) < 8:
        return "كلمة المرور يجب أن تكون 8 أحرف على الأقل"
    if not re.search(r"[A-Za-z\u0600-\u06FF]", v) or not re.search(r"[0-9]", v):
        return "كلمة المرور يجب أن تحتوي على حروف وأرقام معاً"
    return None

def validate_email(value):
    """None when valid OR empty (callers that require an email check that)."""
    v = (value or "").strip()
    if v and not _EMAIL_RX.match(v):
        return "صيغة البريد الإلكتروني غير صحيحة"
    return None

def validate_english_text(value, field="هذا الحقل"):
    if value and _ARABIC_RX.search(value):
        return f"{field} يجب أن يُكتب بالإنجليزية فقط"
    return None

def validate_arabic_text(value, field="هذا الحقل"):
    if value and _LATIN_RX.search(value):
        return f"{field} يجب أن يُكتب بالعربية فقط"
    return None

def mail_configured():
    return all(os.environ.get(k) for k in
               ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))

def send_mail(to_addr, subject, body):
    """Send one plain-text email via the env-configured SMTP account.
    Raises on failure — callers surface the failure honestly."""
    import smtplib
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["From"] = os.environ.get("SMTP_FROM") or os.environ["SMTP_USER"]
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(os.environ["SMTP_HOST"],
                      int(os.environ.get("SMTP_PORT", "587")),
                      timeout=20) as smtp:
        if os.environ.get("SMTP_TLS", "1") != "0":
            smtp.starttls()
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)
    return True

def _sha256_hex(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()

# ---- Forgot-password email codes (2026-12-18) ----
# One discipline for students and DB admin accounts: 6-digit code,
# hash-only storage, 10-minute expiry, 5 attempts, 60s resend cooldown,
# one-time use. Callers always answer with the same neutral message so
# the response never reveals whether an email is registered.
RESET_CODE_TTL_MINUTES = 10
RESET_CODE_MAX_ATTEMPTS = 5
RESET_CODE_COOLDOWN_SECONDS = 60
RESET_CODE_NEUTRAL_MSG = ("لو البريد الإلكتروني مسجل في النظام، هيوصلك كود "
                          "من 6 أرقام خلال دقائق — اكتبه لتعيين كلمة مرور جديدة.")


def issue_password_reset_code(account_kind, account_id, email):
    """Create + email a fresh reset code. Returns the raw code in dev
    (no SMTP, non-production) for local testing, else None. Returns
    False when the resend cooldown is still running (nothing sent)."""
    import secrets as _secrets
    from datetime import datetime, timedelta
    email = (email or "").strip().lower()
    last = PasswordResetCode.query.filter_by(
        account_kind=account_kind, account_id=account_id).order_by(
        PasswordResetCode.id.desc()).first()
    if last and (datetime.utcnow() - last.created_at).total_seconds() \
            < RESET_CODE_COOLDOWN_SECONDS:
        return False
    code = f"{_secrets.randbelow(1000000):06d}"
    PasswordResetCode.query.filter_by(
        account_kind=account_kind, account_id=account_id,
        used_at=None).update({"used_at": datetime.utcnow()})
    db.session.add(PasswordResetCode(
        account_kind=account_kind, account_id=account_id, email=email,
        code_hash=_sha256_hex(code),
        expires_at=datetime.utcnow()
        + timedelta(minutes=RESET_CODE_TTL_MINUTES)))
    db.session.commit()
    text = (f"كود استعادة كلمة المرور في المرشد الأكاديمي الذكي هو:\n\n"
            f"{code}\n\n"
            f"الكود صالح لمدة {RESET_CODE_TTL_MINUTES} دقائق ويُستخدم مرة واحدة. "
            "إن لم تطلب استعادة كلمة المرور، تجاهل هذه الرسالة وستظل "
            "كلمة مرورك كما هي.")
    if mail_configured():
        try:
            send_mail(email, "كود استعادة كلمة المرور — المرشد الأكاديمي الذكي",
                      text)
        except Exception as e:
            print(f"[reset-code] SMTP send failed: {e}", flush=True)
        return None
    if not IS_PRODUCTION:
        return code
    return None


def check_password_reset_code(account_kind, account_id, code):
    """(ok, error) — consumes the code on success, counts attempts."""
    from datetime import datetime
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    # Arabic-Indic digits typed on Arabic keyboards
    code = code.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if len(code) != 6:
        return False, "اكتب كود الاستعادة المكوّن من 6 أرقام الذي وصلك على البريد الإلكتروني"
    row = PasswordResetCode.query.filter_by(
        account_kind=account_kind, account_id=account_id,
        used_at=None).order_by(PasswordResetCode.id.desc()).first()
    if not row:
        return False, "اطلب كود الاستعادة أولاً"
    if row.expires_at < datetime.utcnow():
        return False, "انتهت صلاحية الكود — اطلب كوداً جديداً"
    if (row.attempts or 0) >= RESET_CODE_MAX_ATTEMPTS:
        return False, "محاولات كثيرة خاطئة — اطلب كوداً جديداً"
    if _sha256_hex(code) != row.code_hash:
        row.attempts = (row.attempts or 0) + 1
        db.session.commit()
        return False, "الكود غير صحيح — تأكد منه وحاول مرة أخرى"
    row.used_at = datetime.utcnow()
    db.session.commit()
    return True, ""

def _admin_chunks(faculty_slug):
    """Admin-added facts for THIS faculty only, as searchable passages.
    2026-12-11 scope audit (items 23/27): legacy rows with no faculty are
    unscoped and must never reach every faculty — they are not served."""
    if not faculty_slug:
        return []
    try:
        return [f"{r.key}: {r.value}" for r in
                AdminData.query.filter_by(faculty=faculty_slug)
                .order_by(AdminData.created_at.asc()).all()]
    except Exception:
        return []

def _course_content_chunks(faculty_slug):
    """Published per-course content of THIS faculty only (item 2), split
    into searchable passages tagged with the course code. Drafts are
    never included. Other faculties' content cannot leak through here
    because the query is faculty-scoped."""
    if not faculty_slug:
        return []
    try:
        rows = (CourseContent.query
                .filter_by(faculty=faculty_slug, status="published")
                .filter(CourseContent.course_code != "")
                .order_by(CourseContent.course_code, CourseContent.id).all())
    except Exception:
        return []
    out = []
    for r in rows:
        body = (r.body or "").strip()
        if not body:
            continue
        head = f"[محتوى مقرر {r.course_code}]"
        if r.title:
            head += f" {r.title}"
        # split long material into ~900-char passages on paragraph bounds
        buf = ""
        for para in body.split("\n"):
            para = para.strip()
            if not para:
                continue
            if len(buf) + len(para) > 900 and buf:
                out.append(head + "\n" + buf)
                buf = para
            else:
                buf = (buf + "\n" + para) if buf else para
        if buf:
            out.append(head + "\n" + buf)
    return out

def _bot_chunks(faculty_slug):
    """Everything extra the bot may retrieve for one faculty: its faculty
    info/updates + its published course content. Single seam so student
    and visitor bots stay identically scoped (items 23/29)."""
    return _admin_chunks(faculty_slug) + _course_content_chunks(faculty_slug)

TERM_LABELS = {"fall": "فصل الخريف", "spring": "فصل الربيع",
               "summer": "الفصل الصيفي"}

def next_term_for(profile, want_summer=False):
    """Item 13: the system determines the next term from the student's
    current term — the student never picks the term type. Summer is an
    option ONLY when the current term is spring. Returns dict with
    current_term, next_term, next_term_label, summer_option (bool),
    needs_current_term (True when the student has not recorded it)."""
    cur = (getattr(profile, "current_term", "") or "").strip().lower()
    if cur not in TERM_LABELS:
        return {"current_term": "", "current_term_label": "",
                "next_term": "", "next_term_label": "",
                "summer_option": False, "needs_current_term": True}
    if cur == "fall":
        nxt, summer_option = "spring", False
    elif cur == "spring":
        nxt = "summer" if want_summer else "fall"
        summer_option = True
    else:  # summer -> fall
        nxt, summer_option = "fall", False
    return {"current_term": cur, "current_term_label": TERM_LABELS[cur],
            "next_term": nxt, "next_term_label": TERM_LABELS[nxt],
            "summer_option": summer_option, "needs_current_term": False}

def delete_student_account_rows(user):
    """Item 11/24: permanently delete a student account and every row it
    owns. Caller handles confirmation/backup/audit discipline."""
    from models import (AdvisorNote, Chat, ConversationSummary,
                        EmailVerificationToken, MemoryNote, QuizGrade,
                        ReviewRequest, UnmatchedQuestion, WarningNotice)
    for model in (Chat, StudentProfile, ReviewRequest, UnmatchedQuestion,
                  QuizGrade, WarningNotice, AttendanceRecord, Notification,
                  AdvisorNote, EmailVerificationToken, MemoryNote,
                  ConversationSummary, Enrollment):
        model.query.filter_by(user_id=user.id).delete(
            synchronize_session=False)
    db.session.delete(user)
    db.session.commit()

def _names_a_course(message):
    """True when the message names a course of any active faculty (so it is about the faculty)."""
    try:
        return any(route_lookup.find_courses(message, f["slug"]) for f in faculties.active_list())
    except Exception:
        return False

_COMMON_TOKENS = {faculties.normalize(w) for w in (
    "سلام اهلا هلا مرحبا صباح مساء شكرا تسلم جميل خلاص فهمت وصلت اوكي "
    "عظيم ممتاز رائع ينور عامل ازيك هاي تمام ماشي حاضر نعم "
    "ايوه لا هو هي انا انت ايه مين امتى ازاي ليه كام فين عندي ممكن ينفع "
    "عايز عاوز بعد اذنك لو سمحت معلش طيب يلا كنترول شؤون شئون طلاب كلية "
    "كليه جامعة جامعه دكتور معيد سكشن محاضرة محاضره نتيجة نتيجه شهادة "
    "شهاده مصاريف رسوم دفع تقديم قبول تنسيق مكتبة مكتبه سكن مدينة جامعية "
    "معنى ملهاش مالوش كلام حاجة حاجه حاجات شيء كده كدة ده دي دول دلوقتي "
    "النهارده امبارح بكره عشان علشان بس قوي خالص يعني طبعا اكيد لازم "
    "المفروض عادي جديد قديم كبير صغير كويس حلو صعب سهل مهم فاهم قصدي قصدك "
    "فيه في من على عن الى أنشطة انشطة رحلات رياضة اتحاد فريق نادي مسابقات "
    "حفلات مؤتمرات تدريب مشروع تخرج مادة مواد مقرر مقررات درجة درجات معدل "
    "حضور غياب امتحان امتحانات جدول تسجيل ساعات ساعة ترم فصل سنة مستوى "
    "hi hello hey thanks thank please ok okay bye yes no what how when "
    "where who why can could should is are the my me i you and or in on "
    "at to for of this that it".split())}

CLARIFY_REPLY = "قصدك إيه؟ ممكن توضح سؤالك؟"

_SMALLTALK = [
    ("salam", re.compile(
        r"(السلام عليكم|سلام عليكم|(?<![ء-ي])السلام(?![ء-ي])|(?<![ء-ي])سلام(?![ء-ي]))"),
     "وعليكم السلام. تفضّل بسؤالك عن دراستك أو لائحة كليتك."),
    ("greeting", re.compile(
        r"(اهلا وسهلا|(?<![ء-ي])اهلا(?![ء-ي])|(?<![ء-ي])هلا(?![ء-ي])|مرحبا|(?<![ء-ي])هاي(?![ء-ي])|صباح الخير|صباح النور|"
        r"مساء الخير|مساء النور|\bhello\b|\bhi\b|\bhey\b)"),
     "أهلاً بك. تفضّل بسؤالك عن دراستك أو لائحة كليتك."),
    ("howru", re.compile(
        r"(عامل ايه|عامل اي|ازيك|ازي حضرتك|اخبارك|عاملين ايه)"),
     "بخير، شكراً لك. كيف يمكنني مساعدتك في دراستك أو كليتك؟"),
    ("thanks", re.compile(
        r"(شكرا|متشكر|تسلم|مشكور|الله ينور|جزاك الله|الف شكر|"
        r"\bthanks?\b|\bthank you\b)"),
     "العفو. هل تحتاج إلى مساعدة أخرى؟"),
    ("bye", re.compile(
        r"(مع السلامه|(?<![ء-ي])باي(?![ء-ي])|الى اللقاء|\bgoodbye\b|\bbye\b)"),
     "مع السلامة! بالتوفيق في دراستك."),
]

# Pure acknowledgement («تمام»، «ماشي»، «حلو») and thanks tokens. A
# message made ONLY of these (+ filler) is conversation, never a course
# reference — «ماشي تسلم» fuzzy-matched «ماشين» and got AI216 course
# data instead of «العفو» (live bug 2026-12-12).
_ACK_TOKENS = {"تمام", "ماشي", "حلو", "جميل", "كويس", "عظيم", "رائع",
               "ممتاز", "خلاص", "فهمت", "وصلت", "اوكي", "حاضر", "طيب",
               "ok", "okay", "nice", "great", "good", "cool", "perfect"}
_THANKS_TOKENS = {"تسلم", "شكرا", "متشكر", "مشكور", "متشكرين", "مشكورين",
                  "ينور", "الله", "جزاك", "خيرا", "الف", "جزيلا", "ايدك",
                  "thanks", "thank", "you"}
_ACK_FILLER = {"جدا", "اوي", "قوي", "كده", "كدا", "الحال", "والله",
               "فعلا", "بجد", "يا", "باشا", "معلم", "اوى"}
_ACK_REPLY = "تمام. هل تحتاج إلى مساعدة أخرى؟"
_THANKS_REPLY = "العفو. هل تحتاج إلى مساعدة أخرى؟"


def _pure_ack_reply(q):
    """Reply when every token is acknowledgement/thanks/filler, else None."""
    tokens = re.findall(r"[^\W_]+", q, flags=re.UNICODE)
    if not tokens or len(tokens) > 5:
        return None
    if not all(t in _ACK_TOKENS or t in _THANKS_TOKENS or t in _ACK_FILLER
               for t in tokens):
        return None
    if any(t in _THANKS_TOKENS for t in tokens):
        return _THANKS_REPLY
    if any(t in _ACK_TOKENS for t in tokens):
        return _ACK_REPLY
    return None


def _smalltalk_reply(message):
    """A warm short reply when the WHOLE message is a greeting / thanks /
    farewell, else None. A greeting attached to a real question («السلام
    عليكم، كام ساعة التخرج؟») is NOT small talk — the question routes
    normally (it is academic, so the gibberish gate never sees it either).
    """
    text = (message or "").strip()
    if not text:
        return None
    if route_common.is_academic(text) or route_common.is_personal(text):
        return None
    if faculties.detect(text):
        return None
    q = route_common.norm(text)
    # pure thanks/acknowledgement wins over any fuzzy course match
    pure = _pure_ack_reply(q)
    if pure:
        return pure
    if _names_a_course(text):
        return None
    if len(q.split()) > 6:
        return None
    for _kind, rx, reply in _SMALLTALK:
        if rx.search(q):
            return reply
    return None

# Topics wholly outside study/university life. Deterministic guard before
# Gemini (live screenshot 2026-12-18: clothing colours for a warm skin
# undertone got a long personal fashion answer). Conservative phrases
# only; study/scientific context (a course/project about games, database
# relationships, skin in biology...) is never refused here, and general
# scientific concepts still reach the model as agreed.
_OFF_TOPIC = re.compile(
    r"(اندرتون|لون اللبس|الوان اللبس|ألوان اللبس|البس ايه|ألبس إيه|"
    r"موضه|فستان|مكياج|ميكب|تسريحه شعر|صبغه شعر|عطر يناسب|"
    r"علاقه عاطفيه|حبيبي|حبيبتي|خطيبي|خطيبتي|جوزي|مراتي|"
    r"اتجوز|الجواز|الزواج|ابراج|برج الحمل|برج الثور|حظك اليوم|"
    r"فيلم جديد|مسلسل|اغنيه|أغنية|ماتش|مباراه كوره|مباراة كرة|"
    r"وصفه اكل|وصفة أكل|طريقه عمل الاكل|مطعم حلو|"
    r"skin undertone|what (?:color|colour) (?:clothes|outfit)|"
    r"what should i wear|fashion advice|makeup|hairstyle|"
    r"boyfriend|girlfriend|dating advice|relationship advice|"
    r"horoscope|movie recommendation|song recommendation|"
    r"football match|recipe for|restaurant recommendation)",
    re.IGNORECASE)
_OFF_TOPIC_STUDY_CONTEXT = re.compile(
    r"(ماده|مقرر|مشروع|بحث|دراسه|جامعه|كليه|برمجه|خوارزمي|"
    r"ذكاء اصطناعي|تعلم الاله|قاعده بيانات|احياء|بيولوجي|"
    r"course|project|research|study|university|faculty|programming|"
    r"algorithm|machine learning|database|biology)",
    re.IGNORECASE)


def _off_topic_reply(message, lang=None, visitor=False):
    """Short formal refusal for clearly non-academic topics, else None."""
    q = route_common.norm(message or "")
    if not q or not _OFF_TOPIC.search(q):
        return None
    if _OFF_TOPIC_STUDY_CONTEXT.search(q):
        return None
    if (lang or route_common.detect_lang(message)) == "en":
        if visitor:
            return ("Sorry, I am an academic advisor and cannot help with "
                    "topics outside study and university matters. I can "
                    "help with this faculty's courses, regulations and "
                    "admission.")
        return ("Sorry, I am an academic advisor and cannot help with "
                "topics outside study and university matters. I can help "
                "with your courses, regulations, registration and study "
                "plan.")
    if visitor:
        return ("عذراً، أنا مرشد أكاديمي ولا أستطيع المساعدة في موضوعات "
                "خارج الدراسة والجامعة. يمكنني مساعدتك في مواد الكلية "
                "ولائحتها والتقديم لها.")
    return ("عذراً، أنا مرشد أكاديمي ولا أستطيع المساعدة في موضوعات خارج "
            "الدراسة والجامعة. يمكنني مساعدتك في المواد واللائحة والتسجيل "
            "وخطتك الدراسية.")


def _is_gibberish(message):
    """True when the message carries no recognizable word at all."""
    text = (message or "").strip()
    if not text:
        return False
    if route_common.is_academic(text) or route_common.is_personal(text):
        return False
    if faculties.detect(text):
        return False
    if _names_a_course(text):
        return False
    tokens = [t for t in re.findall(r"[^\W_]+", route_common.norm(text),
                                    flags=re.UNICODE)
              if len(t) >= 2 or t.isdigit()]
    if not tokens:
        return True   # only punctuation / symbols / single letters

    def _known(t):
        # «الكليه» / «ورحلات» must match «كليه» / «رحلات»: strip the
        # definite article and the conjunction before the lookup, or a
        # normal question («فيه أنشطة طلابية ورحلات في الكلية؟») reads as
        # keyboard mash (live RAG audit 2026-12-10).
        if t in _COMMON_TOKENS or t.isdigit():
            return True
        bare = t[2:] if t.startswith("ال") and len(t) > 3 else t
        if bare in _COMMON_TOKENS:
            return True
        if bare.startswith("و") and len(bare) > 2 \
                and bare[1:] in _COMMON_TOKENS:
            return True
        # Owner's rule (2026-12-10): «قصدك إيه؟» is ONLY for wrong or
        # random letters. Anything that looks like a real Arabic word
        # (3+ letters carrying a vowel letter ا/و/ي — «ذكاء»، «اصطناعي»،
        # «تخصصي») is intelligible input: it passes to the router and
        # Gemini, which handle it gracefully. Latin keyboard mash
        # («asdfghjkl») has no such pass and still clarifies.
        if len(bare) >= 3 and re.search(r"[؀-ۿ]", bare) \
                and any(c in bare for c in "اوي"):
            return True
        return False

    return not any(_known(t) for t in tokens)
def get_or_create_profile(user_id):
    profile = StudentProfile.query.filter_by(user_id=user_id).first()
    if not profile:
        profile = StudentProfile(user_id=user_id)
        db.session.add(profile)
        db.session.commit()
    return profile

def _grade_points(slug):
    """Grade scale of one faculty (its config over documented defaults)."""
    return faculties.academic_rules(slug)["grade_points"]

def recalculate_progress(user_id):
    """يحسب الـ GPA والساعات المكتملة من درجات الطالب ويحدّث الملف"""
    profile = get_or_create_profile(user_id)
    enrollments = Enrollment.query.filter_by(user_id=user_id).all()
    # Official rule (Guide pp. 36-37): F/ABS/FF count as 0.0 in the GPA until the
    # course is retaken (then only the latest grade counts, capped at B=3.0).
    # P / W / I are excluded from the GPA entirely; passed courses count hours.
    gpa_rows = [e for e in enrollments if e.grade in _grade_points(profile.faculty)]
    passed   = [e for e in enrollments if e.status == "passed"]
    total_hours = sum(e.course.credit_hours for e in passed if e.course)
    gpa_hours   = sum(e.course.credit_hours for e in gpa_rows if e.course)
    total_points = sum((e.points or 0.0) * e.course.credit_hours for e in gpa_rows if e.course)
    profile.gpa = round(total_points / gpa_hours, 2) if gpa_hours else 0.0
    profile.credit_hours_completed = total_hours
    # R2-9: keep the stored column in sync with the derived value so
    # every consumer (admin lists, exports, bot context) reads the
    # record-derived count, not a stale manually typed one.
    profile.semesters_completed = profile.derived_semesters_completed()
    db.session.commit()
    return profile

def _demo_content_visible():
    """Demo university/faculties are public only in demo/dev runs
    (SEED_DEMO=1 or non-production). Production must never offer them —
    the file registry ships them for local demos, so filter here, at the
    public surface."""
    return os.environ.get("SEED_DEMO", "0") == "1" or \
        os.environ.get("APP_ENV", "") != "production"

def _student_branding():
    """v16 note 1: the logged-in student's OWN university (Arabic + English
    names) — from his account/imported record. Guests and students without
    a faculty get NO university name at all."""
    uid = session.get("user_id")
    if not uid:
        return {"university": "", "university_name": "",
                "university_name_en": ""}
    profile = StudentProfile.query.filter_by(user_id=uid).first()
    if not profile or not profile.faculty:
        return {"university": "", "university_name": "",
                "university_name_en": ""}
    d = profile.to_dict()
    uni_slug = d.get("university") or ""
    uni_en = ""
    u = faculties.university(uni_slug) if uni_slug else None
    if u:
        uni_en = u.get("name_en") or ""
    return {"university": uni_slug,
            "university_name": d.get("university_name") or "",
            "university_name_en": uni_en}
TOMBSTONE_MAX_DAYS = int(os.environ.get("TOMBSTONE_MAX_DAYS", "30"))

RETENTION_DEFAULT_DAYS = int(os.environ.get(
    "SUBSCRIPTION_RETENTION_DAYS", "90"))

def _subscription_row(university, faculty):
    """The latest subscription row for one faculty (or None)."""
    if not faculty:
        return None
    q = FacultySubscription.query.filter_by(faculty=faculty)
    if university:
        q = q.filter_by(university=university)
    return q.order_by(FacultySubscription.id.desc()).first()

def _faculty_registration_closed(faculty):
    """Comment 3+9: self-registration for a faculty is refused while its
    real subscription is active AND throughout the retention window after
    it ends. It reopens only after the final purge (status 'ended')."""
    if not faculty:
        return False
    row = _subscription_row(faculties.university_of_faculty(faculty),
                            faculty)
    return bool(row and (row.status or "active") in ("active", "retention"))

def _purge_expired_tombstones():
    """Comment 3ز: a tombstone lives only until the deletion notice is
    delivered (login display, or the deletion email); a student who
    never returns must not leave data behind forever — hard cap."""
    from datetime import datetime, timedelta
    try:
        cutoff = datetime.utcnow() - timedelta(days=TOMBSTONE_MAX_DAYS)
        DeletedAccountNotice.query.filter(
            DeletedAccountNotice.deleted_at < cutoff).delete(
            synchronize_session=False)
        db.session.commit()
    except Exception:
        db.session.rollback()
DEMO_UNIVERSITY_SLUG = "demo_university"
LOGIN_MAX_FAILS = int(os.environ.get("LOGIN_MAX_FAILS", "5"))

LOGIN_LOCK_MINUTES = int(os.environ.get("LOGIN_LOCK_MINUTES", "15"))

def _lock_key(kind, username):
    return f"{kind}:{(username or '').strip().lower()}"

def _login_lock_response(kind, username):
    """A 429 response when this account key is currently locked, else None."""
    from datetime import datetime
    row = LoginLock.query.filter_by(key=_lock_key(kind, username)).first()
    if row and row.locked_until and row.locked_until > datetime.utcnow():
        mins = max(1, int((row.locked_until - datetime.utcnow()
                           ).total_seconds() // 60) + 1)
        return jsonify({"error": f"تم إيقاف محاولات الدخول لهذا الحساب مؤقتاً "
                                 f"بعد {LOGIN_MAX_FAILS} محاولات فاشلة — "
                                 f"حاول مرة أخرى بعد {mins} دقيقة",
                        "locked": True}), 429
    return None

def _login_failed(kind, username):
    from datetime import datetime, timedelta as _td
    key = _lock_key(kind, username)
    row = LoginLock.query.filter_by(key=key).first()
    if not row:
        row = LoginLock(key=key, fails=0)
        db.session.add(row)
    row.fails = (row.fails or 0) + 1
    if row.fails >= LOGIN_MAX_FAILS:
        row.locked_until = datetime.utcnow() + _td(minutes=LOGIN_LOCK_MINUTES)
        row.fails = 0
    db.session.commit()

def _login_succeeded(kind, username):
    row = LoginLock.query.filter_by(key=_lock_key(kind, username)).first()
    if row:
        row.fails = 0
        row.locked_until = None
        db.session.commit()

def _audit(action, target="", details=""):
    """Record a sensitive change with its actor and scope (note 41).
    Never raises — auditing must not break the action it records."""
    try:
        if session.get("is_admin"):
            actor = session.get("admin_username", "")
            kind = {"global": "owner"}.get(_admin_scope_type(),
                                           _admin_scope_type())
            fac = session.get("admin_faculty") or ""
            uni = session.get("admin_scope_id") or ""
            if kind in ("faculty", "advisor"):
                uni = faculties.university_of_faculty(fac) or ""
            elif kind == "owner":
                fac, uni = "", ""
        elif session.get("user_id"):
            actor, kind = session.get("username", ""), "student"
            prof = StudentProfile.query.filter_by(
                user_id=session["user_id"]).first()
            fac = (prof.faculty or "") if prof else ""
            uni = faculties.university_of_faculty(fac) or "" if fac else ""
        else:
            actor, kind, fac, uni = "system", "system", "", ""
        db.session.add(AuditLog(actor=actor, actor_kind=kind, action=action,
                                target=str(target)[:200],
                                details=str(details)[:500],
                                faculty=fac, university=uni))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"[audit] failed: {e}", flush=True)
def _admin_scope():
    """The faculty slug for a FACULTY/ADVISOR-scoped admin, else None.
    (University/global admins are handled via _allowed_faculties().)"""
    if session.get("admin_scope_type") in ("faculty", "advisor"):
        return session.get("admin_faculty") or None
    return None

def _admin_scope_type():
    """global (owner) | university | faculty | advisor"""
    return session.get("admin_scope_type") or "global"
def _notice_page(title, msg):
    return ("<!DOCTYPE html><html lang='ar' dir='rtl'><head>"
            "<meta charset='utf-8'><title>" + title + "</title></head>"
            "<body style='font-family:sans-serif;text-align:center;"
            "padding:60px 20px'><h2>" + title + "</h2><p>" + msg + "</p>"
            "<p><a href='/'>العودة إلى المرشد الأكاديمي</a></p>"
            "</body></html>")
def _course_category(course):
    if course.code.startswith("GEN"):
        return "University Requirements"
    if course.code.startswith("BAS"):
        return "Basic Science Requirements"
    progs = course.programs.split(",")
    if len(progs) >= len(ALL_PROGRAMS):
        return "Faculty Core Requirements"
    return SPEC_CAT_NAMES.get(progs[0], "Faculty Core Requirements")

def _program_courses(profile):
    spec = profile.specialization or "undecided"
    q = Course.query.order_by(Course.level, Course.semester, Course.code)
    if profile.faculty:
        q = q.filter_by(faculty=profile.faculty)
    out = []
    for c in q.all():
        progs = c.programs.split(",")
        if spec == "undecided":
            if len(progs) < len(ALL_PROGRAMS):
                continue  # undecided: only common (all-program) courses count
        elif spec not in progs:
            continue
        out.append(c)
    return out

def _build_student_report(profile, semester_type="fall"):
    """Assemble the printable student report from the EXISTING engines:
    progress (get_student_progress), next-term plan (plan_next_semester),
    early warnings (early_warnings) and the full graduation plan
    (plan_graduation). No planning logic is reimplemented here."""
    if semester_type not in ("fall", "spring", "summer"):
        semester_type = "fall"
    progress = agent_tools.get_student_progress(db, Enrollment, profile)
    next_plan = agent_tools.plan_next_semester(db, Course, Enrollment, profile, semester_type)
    warnings = agent_tools.early_warnings(db, Course, Enrollment, profile)
    grad = agent_tools.plan_graduation(db, Course, Enrollment, profile)

    total_hours = progress["total_hours_required"]
    done = progress["credit_hours_completed"]
    planned = next_plan["planned_hours"]
    cap = next_plan["max_hours_allowed"]
    return {
        "student": {
            "full_name": profile.full_name or "",
            "student_id": profile.student_id or "",
            "username": session.get("username", ""),
            "faculty": profile.faculty or "",
            "faculty_name": faculties.display_name(profile.faculty) if profile.faculty else "",
            "specialization": SPECIALIZATIONS.get(profile.specialization, profile.specialization),
            "level": progress["level"],
        },
        "progress": {
            "gpa": progress["gpa"],
            "hours_completed": done,
            "hours_remaining": max(0, total_hours - done),
            "total_hours_required": total_hours,
            "percent_complete": round(100.0 * done / total_hours, 1) if total_hours else 0,
            "semesters_completed": progress["semesters_completed"],
            "training_done": progress["training_done"],
        },
        "registration": {
            "semester_type": semester_type,
            "courses": next_plan["courses"],
            "planned_hours": planned,
            "max_hours_allowed": cap,
            "max_courses_allowed": next_plan["max_courses_allowed"],
            "within_cap": planned <= cap,
            "excess_hours": max(0, planned - cap),
            "on_probation": next_plan["on_probation"],
            "is_summer": semester_type == "summer",
            "summer_cap": faculties.academic_rules(profile.faculty)["registration"]["summer_max_hours"],
            "hours_remaining_after": next_plan["hours_remaining_after_plan"],
        },
        "warnings": warnings,
        "graduation_summary": {
            "semesters_count": grad["semesters_count"],
            "summers_count": grad["summers_count"],
            "total_terms": len(grad["semesters"]),
            "reaches_graduation": grad["reaches_graduation"],
            "projected_total_hours": grad["projected_total_hours"],
            "hours_remaining": grad["hours_remaining"],
            "milestones": grad["milestones"],
        },
    }

def _review_student_info(user_id):
    u = User.query.get(user_id)
    p = StudentProfile.query.filter_by(user_id=user_id).first()
    return {"username": u.username if u else "",
            "full_name": p.full_name if p else "",
            "student_id": p.student_id if p else "",
            "faculty": p.faculty if p else "",
            "specialization": (SPECIALIZATIONS.get(p.specialization, p.specialization)
                               if p else "")}

def _notify(user_id, kind, title, body):
    """Create an in-account notification (never breaks the caller's flow)."""
    try:
        db.session.add(Notification(user_id=user_id, kind=kind,
                                    title=title, body=body))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"[notify] failed: {e}", flush=True)

def _make_draft(owner_id, kind, faculty, payload):
    d = UploadDraft(owner_id=owner_id, kind=kind, faculty=faculty,
                    payload=json.dumps(payload, ensure_ascii=False))
    db.session.add(d)
    db.session.commit()
    return d

def _get_draft(draft_id, owner_id, kind):
    d = UploadDraft.query.get(draft_id)
    if not d or d.owner_id != owner_id or d.kind != kind:
        return None, None
    try:
        return d, json.loads(d.payload or "{}")
    except Exception:
        return d, {}

def _read_table_upload(file_storage):
    """Parse an uploaded .csv/.xlsx table -> (rows, error).
    Row keys are lower-cased header names; values are strings."""
    name = (file_storage.filename or "").lower()
    raw = file_storage.read()
    try:
        if name.endswith(".xlsx") or name.endswith(".xlsm"):
            import io as _io
            import openpyxl
            wb = openpyxl.load_workbook(_io.BytesIO(raw), data_only=True,
                                        read_only=True)
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            header = None
            out = []
            for r in rows_iter:
                if header is None:
                    header = [str(c).strip().lower() if c is not None else ""
                              for c in r]
                    continue
                if r is None or all(c is None for c in r):
                    continue
                out.append({header[i]: ("" if c is None else str(c).strip())
                            for i, c in enumerate(r) if i < len(header)})
            return out, None
        import csv, io as _io
        text = raw.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(_io.StringIO(text))
        if not reader.fieldnames:
            return None, "الملف فارغ أو غير مقروء"
        out = []
        for row in reader:
            out.append({(k or "").strip().lower():
                        (str(v).strip() if v is not None else "")
                        for k, v in row.items() if k})
        return out, None
    except Exception as e:
        return None, f"تعذر قراءة الملف: {e}"

def _extract_text_upload(file_storage):
    """Extract text from an uploaded .txt/.docx/.pdf -> (text, error).
    Word and text-PDF are read directly. An image-only PDF goes through
    OCR when a tesseract binary is available on the server; otherwise the
    error says so honestly (notes 35/43)."""
    name = (file_storage.filename or "").lower()
    raw = file_storage.read()
    try:
        if name.endswith(".docx"):
            import io as _io
            import docx
            doc = docx.Document(_io.BytesIO(raw))
            parts = [p.text for p in doc.paragraphs]
            for t in doc.tables:
                for row in t.rows:
                    parts.append(" | ".join(c.text for c in row.cells))
            return "\n".join(parts), None
        if name.endswith(".pdf"):
            import io as _io
            from pypdf import PdfReader
            reader = PdfReader(_io.BytesIO(raw))
            pages = [(p.extract_text() or "") for p in reader.pages]
            text = "\n".join(pages)
            if len(text.strip()) >= 20:
                return text, None
            # image-only PDF -> OCR attempt
            import shutil, subprocess, tempfile
            if not (shutil.which("tesseract") and shutil.which("pdftoppm")):
                return None, ("الملف PDF مصوّر (لا يحتوي نصاً قابلاً للقراءة) "
                              "ويحتاج محرك التعرف الضوئي OCR (tesseract) غير "
                              "المتوفر في هذا التشغيل. ثبّت tesseract على "
                              "الخادم، أو ارفع الملف بصيغة Word أو PDF نصي.")
            with tempfile.TemporaryDirectory() as td:
                pdf_path = os.path.join(td, "in.pdf")
                with open(pdf_path, "wb") as f:
                    f.write(raw)
                subprocess.run(["pdftoppm", "-png", "-r", "200", pdf_path,
                                os.path.join(td, "page")],
                               check=True, timeout=120)
                import pytesseract
                from PIL import Image
                texts = []
                for fn in sorted(os.listdir(td)):
                    if fn.endswith(".png"):
                        texts.append(pytesseract.image_to_string(
                            Image.open(os.path.join(td, fn)),
                            lang="ara+eng"))
                return "\n".join(texts), None
        text = raw.decode("utf-8-sig", errors="replace")
        return text, None
    except Exception as e:
        return None, f"تعذر قراءة الملف: {e}"

def _faculty_attendance_rules(faculty):
    """{session_type: rule dict} of the faculty's configured thresholds
    (v16 note 5c). Empty when the faculty admin has not configured any —
    in that case ONLY the regulation's 75% floor applies."""
    out = {}
    if faculty:
        for r in FacultyAttendanceRule.query.filter_by(faculty=faculty).all():
            out[r.session_type] = r.to_dict()
    return out

def _attendance_rows(user_id):
    """Per-course, per-session-type attendance (v16 note 5d: lectures and
    sections/labs counted separately) with the 75% regulation floor applied:
    rate + absences so far + how many MORE sessions the student can miss
    before his rate drops below 75%. When the faculty configured its own
    warning/deprivation thresholds, they are applied on top (warning field);
    no threshold is ever invented."""
    import math
    profile = StudentProfile.query.filter_by(user_id=user_id).first()
    rules = _faculty_attendance_rules(profile.faculty if profile else "")
    out = []
    for r in AttendanceRecord.query.filter_by(user_id=user_id) \
            .order_by(AttendanceRecord.course_code,
                      AttendanceRecord.session_type).all():
        held = r.sessions_held or 0
        att = r.sessions_attended or 0
        absent = max(0, held - att)
        rate = round(100.0 * att / held, 1) if held else 100.0
        absence_pct = round(100.0 - rate, 1) if held else 0.0
        remaining = max(0, math.floor(att / 0.75) - held) if held else 0
        stype = r.session_type or "lecture"
        rule = rules.get(stype) or {}
        warning = "none"
        if held > 0:
            if rule.get("deprive_pct") is not None \
                    and absence_pct >= rule["deprive_pct"]:
                warning = "deprived"
            elif rule.get("warn2_pct") is not None \
                    and absence_pct >= rule["warn2_pct"]:
                warning = "warn2"
            elif rule.get("warn1_pct") is not None \
                    and absence_pct >= rule["warn1_pct"]:
                warning = "warn1"
        out.append({"course_code": r.course_code,
                    "session_type": stype,
                    "session_type_label": SESSION_TYPE_LABELS.get(
                        stype, stype),
                    "sessions_held": held,
                    "sessions_attended": att, "absences": absent,
                    "rate": rate, "absence_pct": absence_pct,
                    "remaining_absences": remaining,
                    "source": r.source,
                    "warning": warning,
                    "warning_text": ATTENDANCE_WARNING_TEXT.get(warning, ""),
                    "at_risk": held > 0 and rate < 75.0,
                    "near_limit": held > 0 and rate >= 75.0 and remaining <= 1})
    return out

def _level_number(profile):
    return {"freshman": 1, "sophomore": 2, "junior": 3,
            "senior": 4}.get(profile.level, 0)

def _date_relevant(d, profile, enrolled_codes):
    if (d.faculty or "") != (profile.faculty or ""):
        return False
    # A faculty admin's dates reach all his faculty's students; an
    # advisor's dates reach only HIS students.
    if d.created_by:
        creator = AdminAccount.query.get(d.created_by)
        if creator and (creator.scope_type or "") == "advisor" \
                and profile.advisor_id != creator.id:
            return False
    if d.course_code and enrolled_codes is not None \
            and d.course_code not in enrolled_codes:
        return False
    # A targeted date belongs ONLY to its target: a specialization date is
    # hidden from other specializations and from undecided students, and a
    # group date is hidden from other groups and from students whose group
    # is not recorded yet (they see it once the university data sets it).
    if d.specialization and d.specialization != profile.specialization:
        return False
    if d.group_name and d.group_name != (profile.group_name or ""):
        return False
    if d.level and d.level != _level_number(profile):
        return False
    return True

def _student_dates(profile, days_ahead=30):
    """The student's own dates (note 37): one-off entries in range plus the
    next occurrences of his weekly lecture/section entries."""
    from datetime import date, timedelta
    today = date.today()
    enrolled = {e.course.code for e in
                Enrollment.query.filter_by(user_id=profile.user_id).all()
                if e.course}
    out = []
    for d in FacultyDate.query.filter_by(faculty=profile.faculty or "").all():
        if not _date_relevant(d, profile, enrolled):
            continue
        item = d.to_dict()
        if d.date:
            if today - timedelta(days=1) <= d.date <= today + timedelta(days=days_ahead):
                item["occurs_on"] = d.date.isoformat()
                out.append(item)
        elif d.weekday is not None:
            delta = (d.weekday - today.weekday()) % 7
            occ = today + timedelta(days=delta)
            item["occurs_on"] = occ.isoformat()
            item["recurring"] = True
            out.append(item)
    out.sort(key=lambda x: (x["occurs_on"], x.get("time_text") or ""))
    return out
SPEC_CAT_NAMES = {"ai": "AI Specialization",
                  "bioinformatics": "Bioinformatics Specialization",
                  "cyber_security": "Cyber Security Specialization"}

SESSION_TYPE_LABELS = {"lecture": "محاضرات", "section": "سكاشن ومعامل"}

ATTENDANCE_WARNING_TEXT = {
    "warn1": "تنبيه: تجاوزت نسبة الغياب حد الإنذار الأول المحدد من كليتك.",
    "warn2": "تنبيه: تجاوزت نسبة الغياب حد الإنذار الثاني المحدد من كليتك.",
    "deprived": "تنبيه: تجاوزت نسبة الغياب حد الحرمان المحدد من كليتك — راجع إدارة الكلية ومرشدك الأكاديمي فوراً.",
}
CATEGORY_ORDER = ["University Requirements", "Basic Science Requirements",
                  "Faculty Core Requirements", "AI Specialization",
                  "Bioinformatics Specialization", "Cyber Security Specialization"]

JOURNEY_TERM_WEEKS = 14   # standard term length (weeks) — see below
def _profiles_by_student_id(student_id):
    return StudentProfile.query.filter_by(student_id=student_id).all()

def _scoped_profile(student_id, allowed):
    """The profile for `student_id` inside the caller's faculties, or None.
    Also returns a distinguishing error when the ID exists outside scope."""
    profs = _profiles_by_student_id(student_id)
    mine = [p for p in profs if (p.faculty or "") in allowed]
    if mine:
        return mine[0], None
    if profs:
        return None, "الطالب موجود لكنه خارج نطاق حسابك (جامعة أو كلية أخرى)"
    return None, f"لا يوجد طالب مسجل بالرقم الجامعي {student_id}"

def _ensure_course(faculty_slug, code):
    """DB Course row for (faculty, code), created from the faculty's own
    curriculum.json when missing (the DB catalog ships cs_ai only; other
    faculties' courses are upserted here on first use)."""
    c = Course.query.filter_by(code=code, faculty=faculty_slug).first()
    if c:
        return c
    cur = route_lookup._load(faculty_slug)
    entry = (cur or {}).get("by_code", {}).get(code)
    if not entry:
        return None
    c = Course(code=code, name=entry["name"],
               credit_hours=entry["credit_hours"], level=entry["level"],
               semester=entry["semester"],
               is_elective=bool(entry.get("is_elective")),
               programs=",".join(entry.get("programs", [])),
               faculty=faculty_slug)
    db.session.add(c)
    db.session.flush()
    for pre in entry.get("prerequisites", []):
        pc = _ensure_course(faculty_slug, pre)
        if pc:
            db.session.add(CoursePrerequisite(course_id=c.id,
                                              prereq_id=pc.id))
    db.session.flush()
    return c
CURRICULUM_FACULTY = "cs_ai"   # curriculum.py holds the Computers & AI plan only (for now)

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin12345")
