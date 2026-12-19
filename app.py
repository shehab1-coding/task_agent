from flask import Flask, request, jsonify, send_from_directory, render_template, session, redirect, has_request_context
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
# google.genai is the supported SDK; google.generativeai is deprecated
# (migrated 2026-12-10, post-judging review).
from google import genai
from google.genai import types as genai_types
import os
import sys
import hmac
import re
import json
import time
import threading
from datetime import timedelta

from curriculum import (COURSES, PASSING_GRADES, ALL_GRADES,
                        SPECIALIZATIONS, ALL_PROGRAMS)
import agent_brain
import agent_tools
import faculties
import query_router
import route_common
import route_lookup
import route_semantic
import regulation_extract

from models import db, advisor_display_name, User, Chat, AdminData, SiteSetting, get_site_setting, set_site_setting, StudentProfile, ReviewRequest, UnmatchedQuestion, AdminAccount, UploadDraft, QuizGrade, WarningNotice, AttendanceRecord, FacultyAttendanceRule, PlatformConnection, SyncLog, LaunchNonce, Notification, AdvisorNote, FacultyDate, LoginLock, AuditLog, PasswordResetToken, EmailVerificationToken, DeletedAccountNotice, FacultySubscription, MemoryNote, ConversationSummary, Course, CoursePrerequisite, Enrollment

from helpers import (
    ADMIN_PASSWORD, ADMIN_USERNAME, APP_ENV, CLARIFY_REPLY,
    CURRICULUM_FACULTY, DEMO_UNIVERSITY_SLUG, IS_PRODUCTION,
    LOGIN_LOCK_MINUTES, LOGIN_MAX_FAILS, _admin_scope,
    _admin_scope_type, _audit, _login_failed, _login_lock_response,
    _login_succeeded, _notice_page,
    PLATFORM_NOT_CONNECTED_MSG, RECORD_OFFICIAL_MSG,
    RETENTION_DEFAULT_DAYS, TOMBSTONE_MAX_DAYS, _admin_chunks,
    _dedup, _demo_content_visible, _faculty_registration_closed,
    _grade_points, _purge_expired_tombstones, _subscription_row,
    _is_gibberish, _names_a_course, _sha256_hex, _smalltalk_reply,
    _student_branding, connected_platforms, get_or_create_profile,
    mail_configured, platform_connected, recalculate_progress,
    record_is_official, self_registration_open, send_mail,
    validate_arabic_text, validate_email, validate_english_text,
    validate_password, validate_username, SESSION_TYPE_LABELS,
    _attendance_rows, _date_relevant, _extract_text_upload,
    _faculty_attendance_rules, _get_draft, _make_draft, _notify,
    _read_table_upload, _review_student_info, _student_dates)

# ─── App Setup ────────────────────────────────────────────────────────────────
base_dir = os.path.dirname(os.path.abspath(__file__))
os.makedirs(os.path.join(base_dir, "instance"), exist_ok=True)
app = Flask(__name__,
            static_folder=os.path.join(base_dir, "static"),
            template_folder=os.path.join(base_dir, "templates"))

# Session signing key: env-overridable via SECRET_KEY. The fallback exists ONLY
# so the local demo runs out of the box; any real deployment MUST set SECRET_KEY
# to a private random value (the fallback is public knowledge — see AUDIT.md).
app.secret_key = os.environ.get('SECRET_KEY', 'sphinx_university_super_secret_key')
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(
    hours=float(os.environ.get('SESSION_LIFETIME_HOURS', '168')))

db_url = os.environ.get('DATABASE_URL', f'sqlite:///{os.path.join(base_dir, "instance", "database.db")}')
# Normalise Postgres URLs to the psycopg2 driver we ship (requirements.txt):
# SQLAlchemy 2.x maps a bare postgresql:// to the psycopg3 dialect, which is
# NOT installed - without this the app crashes on first DB access on Postgres.
if db_url.startswith("postgres://"):
    db_url = "postgresql+psycopg2://" + db_url[len("postgres://"):]
elif db_url.startswith("postgresql://"):
    db_url = "postgresql+psycopg2://" + db_url[len("postgresql://"):]

app.config['SQLALCHEMY_DATABASE_URI'] = db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# ─── Security baseline (post-judging review 2026-12-10) ─────────────────────
# The frontend is served by this same app, so cross-origin access is OFF by
# default. A separate trusted frontend origin can be allow-listed explicitly
# via CORS_ORIGINS (comma-separated); credentials are only enabled then.
_cors_origins = [o.strip() for o in os.environ.get('CORS_ORIGINS', '').split(',')
                 if o.strip()]
if _cors_origins:
    CORS(app, origins=_cors_origins, supports_credentials=True)
# Session cookie: HttpOnly always; SameSite=Lax (blocks cross-site POST
# cookie sending — CSRF defense in depth); Secure in production (HTTPS via
# Caddy) but not in local http development.
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = (
    os.environ.get('APP_ENV') == 'production'
    or os.environ.get('APP_BASE_URL', '').startswith('https://'))
if os.environ.get('APP_ENV') == 'production':
    # Behind Caddy: trust one proxy hop so request.scheme/host are the real
    # https values (verification links, secure-cookie checks).
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


# CSRF (double-submit cookie): every state-changing request that carries a
# logged-in session (student or admin) must echo the csrf_token cookie in
# the X-CSRF-Token header. A cross-site attacker cannot read the cookie to
# forge the header, and SameSite=Lax already withholds the session cookie
# on cross-site POSTs. The platform sync endpoint is exempt: it is
# machine-to-machine, authenticated by its own sync key, no cookies.
_CSRF_EXEMPT = ('/api/platform/sync',)


@app.before_request
def _deleted_session_guard():
    """2026-12-11 (items 11/24): a session whose account was deleted must
    not keep working — the next refresh/action logs it out. Student
    sessions were previously trusted on user_id presence alone; admin
    account sessions get the same check here (admin_required also checks)."""
    uid = session.get('user_id')
    if uid:
        try:
            from models import User as _User
            _u = _User.query.get(uid)
            if _u is not None and (session.get('user_sv') or 1) != (_u.session_version or 1):
                session.clear()
                if request.path.startswith(("/api/", "/admin/api/", "/chat")):
                    return jsonify({'error': 'انتهت هذه الجلسة بعد تغيير كلمة المرور — سجل الدخول من جديد',
                                    'session_revoked': True}), 401
                return redirect('/')
            if _u is None:
                session.clear()
                if request.path.startswith(("/api/", "/admin/api/", "/chat")):
                    return jsonify({'error': 'انتهت جلستك لأن الحساب لم يعد موجوداً — سجل الدخول أو أنشئ حساباً جديداً',
                                    'session_deleted': True}), 401
                return redirect('/')
        except Exception:
            pass
    aid = session.get('admin_account_id')
    if aid:
        try:
            from models import AdminAccount as _AA
            acct = _AA.query.get(aid)
            if acct is None or not acct.is_active:
                session.clear()
                if request.path.startswith(("/api/", "/admin/api/")):
                    return jsonify({'error': 'هذا الحساب موقوف أو محذوف — سجل الدخول من جديد',
                                    'session_deleted': True}), 401
                return redirect('/admin/login')
        except Exception:
            pass
    return None


@app.before_request
def _csrf_guard():
    if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
        return None
    if request.path.startswith(_CSRF_EXEMPT):
        return None
    if not (session.get('user_id') or session.get('admin_username')):
        return None            # public endpoint, no session to abuse
    cookie = request.cookies.get('csrf_token', '')
    header = request.headers.get('X-CSRF-Token', '')
    if not cookie or not header or not hmac.compare_digest(cookie, header):
        return jsonify({'error': 'طلب غير صالح — حدّث الصفحة وحاول مرة أخرى'}), 403
    return None


@app.after_request
def _security_headers(resp):
    if not request.cookies.get('csrf_token'):
        import secrets as _secrets
        resp.set_cookie('csrf_token', _secrets.token_urlsafe(32),
                        samesite='Lax', httponly=False,
                        secure=app.config['SESSION_COOKIE_SECURE'])
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    # 'unsafe-inline' is required by the current templates (inline scripts/
    # styles); the policy still blocks loading scripts/styles from any
    # external origin. Tighten when inline JS is extracted.
    resp.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'")
    return resp
db.init_app(app)

# Route groups live in blueprints/ (split 2026-12-11); app.py keeps
# setup, security hooks, and the groups not yet extracted.
from blueprints import admissions as _bp_admissions
from blueprints import auth as _bp_auth
from blueprints import public as _bp_public
from blueprints import admin as _bp_admin
from blueprints import chat as _bp_chat
from blueprints import platform as _bp_platform
from blueprints import student as _bp_student
app.register_blueprint(_bp_admissions.bp)
app.register_blueprint(_bp_auth.bp)
app.register_blueprint(_bp_public.bp)
app.register_blueprint(_bp_student.bp)
app.register_blueprint(_bp_chat.bp)
app.register_blueprint(_bp_platform.bp)
app.register_blueprint(_bp_admin.bp)
from blueprints.admin import _delete_student_account, _take_backup
from blueprints.chat import (ROUTE_LABELS, _detect_intent,
                             _is_self_statement, _looks_like_followup,
                             response_cache)
from blueprints.platform import _hash_api_key
from data_import import _IMPORT_APPLIERS, _IMPORT_VALIDATORS



# ─── Models ───────────────────────────────────────────────────────────────────










# ─── Connected university platforms (REAL state, not a simulation) ───────────
# v16: a university platform counts as "connected" only when a
# PlatformConnection row exists for it (created by that university's admin
# from his connection page: platform URL + generated sync key + launch
# secret). The product ships with NO connection configured — the owner
# connects a platform himself, following CONNECTION-GUIDE.md. While no
# platform is connected, the university-login entry must say so honestly
# instead of silently signing anyone in.



# ─── Phase 1: Academic Data Models ────────────────────────────────────────────








































# ─── Global input validation (review notes 18, 19, 20) ───────────────────────
# One standard, enforced SERVER-side on every form (the pages mirror it
# client-side): valid email format; password >= 8 chars with letters AND
# numbers; username >= 4 chars with no other strict limits; language
# enforcement on language-specific fields (an English name field rejects
# Arabic text and vice versa). Each validator returns an Arabic error
# message or None.












# ─── Mail sending (review notes 16, 17) ──────────────────────────────────────
# SMTP configuration comes from the ENVIRONMENT only — never from code:
#   SMTP_HOST, SMTP_PORT (default 587), SMTP_USER, SMTP_PASSWORD,
#   SMTP_FROM (default: SMTP_USER), SMTP_TLS (default on).
# The project's sender account is smartacademicadvisor@gmail.com, set as
# SMTP_USER/SMTP_FROM at deployment; its app password lives only in the
# server's environment. When SMTP is not configured, email password
# recovery is honestly INACTIVE and recovery works through the higher
# admin issuing a temporary password — the UI says exactly that.





# ─── Student email verification (v19, comments 1+2) ──────────────────────────
# Ownership of the address must be PROVEN, at registration and on every
# email change, by a one-time expiring token sent to the address itself —
# the same discipline as password-reset tokens (SHA-256 hash stored,
# one-time, 24h expiry). Delivery honesty, mirroring the mail rules
# above: with SMTP configured the message is really sent; in a
# NON-production run without SMTP the link is exposed through a clearly
# marked DEV path (response field + instance/dev_outbox.log) so the flow
# is fully testable locally; in PRODUCTION without SMTP the state is
# honestly reported as inactive and the account stays unverified.





























def ensure_faculty_columns():
    """Add the new `faculty` columns to existing databases (create_all never alters tables)."""
    from sqlalchemy import inspect as sa_inspect, text
    insp = sa_inspect(db.engine)
    todo = [("student_profile", "faculty", "VARCHAR(40) DEFAULT ''"),
            ("admin_data",      "faculty", "VARCHAR(40) DEFAULT ''"),
            ("course",          "faculty", "VARCHAR(40) NOT NULL DEFAULT 'cs_ai'"),
            ("chat",            "route",   "VARCHAR(20) DEFAULT ''"),
            ("admin_account",   "scope_type", "VARCHAR(20) DEFAULT 'faculty'"),
            ("admin_account",   "scope_id",   "VARCHAR(40) DEFAULT ''"),
            ("admin_account",   "display_name", "VARCHAR(120) DEFAULT ''"),
            ("student_profile", "advisor_id", "INTEGER"),
            ("student_profile", "group_name", "VARCHAR(40) DEFAULT ''"),
            ("admin_account",   "must_change_password", "BOOLEAN DEFAULT FALSE"),
            ("admin_account",   "contact_email", "VARCHAR(160) DEFAULT ''"),
            ("admin_account",   "last_login_at", "TIMESTAMP"),
            ("admin_account",   "session_version", "INTEGER DEFAULT 1"),
            ("review_request",  "advisor_reply", "TEXT DEFAULT ''"),
            ("review_request",  "replied_at", "TIMESTAMP"),
            ("enrollment",      "archived", "BOOLEAN DEFAULT FALSE"),
            ("attendance_record", "session_type", "VARCHAR(20) DEFAULT 'lecture'"),
            ("student_profile", "email", "VARCHAR(160) DEFAULT ''"),
            ("student_profile", "email_verified", "BOOLEAN DEFAULT FALSE"),
            ("student_profile", "origin", "VARCHAR(20) DEFAULT ''"),
            ("student_profile", "current_year", "INTEGER DEFAULT 0"),
            ("student_profile", "term_started_at", "TIMESTAMP"),
            ("student_profile", "account_frozen", "BOOLEAN DEFAULT FALSE"),
            ("faculty_subscription", "status", "VARCHAR(20) DEFAULT 'active'"),
            ("faculty_subscription", "ended_by", "VARCHAR(80) DEFAULT ''"),
            ("faculty_subscription", "ended_at", "TIMESTAMP"),
            ("faculty_subscription", "retention_days", "INTEGER DEFAULT 90"),
            ("faculty_subscription", "retention_until", "TIMESTAMP"),
            ("faculty_subscription", "frozen_count", "INTEGER DEFAULT 0"),
            ("faculty_subscription", "purged_count", "INTEGER DEFAULT 0"),
            ("faculty_subscription", "purge_backup_path", "VARCHAR(400) DEFAULT ''"),
            ("faculty_subscription", "purge_report", "TEXT DEFAULT '{}'"),
            # 2026-12-11 edit round (items 2/6/13/27)
            ("student_profile", "current_term", "VARCHAR(20) DEFAULT ''"),
            ("enrollment", "term_year", "INTEGER DEFAULT 0"),
            ("enrollment", "term_type", "VARCHAR(20) DEFAULT ''"),
            ("admin_data", "university", "VARCHAR(40) DEFAULT ''"),
            ("admin_account", "is_tryout", "BOOLEAN DEFAULT FALSE"),
            ("user", "session_version", "INTEGER DEFAULT 1")]
    for table, col, ddl in todo:
        if not insp.has_table(table):
            continue
        if col in [c["name"] for c in insp.get_columns(table)]:
            continue
        with db.engine.begin() as conn:
            conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN {col} {ddl}'))
            if table == "student_profile":
                # every account created before multi-faculty support was a Computers & AI student
                conn.execute(text(f"UPDATE student_profile SET faculty = '{CURRICULUM_FACULTY}'"))
        print(f"[migrate] added {table}.{col}", flush=True)

def ensure_course_unique_per_faculty():
    """v15 migration: older databases carry a GLOBAL unique constraint on
    course.code (from when only one faculty existed). Replace it with the
    composite (faculty, code) uniqueness so faculties of different
    universities can hold same-coded courses independently. Idempotent."""
    from sqlalchemy import inspect as sa_inspect, text
    insp = sa_inspect(db.engine)
    if not insp.has_table("course"):
        return
    try:
        uniques = insp.get_unique_constraints("course")
    except Exception:
        uniques = []
    has_global = any(u.get("column_names") == ["code"] for u in uniques)
    has_composite = any(set(u.get("column_names") or []) == {"faculty", "code"}
                        for u in uniques)
    if has_composite or not has_global:
        return
    dialect = db.engine.dialect.name
    if dialect == "sqlite":
        # SQLite cannot drop a constraint: rebuild the table, preserving
        # ids (enrollments and prerequisites reference them).
        with db.engine.begin() as conn:
            conn.execute(text("PRAGMA foreign_keys=OFF"))
            conn.execute(text(
                "CREATE TABLE course_new ("
                "id INTEGER NOT NULL PRIMARY KEY, "
                "code VARCHAR(20) NOT NULL, "
                "faculty VARCHAR(40) NOT NULL DEFAULT 'cs_ai', "
                "name VARCHAR(200) NOT NULL, "
                "credit_hours INTEGER NOT NULL, "
                "level INTEGER NOT NULL, "
                "semester INTEGER NOT NULL, "
                "is_elective BOOLEAN, "
                "programs VARCHAR(80) NOT NULL, "
                "CONSTRAINT uq_course_faculty_code UNIQUE (faculty, code))"))
            conn.execute(text(
                "INSERT INTO course_new (id, code, faculty, name, "
                "credit_hours, level, semester, is_elective, programs) "
                "SELECT id, code, faculty, name, credit_hours, level, "
                "semester, is_elective, programs FROM course"))
            conn.execute(text("DROP TABLE course"))
            conn.execute(text("ALTER TABLE course_new RENAME TO course"))
            conn.execute(text("PRAGMA foreign_keys=ON"))
        print("[migrate] course.code uniqueness is now per-faculty (sqlite rebuild)",
              flush=True)
    elif dialect == "postgresql":
        with db.engine.begin() as conn:
            for u in uniques:
                if u.get("column_names") == ["code"] and u.get("name"):
                    conn.execute(text(
                        f'ALTER TABLE course DROP CONSTRAINT "{u["name"]}"'))
            conn.execute(text(
                "ALTER TABLE course ADD CONSTRAINT uq_course_faculty_code "
                "UNIQUE (faculty, code)"))
        print("[migrate] course.code uniqueness is now per-faculty (postgres)",
              flush=True)


def ensure_attendance_unique_per_type():
    """v16 migration: attendance uniqueness moves from (user_id, course_code)
    to (user_id, course_code, session_type) so lectures and sections/labs are
    counted separately (note 5d). SQLite needs a table rebuild; existing rows
    keep session_type='lecture'. Idempotent."""
    from sqlalchemy import inspect as sa_inspect, text
    insp = sa_inspect(db.engine)
    if not insp.has_table("attendance_record"):
        return
    try:
        uniques = insp.get_unique_constraints("attendance_record")
    except Exception:
        uniques = []
    has_new = any(set(u.get("column_names") or []) ==
                  {"user_id", "course_code", "session_type"} for u in uniques)
    if has_new:
        return
    dialect = db.engine.dialect.name
    if dialect == "sqlite":
        with db.engine.begin() as conn:
            conn.execute(text("PRAGMA foreign_keys=OFF"))
            conn.execute(text(
                "CREATE TABLE attendance_record_new ("
                "id INTEGER NOT NULL PRIMARY KEY, "
                "user_id INTEGER NOT NULL REFERENCES user(id), "
                "course_code VARCHAR(20), "
                "session_type VARCHAR(20) DEFAULT 'lecture', "
                "sessions_held INTEGER, "
                "sessions_attended INTEGER, "
                "source VARCHAR(20), "
                "updated_at DATETIME, "
                "CONSTRAINT uq_attendance_user_course_type "
                "UNIQUE (user_id, course_code, session_type))"))
            conn.execute(text(
                "INSERT INTO attendance_record_new (id, user_id, course_code, "
                "session_type, sessions_held, sessions_attended, source, "
                "updated_at) SELECT id, user_id, course_code, "
                "COALESCE(session_type, 'lecture'), sessions_held, "
                "sessions_attended, source, updated_at FROM attendance_record"))
            conn.execute(text("DROP TABLE attendance_record"))
            conn.execute(text("ALTER TABLE attendance_record_new "
                              "RENAME TO attendance_record"))
            conn.execute(text("PRAGMA foreign_keys=ON"))
        print("[migrate] attendance uniqueness is now per session type "
              "(sqlite rebuild)", flush=True)
    elif dialect == "postgresql":
        with db.engine.begin() as conn:
            for u in uniques:
                if u.get("name"):
                    conn.execute(text(
                        f'ALTER TABLE attendance_record DROP CONSTRAINT '
                        f'"{u["name"]}"'))
            conn.execute(text(
                "ALTER TABLE attendance_record ADD CONSTRAINT "
                "uq_attendance_user_course_type UNIQUE "
                "(user_id, course_code, session_type)"))
        print("[migrate] attendance uniqueness is now per session type "
              "(postgres)", flush=True)


def seed_courses():
    """يملأ جدول المقررات من curriculum.py؛ يعيد بناء الجداول لو اللائحة اتغيرت"""
    from sqlalchemy import inspect as sa_inspect
    cols = [c["name"] for c in sa_inspect(db.engine).get_columns("course")]
    if cols and "programs" not in cols:
        # old schema -> rebuild academic tables
        Enrollment.__table__.drop(db.engine, checkfirst=True)
        CoursePrerequisite.__table__.drop(db.engine, checkfirst=True)
        Course.__table__.drop(db.engine, checkfirst=True)
        db.create_all()
    # upsert by course code: update in place, add new, NEVER wipe.
    # Enrollment rows reference course IDs, so grades and GPA survive
    # catalog changes and restarts.
    code_map = {}
    for code, name, hours, level, sem, elective, programs, _ in COURSES:
        c = Course.query.filter_by(code=code,
                                   faculty=CURRICULUM_FACULTY).first()
        if c:
            c.name, c.credit_hours = name, hours
            c.level, c.semester   = level, sem
            c.is_elective         = elective
            c.programs            = ",".join(programs)
            c.faculty             = CURRICULUM_FACULTY
        else:
            c = Course(code=code, name=name, credit_hours=hours, level=level,
                       semester=sem, is_elective=elective,
                       programs=",".join(programs), faculty=CURRICULUM_FACULTY)
            db.session.add(c)
        code_map[code] = c
    db.session.flush()
    # re-link prerequisites (course IDs are stable)
    for code, _, _, _, _, _, _, prereqs in COURSES:
        c = code_map[code]
        CoursePrerequisite.query.filter_by(course_id=c.id).delete()
        for p in prereqs:
            if p in code_map:
                db.session.add(CoursePrerequisite(course_id=code_map[code].id,
                                                  prereq_id=code_map[p].id))
    # catalog-dropped courses: delete only if no grades reference them
    for c in Course.query.filter_by(faculty=CURRICULUM_FACULTY).all():
        if c.code not in code_map:
            if Enrollment.query.filter_by(course_id=c.id).first():
                print(f"[seed] keeping {c.code}: has grades, not in catalog",
                      flush=True)
                continue
            CoursePrerequisite.query.filter_by(course_id=c.id).delete()
            CoursePrerequisite.query.filter_by(prereq_id=c.id).delete()
            db.session.delete(c)
    db.session.commit()





# ─── Gemini Setup ─────────────────────────────────────────────────────────────
# short internal retry to smooth 1-2s blips; rotation handles real outages
# (google.genai HttpRetryOptions — the old google.api_core retry object
# belonged to the deprecated SDK and crashed boot after migration)

# ─── Per-faculty knowledge base & rules ───────────────────────────────────────
# Knowledge text lives in faculties/<slug>/knowledge.txt (loaded by faculties/__init__.py).

# ─── System Prompt (يشمل بيانات الأدمن من الـ DB) ────────────────────────────



# ─── Gemini Model ─────────────────────────────────────────────────────────────











# ─── Health ───────────────────────────────────────────────────────────────────

# ─── User Auth ────────────────────────────────────────────────────────────────

# ─── v19: subscription state + registration gating (comments 1, 3, 9) ──────















# ─── Login lockout + audit trail (note 41) ────────────────────────────────────



















# ─── Chat ─────────────────────────────────────────────────────────────────────


# deterministic memory capture: durable facts the student states get saved even
# when the model doesn't call the remember_fact tool











# Small label under each bot reply saying who answered. Switch it off with SHOW_ROUTE=0
# (no code change needed); the route is still saved in the database either way.










# v16 note 3: recognizable small-talk / function / campus vocabulary. A
# message with NO recognizable token at all (and no academic vocabulary, no
# course name, no faculty name) is unintelligible — keyboard mash like
# "uhlg hd" — and must get a clarification request, never a generic
# greeting or a guessed topic. Recognizable-but-misspelled academic words
# still pass, because the academic regex / course matching run on the
# whole normalized message first.



# ─── Live-round issue 1: greetings / small talk BEFORE the gibberish gate ──
# «السلام عليكم» carries no academic token, so the v16 gibberish check used
# to catch it and answer «قصدك إيه؟» — while «عامل ايه» slipped past the
# check and the model answered it warmly. Greetings, thanks and farewells
# are real conversation, not noise: they get a short warm reply here, and
# the clarification stays reserved for genuinely unintelligible input.
# Patterns run on route_common.norm() text (ة->ه, إ->ا, ى->ي).




# ─── Live-round issue 2: conversation context for follow-ups ──────────────
# The bot used to treat every message on its own: «طب و CSC227؟» right
# after «تقديري في CSC125 إيه؟» hit the gibberish gate or lost the thread.
# Two deterministic repairs: (a) a follow-up-shaped short message with a
# conversation behind it is never stopped by the gibberish gate — it goes
# to the router / the model WITH the session history; (b) when the
# previous exchange was a personal question about one course and the
# follow-up names another course, the same question is re-asked for the
# new course and answered by the exact same path as the original.















# ─── Chat context architecture (post-judging review 2026-12-10) ─────────────
# Intent label (logging + routing clarity), contextual query rewriting for
# follow-ups, and a rolling conversation summary separate from the
# student's permanent memory. All model calls here are best-effort: any
# failure falls back to the previous behaviour, never blocks the reply.










# ─── Graduation Checker ───────────────────────────────────────────────────────
# ─── Phase 1: Student Data API ────────────────────────────────────────────────










# ─── Extensions: dashboard / what-if / plan / prereq map ─────────────────────















# ─── Human Advisor Review Requests ────────────────────────────────────────────




# ─── v15 Student Features (notes 32, 34, 35, 36, 37, 38) ─────────────────────



































# ─── v19: trial-student record journey (comment 6) ──────────────────────────
# A self-registered (trial) student no longer types a free-form record.
# He walks a staged journey: basics + current year → courses completed in
# previous years WITH grades (failed ones surface in their own list) →
# the courses he is registered in THIS term (no grades while it runs) →
# «الترم خلص» collects that term's grades and opens the next term.
# Picking rules are enforced server-side. Official (platform) students
# never see this journey — their record stays read-only.




































# ─── Admin ────────────────────────────────────────────────────────────────────

# --- Production guard (v14) ---------------------------------------------------
# APP_ENV=production means this process serves real students. In that mode we
# REFUSE to start with the public demo/default secrets: a real deployment must
# provide its own SECRET_KEY and a non-default owner password via env. Local /
# competition mode (APP_ENV unset) keeps the out-of-the-box demo behaviour.
_DEFAULT_SECRET_KEY = "sphinx_university_super_secret_key"
_FORBIDDEN_OWNER_PASSWORDS = {"", "admin12345", "demo123", "admin", "password",
                              "changeme", "secret"}

def _production_guard():
    if not IS_PRODUCTION:
        return
    problems = []
    if not os.environ.get("SECRET_KEY") or os.environ.get("SECRET_KEY") == _DEFAULT_SECRET_KEY:
        problems.append("SECRET_KEY is unset or still the public default - "
                        "set a long random SECRET_KEY in the environment.")
    if "ADMIN_PASSWORD" not in os.environ or ADMIN_PASSWORD in _FORBIDDEN_OWNER_PASSWORDS:
        problems.append("ADMIN_PASSWORD is unset or a default/demo value - "
                        "set a strong owner password via ADMIN_PASSWORD.")
    if problems:
        print("[production] REFUSING TO START:", file=sys.stderr)
        for p in problems:
            print("[production]  - " + p, file=sys.stderr)
        sys.exit(1)

_production_guard()

# Demo usernames created by seed_demo.py - used by the production cleanup so a
# production database can never silently keep demo123 accounts.
DEMO_USERNAMES = ("demo_ontrack", "demo_probation", "demo_senior",
                  "demo_uni_student")
DEMO_ADMIN_USERNAMES = ("csai_admin", "advisor1", "demo_uni_admin")

def _purge_demo_accounts():
    """Production + SEED_DEMO off: remove any seeded demo accounts so the
    database starts clean (owner = env ADMIN_USERNAME only). No-op on a fresh
    production database."""
    removed = 0
    for uname in DEMO_USERNAMES:
        u = User.query.filter_by(username=uname).first()
        if u:
            Enrollment.query.filter_by(user_id=u.id).delete(
                synchronize_session=False)
            Chat.query.filter_by(user_id=u.id).delete(
                synchronize_session=False)
            prof = StudentProfile.query.filter_by(user_id=u.id).first()
            if prof:
                ReviewRequest.query.filter_by(user_id=u.id).delete(
                    synchronize_session=False)
                db.session.delete(prof)
            db.session.delete(u)
            removed += 1
    for uname in DEMO_ADMIN_USERNAMES:
        a = AdminAccount.query.filter_by(username=uname).first()
        if a:
            db.session.delete(a)
            removed += 1
    if removed:
        db.session.commit()
        print("[production] removed %d demo account(s) (SEED_DEMO is off)"
              % removed, flush=True)



# ─── v15 Advisor / Faculty Feature Endpoints ───


























































# ─── v17 note 20: faculty regulation onboarding (مسؤول الكلية فقط) ────────────
# The faculty admin uploads HIS faculty's official regulation; the model
# extracts the structured values into a DRAFT; nothing reaches students
# until he reviews and publishes. The section exists only in the faculty
# admin's account, scoped server-side to his own faculty: every endpoint
# below derives the faculty from the signed-in account, never from input.






















































# ─── Admin Account Settings (review notes 13, 14, 15) ────────────────────────
# Every DB admin account (university / faculty / advisor) has a working
# settings section: profile (display name + contact email), username change
# and password change — both protected by the CURRENT password — plus
# sign-out-everywhere (session_version bump) and a visible last-login time.
# The platform OWNER is an environment account (ADMIN_USERNAME/PASSWORD in
# the server's .env): his credentials are managed at deployment level, and
# the settings endpoints say so honestly instead of pretending to change
# them here.















# ─── Admin password recovery (review note 16) ────────────────────────────────
# Email recovery exists ONLY when SMTP is configured in the environment.
# Otherwise the endpoints say so plainly and recovery works the manual way:
# the higher admin issues a temporary password (which forces a change at
# first login — see admin account creation).










# --- Access Policy (owner only) ---
# Entry policy per deployment: OPEN = anyone can self-register (demo/pilot,
# data self-declared). CLOSED = contracted university: self-registration off,
# students enter only via their university platform account (SSO); after the
# first platform entry the site's own permanent session remembers them.


# --- Admin Data API ---



# ─── Owner university statistics (live-round issues 3+4) ─────────────────────


# ─── Platform Analytics (OWNER ONLY) ─────────────────────────────────────────

# ─── Admin Analytics ──────────────────────────────────────────────────────────

# ─── Admin: Scoped Students List ──────────────────────────────────────────────
# Faculty admin -> his faculty's students only. The advisor never gets this
# endpoint; since v12 neither does the platform owner; and since v15 neither
# does the university admin (review note 24: he sees aggregate statistics
# only, never individual student rows).


# ─── Admin: Human Advisor Review Requests ─────────────────────────────────────



# ─── Human Academic Advisor: my students only ─────────────────────────────────
# A human advisor account (scope_type=advisor) is tied to ONE faculty and to
# an explicit set of students (student_profile.advisor_id). His page shows
# ONLY those students: status, warnings, the questions they asked the bot,
# and their review requests. In real deployment the assignment mapping
# arrives with the university platform's student-data export; the manual
# assignment endpoints below are the demo of that mapping.





# ─── Admin: Student -> Advisor Assignment ─────────────────────────────────────
# Admins above the advisor (owner / university / faculty) assign students of
# a faculty to that faculty's advisor accounts. Mirrors the mapping a real
# university platform export would carry.



# ─── Admin: Unmatched Questions (learning loop) ───────────────────────────────
# Review notes 25/29: the unmatched-questions LIST belongs to the human
# advisor, for HIS students only. The faculty admin keeps the alias-teaching
# capability inside his bot-data management (POST /admin/api/aliases below)
# without the questions list; the university admin has neither.










# ─── Bulk Data Receiving (review notes 7, 8, 38, 42c) ─────────────────────────
# The product core: a university delivers its student data as files in the
# agreed templates (students / grades / advisor assignments). The pipeline
# is split into a PURE validation step and an apply step, so that:
#   (a) the admin always previews the file and confirms before anything is
#       written, and sees an error report for every rejected row;
#   (b) a future direct platform delivery (the university's system pushing
#       the same files) reuses the exact same validate/apply functions —
#       only the transport differs.
#
# Invariants enforced server-side on every row — never guessed, never mixed:
#   * the university is FIXED by the signed-in admin's account; a file can
#     never name another university;
#   * the faculty is validated per row against that university's registry
#     and the admin's own scope;
#   * students are matched by (university, student_id): an ID registered
#     under another university, or under a different faculty, is an ERROR
#     row — the student is never silently moved;
#   * advisor usernames must be active advisor accounts of the student's
#     own faculty; a student always ends up with at most ONE advisor.





































# ─── v15 Production Hardening (note 41): audit view, scoped export, ──────────
# ─── semester rollover ───────────────────────────────────────────────────────











# ─── Admin Accounts ───────────────────────────────────────────────────────────
# Scoped account management: each admin creates/lists/manages only the
# accounts inside his own scope (see _accounts_visible). Since v12 the owner
# (env super admin) manages UNIVERSITY-ADMIN accounts only — faculty/advisor
# accounts inside a university belong to that university's own admins.











# ─── Universities (Owner only) ───────────────────────────────────────────────
# The hierarchy: owner -> universities -> faculties. The registry lives in
# faculties/universities.json; creating a university or assigning a faculty
# rewrites it and reloads the faculties module so it takes effect at once.









# ─── v19: faculty subscription lifecycle (comments 3 + 9) ───────────────────


























# ─── Public Admissions Advisor (for visitors, NO login, NO student data) ─────
# A prospective student asks about the faculty itself: its specializations,
# the credit-hour system, total hours... It reuses the same query router /
# FAQ knowledge as the student chat, but with NO user context, and never
# touches any student record. If the router cannot answer (e.g. semantic
# route off, no Gemini key), a deterministic matcher over the faculty's own
# faq.json answers from the same knowledge, then a graceful fallback.






# ─── Live Platform Connection (v16 note 14) ──────────────────────────────────
# The Advisor side of a REAL platform integration. A university platform is
# a SEPARATE system (the mock platform used for testing is a standalone app
# of its own — it is NOT part of this product and NOT shipped with it). The
# platform talks to the Advisor only over these network interfaces:
#   * POST /api/platform/sync   — pushes student data (key-authenticated),
#     running the EXACT same validation/routing pipeline as file import.
#   * GET  /platform/launch     — receives the student with an HMAC-signed
#     token after he signs in on HIS platform (no password ever crosses).
# The connection is configured per university by that university's admin.
# The product ships with NO connection configured.

import base64
import hashlib
import hmac as _hmac






























# ─── Static & Index ───────────────────────────────────────────────────────────
@app.after_request
def _no_store_dynamic(resp):
    if request.path in ("/", "/app.js", "/style.css") or request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp



# ─── Error handling: sane responses, never a traceback page ──────────────────
def _is_api_path():
    return request.path.startswith(("/api/", "/admin/api/"))

@app.errorhandler(404)
def _handle_404(e):
    if _is_api_path():
        return jsonify({"error": "المورد المطلوب غير موجود"}), 404
    return ("<!DOCTYPE html><html lang='ar' dir='rtl'><head><meta charset='utf-8'>"
            "<title>الصفحة غير موجودة</title></head>"
            "<body style='font-family:sans-serif;text-align:center;padding:60px 20px'>"
            "<h2>الصفحة المطلوبة غير موجودة</h2>"
            "<p>تحقق من الرابط، أو ارجع إلى <a href='/'>الصفحة الرئيسية</a>.</p>"
            "</body></html>"), 404

@app.errorhandler(500)
def _handle_500(e):
    if _is_api_path():
        return jsonify({"error": "حدث خطأ داخلي في الخادم — حاول مرة أخرى"}), 500
    return ("<!DOCTYPE html><html lang='ar' dir='rtl'><head><meta charset='utf-8'>"
            "<title>خطأ في الخادم</title></head>"
            "<body style='font-family:sans-serif;text-align:center;padding:60px 20px'>"
            "<h2>حدث خطأ داخلي</h2>"
            "<p>نأسف لهذا الخلل. حاول مرة أخرى، أو ارجع إلى "
            "<a href='/'>الصفحة الرئيسية</a>.</p>"
            "</body></html>"), 500

# ─── Init ─────────────────────────────────────────────────────────────────────
def _startup_lock():
    """Serialize create_all/migrations across gunicorn workers.

    Without this, two workers can race to CREATE a newly added table on
    PostgreSQL; one loses with UniqueViolation and the master restarts
    the container. A session advisory lock on a dedicated connection
    makes the second worker wait, then see the finished schema."""
    from contextlib import contextmanager
    @contextmanager
    def _locked():
        if db.engine.dialect.name != "postgresql":
            yield
            return
        from sqlalchemy import text as _text
        conn = db.engine.connect()
        try:
            conn.execute(_text("SELECT pg_advisory_lock(20261211)"))
            conn.commit()
            yield
        finally:
            try:
                conn.execute(_text("SELECT pg_advisory_unlock(20261211)"))
                conn.commit()
            finally:
                conn.close()
    return _locked()

with app.app_context(), _startup_lock():
    db.create_all()
    ensure_faculty_columns()
    ensure_course_unique_per_faculty()
    ensure_attendance_unique_per_type()
    seed_courses()
    # v14 demo-data policy:
    #  - SEED_DEMO=1  -> (re)seed the demo accounts/data (local/testing use).
    #  - production + SEED_DEMO off -> purge any demo accounts so the database
    #    starts clean; the only admin is the env owner (ADMIN_USERNAME).
    if os.environ.get("SEED_DEMO", "0") == "1":
        if __name__ == "__main__":
            # seed_demo imports this module as "app"; importing it back from
            # __main__ would execute app.py twice. Under gunicorn (app:app)
            # the auto-seed below runs normally.
            print("[seed] SEED_DEMO=1 with 'python app.py': "
                  "run 'python seed_demo.py' once instead.", flush=True)
        else:
            import seed_demo
            seed_demo.main()
    elif IS_PRODUCTION:
        _purge_demo_accounts()
    elif not AdminAccount.query.first() and not User.query.first():
        # v16 note 9: a fresh NON-production install (unzip-and-run) seeds the
        # demo accounts/data automatically on first run against an empty
        # database, so the demo logins work without a manual seed step.
        # Production NEVER reaches this branch (handled above) and never
        # seeds. seed_demo is idempotent, and this fires only on an empty DB.
        _main_file = os.path.basename(
            getattr(sys.modules.get("__main__"), "__file__", "") or "")
        try:
            if _main_file == "seed_demo.py" \
                    or os.environ.get("ADVISOR_SEEDING") == "1":
                pass  # seed_demo itself is running; it seeds on its own
            elif __name__ == "__main__":
                import subprocess
                subprocess.run([sys.executable,
                                os.path.join(base_dir, "seed_demo.py")],
                               check=False,
                               env=dict(os.environ, ADVISOR_SEEDING="1"))
            else:
                import seed_demo
                seed_demo.main()
            print("[seed] first run on an empty database: demo data seeded "
                  "automatically (non-production).", flush=True)
        except Exception as _seed_err:
            print(f"[seed] auto-seed failed: {_seed_err}", flush=True)

# load the embedding model (BAAI/bge-m3 by default) in the background so the first semantic question is not slow
threading.Thread(target=route_semantic.warmup, daemon=True).start()

if __name__ == "__main__":
    # Debug is OFF by default: the Werkzeug debugger must never be reachable in
    # a demo or deployment. A developer can opt in locally with FLASK_DEBUG=1.
    app.run(debug=os.environ.get("FLASK_DEBUG", "0") == "1",
            port=5000, use_reloader=False)
