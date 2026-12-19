# -*- coding: utf-8 -*-
"""Database models — extracted from app.py (post-judging review
2026-12-10, first step of the Blueprint split: models + the shared
SQLAlchemy instance live here so route modules can import them without
importing the whole app). app.py re-exports every name, so existing
imports (app.User, app.db, ...) keep working unchanged.
"""
import json
from datetime import datetime

from flask_sqlalchemy import SQLAlchemy

import faculties
from curriculum import SPECIALIZATIONS

db = SQLAlchemy()


def _dedup(seq):
    """Order-preserving dedupe (see app.py history: duplicate prereq rows
    must not surface the same prerequisite twice)."""
    return list(dict.fromkeys(seq))

class User(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    username      = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    # bumped on password reset/change to revoke older student sessions
    session_version = db.Column(db.Integer, default=1)
    chats         = db.relationship('Chat', backref='user', lazy=True)

class Chat(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    session_id   = db.Column(db.String(100), default="default", nullable=False)
    user_message = db.Column(db.Text, nullable=False)
    bot_reply    = db.Column(db.Text, nullable=False)
    route        = db.Column(db.String(20), default="")   # registration / lookup / semantic / gemini
    timestamp    = db.Column(db.DateTime, default=db.func.current_timestamp())

class AdminData(db.Model):
    """جدول البيانات اللي يضيفها الأدمن — كل صف key/value"""
    id         = db.Column(db.Integer, primary_key=True)
    key        = db.Column(db.String(300), nullable=False)
    value      = db.Column(db.Text,       nullable=False)
    faculty    = db.Column(db.String(40), default="")   # faculty slug this fact belongs to ("" = legacy unscoped: never served to any faculty)
    university = db.Column(db.String(40), default="")   # owning university slug (2026-12-11 scope audit)
    created_at = db.Column(db.DateTime,   default=db.func.current_timestamp())
    updated_at = db.Column(db.DateTime,   default=db.func.current_timestamp(),
                           onupdate=db.func.current_timestamp())

    def to_dict(self):
        return {
            "id":         self.id,
            "key":        self.key,
            "value":      self.value,
            "faculty":    self.faculty or "",
            "university": self.university or "",
            "created_at": str(self.created_at),
        }

class SiteSetting(db.Model):
    """إعدادات عامة للموقع كله (key/value) — زي سياسة الدخول.
    غياب الصف معناه القيمة الافتراضية، فالجدول بيتبنى فاضي وآمن."""
    key   = db.Column(db.String(80), primary_key=True)
    value = db.Column(db.String(200), default="")

def get_site_setting(key, default=""):
    try:
        row = SiteSetting.query.filter_by(key=key).first()
        return row.value if row and row.value is not None else default
    except Exception:
        return default

def set_site_setting(key, value):
    row = SiteSetting.query.filter_by(key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(SiteSetting(key=key, value=value))
    db.session.commit()

class StudentProfile(db.Model):
    """الملف الأكاديمي للطالب — صف واحد لكل مستخدم"""
    id                     = db.Column(db.Integer, primary_key=True)
    user_id                = db.Column(db.Integer, db.ForeignKey('user.id'), unique=True, nullable=False)
    full_name              = db.Column(db.String(120), default="")
    faculty                = db.Column(db.String(40),  default="")   # slug from faculties/ ("" = not chosen yet)
    student_id             = db.Column(db.String(50),  default="")
    specialization         = db.Column(db.String(30),  default="undecided")  # ai / bioinformatics / cyber_security / undecided
    group_name             = db.Column(db.String(40),  default="")   # study group (e.g. A/B/C) — arrives with the university data export (note 38)
    credit_hours_completed = db.Column(db.Integer, default=0)
    gpa                    = db.Column(db.Float,   default=0.0)
    attendance_rate        = db.Column(db.Integer, default=100)   # percentage
    semesters_completed    = db.Column(db.Integer, default=0)
    training_done          = db.Column(db.Boolean, default=False)
    advisor_id             = db.Column(db.Integer, nullable=True)  # AdminAccount.id of his human advisor (scope_type=advisor)
    # v19 (review comments 1-3, 6): registration/contact email + its
    # verification state; account origin — 'self' = self-registered trial
    # account (the ONLY kind the subscription-activation protocol may
    # delete), 'platform' = created from platform sync/import, '' = legacy
    # or seeded; the trial journey's declared current year and the date
    # the current term's courses were picked (attendance estimation).
    email                  = db.Column(db.String(160), default="")
    email_verified         = db.Column(db.Boolean, default=False)
    origin                 = db.Column(db.String(20),  default="")
    current_year           = db.Column(db.Integer, default=0)
    current_term           = db.Column(db.String(20), default="")  # fall | spring | summer (2026-12-11 item 13)
    term_started_at        = db.Column(db.DateTime, nullable=True)
    # v19 (comment 9): an official account whose faculty subscription
    # ended is FROZEN during the retention window — login and platform
    # launch are refused, but nothing is deleted, and reactivation
    # restores the account exactly as it was.
    account_frozen         = db.Column(db.Boolean, default=False)
    updated_at             = db.Column(db.DateTime, default=db.func.current_timestamp(),
                                       onupdate=db.func.current_timestamp())

    @property
    def level(self):
        for threshold, name in faculties.academic_rules(
                self.faculty)["level_thresholds"]:
            if self.credit_hours_completed < threshold:
                continue
            return name
        return "senior"

    @property
    def total_hours(self):
        return faculties.academic_rules(self.faculty)["total_hours"]

    def derived_semesters_completed(self):
        """R2-9 (2026-12-12): completed semesters are DERIVED from the
        term-split record — distinct completed terms (year+type) in
        which courses were entered — never typed by the student.
        Legacy/official records without structured terms fall back to
        distinct graded term labels, then to the stored value, so
        existing profiles never break; whenever a real record exists
        the derived value wins for display and use."""
        try:
            rows = Enrollment.query.filter_by(user_id=self.user_id).all()
        except Exception:
            return self.semesters_completed or 0
        structured = {(e.term_year, e.term_type) for e in rows
                      if e.status != "in_progress"
                      and (e.term_year or 0) > 0
                      and e.term_type in ("fall", "spring", "summer")}
        if structured:
            return len(structured)
        labelled = {(e.term or "").strip() for e in rows
                    if (e.status in ("passed", "failed") or e.archived)
                    and (e.term or "").strip()}
        # No structured record: official/legacy counts (stored, advanced
        # by faculty rollover) must not be undercut by incomplete term
        # labels — take the larger. A structured student-built record
        # above is authoritative and wins outright.
        return max(len(labelled), self.semesters_completed or 0)

    @property
    def hours_remaining(self):
        return max(0, self.total_hours - (self.credit_hours_completed or 0))

    def to_dict(self):
        _user = None
        try:
            _user = User.query.get(self.user_id)
        except Exception:
            _user = None
        return {
            "username":               _user.username if _user else "",
            "full_name":              self.full_name,
            "faculty":                self.faculty or "",
            "faculty_name":           faculties.display_name(self.faculty) if self.faculty else "",
            "university":             faculties.university_of_faculty(self.faculty),
            "university_name":        faculties.university_name(
                                          faculties.university_of_faculty(self.faculty)),
            "faculty_has_data":       faculties.has_data(self.faculty),
            "student_id":             self.student_id,
            "group":                  self.group_name or "",
            "specialization":         self.specialization,
            "specialization_name":    SPECIALIZATIONS.get(self.specialization, self.specialization),
            "credit_hours_completed": self.credit_hours_completed,
            "credit_hours_remaining": self.hours_remaining,
            "total_hours_required":   self.total_hours,
            "gpa":                    self.gpa,
            "attendance_rate":        self.attendance_rate,
            "semesters_completed":    self.derived_semesters_completed(),
            "training_done":          self.training_done,
            "level":                  self.level,
            "advisor_id":             self.advisor_id,
            "advisor_name":           advisor_display_name(self.advisor_id),
            "email":                  self.email or "",
            "email_verified":         bool(self.email_verified),
            "origin":                 self.origin or "",
            "current_year":           self.current_year or 0,
            "current_term":           self.current_term or "",
        }

class ReviewRequest(db.Model):
    """طلب مراجعة من مرشد بشري — snapshot لحالة الطالب وقت الطلب"""
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    note          = db.Column(db.Text, default="")
    gpa           = db.Column(db.Float, default=0.0)
    hours         = db.Column(db.Integer, default=0)
    warnings_json = db.Column(db.Text, default="[]")   # early_warnings() snapshot
    status        = db.Column(db.String(20), default="pending", nullable=False)  # pending / done
    advisor_reply = db.Column(db.Text, default="")     # note 33: the advisor's reply message to the student
    replied_at    = db.Column(db.DateTime, nullable=True)
    created_at    = db.Column(db.DateTime, default=db.func.current_timestamp())
    resolved_at   = db.Column(db.DateTime, nullable=True)

    def warnings_list(self):
        try:
            return json.loads(self.warnings_json or "[]")
        except Exception:
            return []

    def to_dict(self, student=None):
        return {
            "id": self.id,
            "user_id": self.user_id,
            "note": self.note or "",
            "gpa": self.gpa,
            "hours": self.hours,
            "warnings": self.warnings_list(),
            "status": self.status,
            "advisor_reply": self.advisor_reply or "",
            "replied_at": str(self.replied_at) if self.replied_at else "",
            "created_at": str(self.created_at) if self.created_at else "",
            "resolved_at": str(self.resolved_at) if self.resolved_at else "",
            "student": student or {},
        }

class UnmatchedQuestion(db.Model):
    """أسئلة معرفتش الطرق الحتمية تجاوبها وعدّت على Gemini — حلقة التعلّم:
    الأدمن يراجعها ويربط أي سؤال باسم مادة كـ alias جديد فيتعلم البوت منه."""
    id          = db.Column(db.Integer, primary_key=True)
    user_id     = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    faculty     = db.Column(db.String(40), default="")
    message     = db.Column(db.Text, nullable=False)
    route       = db.Column(db.String(20), default="gemini")   # where it fell through to
    status      = db.Column(db.String(20), default="pending", nullable=False)  # pending / resolved
    alias_added = db.Column(db.String(300), default="")
    course_code = db.Column(db.String(20), default="")
    created_at  = db.Column(db.DateTime, default=db.func.current_timestamp())
    resolved_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": self.user_id,
            "faculty": self.faculty or "",
            "message": self.message,
            "route": self.route or "",
            "status": self.status,
            "alias_added": self.alias_added or "",
            "course_code": self.course_code or "",
            "created_at": str(self.created_at) if self.created_at else "",
            "resolved_at": str(self.resolved_at) if self.resolved_at else "",
        }

class AdminAccount(db.Model):
    """حساب أدمن خاص بكلية واحدة — ينشئه الـ Super Admin من لوحته.
    الأدمن ده يشوف ويدير بيانات كليته بس (scope = faculty slug).
    الـ Super Admin نفسه مش هنا: هو حساب الـ env (ADMIN_USERNAME/PASSWORD)
    ويشوف كل الكليات."""
    id            = db.Column(db.Integer, primary_key=True)
    username      = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    faculty       = db.Column(db.String(40), default="", nullable=False)  # faculty scope slug (scope_type=faculty|advisor)
    scope_type    = db.Column(db.String(20), default="faculty", nullable=False)  # faculty | university | advisor
    scope_id      = db.Column(db.String(40), default="", nullable=False)  # university slug (scope_type=university)
    display_name  = db.Column(db.String(120), default="")  # human name shown to students (advisors)
    is_active     = db.Column(db.Boolean, default=True, nullable=False)
    # v15 account settings (notes 13/14/15): the password set at creation is
    # TEMPORARY — the holder must replace it at first login; contact email
    # powers password recovery when SMTP is configured; session_version
    # implements sign-out-everywhere (bumping it revokes all other sessions).
    must_change_password = db.Column(db.Boolean, default=False)
    is_tryout     = db.Column(db.Boolean, default=False)  # temporary advisor-tryout (item 21)
    contact_email = db.Column(db.String(160), default="")
    last_login_at = db.Column(db.DateTime, nullable=True)
    session_version = db.Column(db.Integer, default=1)
    created_at    = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        st = self.scope_type or "faculty"
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name or "",
            "scope_type": st,
            "scope_id": self.scope_id or "",
            "scope_name": (faculties.university_name(self.scope_id)
                           if st == "university" else
                           faculties.display_name(self.faculty) if self.faculty else ""),
            "faculty": self.faculty or "",
            "faculty_name": faculties.display_name(self.faculty) if self.faculty else "",
            "university": (self.scope_id if st == "university"
                           else faculties.university_of_faculty(self.faculty)),
            "is_active": bool(self.is_active),
            "must_change_password": bool(self.must_change_password),
            "is_tryout": bool(getattr(self, "is_tryout", False)),
            "contact_email": self.contact_email or "",
            "last_login_at": str(self.last_login_at) if self.last_login_at else "",
            "created_at": str(self.created_at) if self.created_at else "",
        }

class UploadDraft(db.Model):
    """A parsed upload awaiting its owner's preview/confirm (v15 features:
    quiz grades, warning notices, schedule files). Nothing from a draft is
    applied until the owner confirms it."""
    id         = db.Column(db.Integer, primary_key=True)
    owner_id   = db.Column(db.Integer, nullable=False)  # AdminAccount.id
    kind       = db.Column(db.String(30), default="")   # quiz | warnings | schedule
    faculty    = db.Column(db.String(40), default="")
    payload    = db.Column(db.Text, default="{}")       # JSON
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

class QuizGrade(db.Model):
    """A quiz grade uploaded by the student's advisor (note 32)."""
    id          = db.Column(db.Integer, primary_key=True)
    user_id     = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    course_code = db.Column(db.String(20), default="")
    quiz_title  = db.Column(db.String(120), default="")
    score       = db.Column(db.Float, nullable=False)
    max_score   = db.Column(db.Float, default=20.0)
    advisor_id  = db.Column(db.Integer, nullable=True)
    created_at  = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        return {"id": self.id, "course_code": self.course_code,
                "quiz_title": self.quiz_title, "score": self.score,
                "max_score": self.max_score,
                "created_at": str(self.created_at) if self.created_at else ""}

class WarningNotice(db.Model):
    """An official warning notice distributed to one student (notes 35/43):
    the student reads it in his account, prints it, signs (acknowledges)
    and submits it back from the same page."""
    id          = db.Column(db.Integer, primary_key=True)
    user_id     = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    advisor_id  = db.Column(db.Integer, nullable=True)
    title       = db.Column(db.String(200), default="إنذار أكاديمي")
    content     = db.Column(db.Text, default="")
    source_file = db.Column(db.String(200), default="")
    status      = db.Column(db.String(20), default="pending")  # pending | acknowledged
    ack_name    = db.Column(db.String(120), default="")
    ack_at      = db.Column(db.DateTime, nullable=True)
    created_at  = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        return {"id": self.id, "title": self.title, "content": self.content,
                "source_file": self.source_file, "status": self.status,
                "ack_name": self.ack_name or "",
                "ack_at": str(self.ack_at) if self.ack_at else "",
                "created_at": str(self.created_at) if self.created_at else ""}

class AttendanceRecord(db.Model):
    """Per-course attendance (note 34; v16 note 5: split by session type).
    source: platform (university data import / live sync) | trial (student
    self-entry in trial mode — explicitly unverified). v16 note 19: advisors
    no longer upload attendance; it arrives only from the platform."""
    __table_args__ = (db.UniqueConstraint("user_id", "course_code", "session_type",
                                          name="uq_attendance_user_course_type"),)
    id                = db.Column(db.Integer, primary_key=True)
    user_id           = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    course_code       = db.Column(db.String(20), default="")
    session_type      = db.Column(db.String(20), default="lecture")  # lecture | section
    sessions_held     = db.Column(db.Integer, default=0)
    sessions_attended = db.Column(db.Integer, default=0)
    source            = db.Column(db.String(20), default="platform")
    updated_at        = db.Column(db.DateTime, default=db.func.current_timestamp(),
                                  onupdate=db.func.current_timestamp())

class FacultyAttendanceRule(db.Model):
    """v16 note 5c: per-faculty attendance warning/deprivation thresholds,
    set by the faculty admin from his faculty's REAL rules. Values are
    ABSENCE percentages (0–100); NULL = not configured — until configured,
    only the regulation's 75% attendance floor applies (no invented
    thresholds). One row per faculty + session type."""
    __table_args__ = (db.UniqueConstraint("faculty", "session_type",
                                          name="uq_att_rule_faculty_type"),)
    id            = db.Column(db.Integer, primary_key=True)
    faculty       = db.Column(db.String(40), default="")
    session_type  = db.Column(db.String(20), default="lecture")  # lecture | section
    warn1_pct     = db.Column(db.Float, nullable=True)   # absence % → first warning
    warn2_pct     = db.Column(db.Float, nullable=True)   # absence % → second warning
    deprive_pct   = db.Column(db.Float, nullable=True)   # absence % → deprivation (حرمان)
    updated_at    = db.Column(db.DateTime, default=db.func.current_timestamp(),
                              onupdate=db.func.current_timestamp())

    def to_dict(self):
        return {"faculty": self.faculty, "session_type": self.session_type,
                "warn1_pct": self.warn1_pct, "warn2_pct": self.warn2_pct,
                "deprive_pct": self.deprive_pct}

class PlatformConnection(db.Model):
    """v16 note 14: one university platform connection. The sync API key is
    stored ONLY as a SHA-256 hash (the plaintext is shown once, at
    generation). The launch secret must be recoverable to verify HMAC
    signatures, so it is stored server-side and NEVER returned by any API
    after it is set. Ships empty: no connection is pre-configured."""
    __table_args__ = (db.UniqueConstraint("university",
                                          name="uq_platform_connection_university"),)
    id            = db.Column(db.Integer, primary_key=True)
    university    = db.Column(db.String(40), default="")
    platform_name = db.Column(db.String(120), default="")
    platform_url  = db.Column(db.String(300), default="")
    api_key_hash  = db.Column(db.String(64), default="")
    api_key_prefix = db.Column(db.String(16), default="")
    launch_secret = db.Column(db.String(200), default="")
    is_active     = db.Column(db.Boolean, default=True)
    created_at    = db.Column(db.DateTime, default=db.func.current_timestamp())
    updated_at    = db.Column(db.DateTime, default=db.func.current_timestamp(),
                              onupdate=db.func.current_timestamp())

    def to_dict(self):
        return {"university": self.university,
                "platform_name": self.platform_name or "",
                "platform_url": self.platform_url or "",
                "has_sync_key": bool(self.api_key_hash),
                "key_prefix": self.api_key_prefix or "",
                "launch_configured": bool(self.launch_secret),
                "is_active": bool(self.is_active)}

class SyncLog(db.Model):
    """v16 note 14: one row per platform sync call (visible to the
    university admin of that university only)."""
    id          = db.Column(db.Integer, primary_key=True)
    university  = db.Column(db.String(40), default="")
    kind        = db.Column(db.String(30), default="")   # students|grades|assignments|attendance|multi
    stage       = db.Column(db.String(20), default="commit")  # preview | commit
    valid_rows  = db.Column(db.Integer, default=0)
    error_rows  = db.Column(db.Integer, default=0)
    applied     = db.Column(db.Text, default="")          # JSON of applied counts
    created_at  = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        try:
            applied = json.loads(self.applied) if self.applied else {}
        except Exception:
            applied = {}
        return {"id": self.id, "university": self.university,
                "kind": self.kind, "stage": self.stage,
                "valid_rows": self.valid_rows, "error_rows": self.error_rows,
                "applied": applied,
                "created_at": str(self.created_at) if self.created_at else ""}

class LaunchNonce(db.Model):
    """v16 note 14: replay protection for platform launch tokens — each
    nonce may be used exactly once."""
    id         = db.Column(db.Integer, primary_key=True)
    nonce      = db.Column(db.String(64), unique=True, nullable=False)
    university = db.Column(db.String(40), default="")
    expires_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

class Notification(db.Model):
    """In-account student notification (note 36)."""
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    kind       = db.Column(db.String(30), default="general")
    title      = db.Column(db.String(200), default="")
    body       = db.Column(db.Text, default="")
    is_read    = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "title": self.title,
                "body": self.body, "is_read": bool(self.is_read),
                "created_at": str(self.created_at) if self.created_at else ""}

class AdvisorNote(db.Model):
    """A PRIVATE follow-up note an advisor keeps about his student (note 33).
    Never visible to the student or to any other account."""
    id         = db.Column(db.Integer, primary_key=True)
    advisor_id = db.Column(db.Integer, nullable=False)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    text       = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        return {"id": self.id, "text": self.text,
                "created_at": str(self.created_at) if self.created_at else ""}

class FacultyDate(db.Model):
    """An important date/schedule entry for a faculty (notes 37/38):
    exam timetable, exam committee/seating, lecture/section schedule, or a
    general date. One-off entries carry `date`; weekly recurring entries
    (lectures/sections) carry `weekday` (0=Monday .. 6=Sunday). Targeting
    fields left empty apply to the whole faculty."""
    id             = db.Column(db.Integer, primary_key=True)
    faculty        = db.Column(db.String(40), default="")
    kind           = db.Column(db.String(20), default="general")  # exam | committee | lecture | section | general
    title          = db.Column(db.String(200), default="")
    course_code    = db.Column(db.String(20), default="")
    specialization = db.Column(db.String(30), default="")
    group_name     = db.Column(db.String(40), default="")
    level          = db.Column(db.Integer, default=0)   # 0 = all levels
    date           = db.Column(db.Date, nullable=True)
    weekday        = db.Column(db.Integer, nullable=True)
    time_text      = db.Column(db.String(60), default="")
    location       = db.Column(db.String(120), default="")
    details        = db.Column(db.String(300), default="")
    created_by     = db.Column(db.Integer, nullable=True)
    created_at     = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        return {"id": self.id, "faculty": self.faculty, "kind": self.kind,
                "title": self.title, "course_code": self.course_code,
                "specialization": self.specialization,
                "group": self.group_name or "", "level": self.level,
                "date": self.date.isoformat() if self.date else "",
                "weekday": self.weekday, "time_text": self.time_text,
                "location": self.location, "details": self.details}

class LoginLock(db.Model):
    """Failed-login tracking for lockout (note 41): after
    LOGIN_MAX_FAILS consecutive failures the key (kind:username) is
    locked for LOGIN_LOCK_MINUTES."""
    id           = db.Column(db.Integer, primary_key=True)
    key          = db.Column(db.String(160), unique=True, nullable=False)
    fails        = db.Column(db.Integer, default=0)
    locked_until = db.Column(db.DateTime, nullable=True)
    updated_at   = db.Column(db.DateTime, default=db.func.current_timestamp(),
                             onupdate=db.func.current_timestamp())

class AuditLog(db.Model):
    """Audit trail of sensitive changes (note 41): who did what, when.
    Entries carry the actor's scope (faculty/university) so each admin
    sees only his own scope's trail; details hold counts and identifiers
    only — never grade values or student content."""
    id         = db.Column(db.Integer, primary_key=True)
    actor      = db.Column(db.String(120), default="")
    actor_kind = db.Column(db.String(20), default="")   # owner|university|faculty|advisor|student|system
    action     = db.Column(db.String(60), default="")
    target     = db.Column(db.String(200), default="")
    details    = db.Column(db.String(500), default="")
    faculty    = db.Column(db.String(40), default="")
    university = db.Column(db.String(40), default="")
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

    def to_dict(self):
        return {"id": self.id, "actor": self.actor,
                "actor_kind": self.actor_kind, "action": self.action,
                "target": self.target, "details": self.details,
                "faculty": self.faculty, "university": self.university,
                "created_at": str(self.created_at) if self.created_at else ""}

class PasswordResetToken(db.Model):
    """One-time admin password-reset token (only its SHA-256 hash is stored)."""
    id         = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey('admin_account.id'),
                           nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at    = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

class PasswordResetCode(db.Model):
    """2026-12-18: forgot-password 6-digit email code for students and
    DB admin accounts. Only the hash is stored; 10-minute expiry;
    attempts capped; one-time use. account_kind: student | admin."""
    id           = db.Column(db.Integer, primary_key=True)
    account_kind = db.Column(db.String(20), nullable=False, index=True)
    account_id   = db.Column(db.Integer, nullable=False, index=True)
    email        = db.Column(db.String(160), nullable=False, index=True)
    code_hash    = db.Column(db.String(64), nullable=False)
    expires_at   = db.Column(db.DateTime, nullable=False)
    attempts     = db.Column(db.Integer, default=0)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    used_at      = db.Column(db.DateTime, nullable=True)


class RegistrationCode(db.Model):
    """2026-12-11 (Yossef): email ownership is proven DURING account
    creation with a 6-digit code sent to the email, entered in the
    registration form — no link, no unverified-account login wall.
    Only the hash is stored; 10-minute expiry; attempts capped."""
    id         = db.Column(db.Integer, primary_key=True)
    email      = db.Column(db.String(160), nullable=False, index=True)
    code_hash  = db.Column(db.String(64), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    attempts   = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    used_at    = db.Column(db.DateTime, nullable=True)


class EmailChangeCode(db.Model):
    """R2-4 (2026-12-12): changing the account email is confirmed with a
    6-digit code sent to the NEW address (same discipline as the
    registration code: only the hash is stored, 10-minute expiry,
    attempts capped, bound to the requesting user + new address)."""
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'),
                           nullable=False, index=True)
    new_email  = db.Column(db.String(160), nullable=False)
    code_hash  = db.Column(db.String(64), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    attempts   = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    used_at    = db.Column(db.DateTime, nullable=True)


class EmailVerificationToken(db.Model):
    """v19 (comments 1+2): one-time student email-verification token —
    same discipline as PasswordResetToken: only the SHA-256 hash is
    stored, one-time use, expiring. `new_email` is the address being
    proven: at registration it equals the profile email; in settings it
    is the requested replacement address, applied only on confirm."""
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'),
                           nullable=False, index=True)
    new_email  = db.Column(db.String(160), default="")
    token_hash = db.Column(db.String(64), nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at    = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

class DeletedAccountNotice(db.Model):
    """v19 (comment 3ز): minimal tombstone for a self-registered account
    deleted by the subscription-activation protocol — username/email,
    faculty, university, deletion date ONLY (no content of any kind).
    Its single purpose is showing the student the deletion notice when
    he tries to log in with the old credentials. It is purged the
    moment the notice has been shown at a login attempt, or when the
    retention cap (TOMBSTONE_MAX_DAYS) passes — whichever comes first."""
    id         = db.Column(db.Integer, primary_key=True)
    username   = db.Column(db.String(80), default="", index=True)
    email      = db.Column(db.String(160), default="")
    faculty    = db.Column(db.String(40), default="")
    university = db.Column(db.String(40), default="")
    email_sent = db.Column(db.Boolean, default=False)
    deleted_at = db.Column(db.DateTime, default=db.func.current_timestamp())

class FacultySubscription(db.Model):
    """v19 (comments 3+9): one row per faculty whose REAL subscription was
    activated (its university's platform connection is live and official
    platform accounts for the faculty exist). Lifecycle (status):
      active    — subscription running; self-registration for the
                  faculty is refused server-side (comment 3).
      retention — subscription ENDED (comment 9): connection disabled,
                  official student accounts FROZEN (never deleted),
                  in-scope faculty admins/advisors disabled, the
                  university admin keeps his scoped export, and
                  self-registration STAYS closed. Reactivation inside
                  the window restores everything exactly as it was.
      ended     — retention elapsed and the final purge ran with
                  comment 3's discipline (backup + report + audit);
                  the faculty is back to «موجودة بلائحة» and
                  self-registration reopens if it has a published
                  regulation.
    The row carries the evidence of every step: activation backup,
    verified official accounts, deleted trial accounts (activation),
    frozen counts and disabled admin ids (end), purge backup/report."""
    id            = db.Column(db.Integer, primary_key=True)
    university    = db.Column(db.String(40), default="", index=True)
    faculty       = db.Column(db.String(40), default="", index=True)
    is_active     = db.Column(db.Boolean, default=False)
    status        = db.Column(db.String(20), default="active")
    activated_by  = db.Column(db.String(80), default="")
    activated_at  = db.Column(db.DateTime, nullable=True)
    backup_path   = db.Column(db.String(400), default="")
    official_students_verified = db.Column(db.Integer, default=0)
    deleted_count = db.Column(db.Integer, default=0)
    report        = db.Column(db.Text, default="{}")
    ended_by      = db.Column(db.String(80), default="")
    ended_at      = db.Column(db.DateTime, nullable=True)
    retention_days = db.Column(db.Integer, default=90)
    retention_until = db.Column(db.DateTime, nullable=True)
    frozen_count  = db.Column(db.Integer, default=0)
    purged_count  = db.Column(db.Integer, default=0)
    purge_backup_path = db.Column(db.String(400), default="")
    purge_report  = db.Column(db.Text, default="{}")
    created_at    = db.Column(db.DateTime, default=db.func.current_timestamp())
    updated_at    = db.Column(db.DateTime, default=db.func.current_timestamp(),
                              onupdate=db.func.current_timestamp())

    def to_dict(self):
        from datetime import datetime
        return {"university": self.university, "faculty": self.faculty,
                "faculty_name": faculties.display_name(self.faculty),
                "is_active": bool(self.is_active),
                "status": self.status or "active",
                "activated_by": self.activated_by or "",
                "activated_at": str(self.activated_at) if self.activated_at else "",
                "official_students_verified": self.official_students_verified or 0,
                "deleted_count": self.deleted_count or 0,
                "ended_by": self.ended_by or "",
                "ended_at": str(self.ended_at) if self.ended_at else "",
                "retention_days": self.retention_days or 90,
                "retention_until": str(self.retention_until) if self.retention_until else "",
                "retention_expired": bool(
                    self.status == "retention" and self.retention_until
                    and self.retention_until < datetime.utcnow()),
                "frozen_count": self.frozen_count or 0,
                "purged_count": self.purged_count or 0}

class MemoryNote(db.Model):
    """ذاكرة الطالب — حقائق دائمة يحفظها الوكيل من المحادثات السابقة"""
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    fact       = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())

class ConversationSummary(db.Model):
    """ملخص المحادثة الجارية — سياق الموضوع، منفصل عن ذاكرة الطالب الدائمة.
    Student Memory holds stable facts (specialization, goals); this holds
    where THIS conversation got to, so long chats don't lose the thread
    when only the last turns fit the model window (review 2026-12-10)."""
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    session_id    = db.Column(db.String(100), default="default", nullable=False)
    summary       = db.Column(db.Text, default="")
    turns_covered = db.Column(db.Integer, default=0)
    updated_at    = db.Column(db.DateTime, default=db.func.current_timestamp(),
                              onupdate=db.func.current_timestamp())
    __table_args__ = (db.UniqueConstraint('user_id', 'session_id'),)

class Course(db.Model):
    """المقررات الدراسية (من اللائحة الأكاديمية الرسمية)"""
    # v15: a course code is unique PER FACULTY, not globally — two
    # universities' faculties may share codes (e.g. GEN002) with different
    # rules, and their course rows must never merge into one.
    __table_args__ = (db.UniqueConstraint("faculty", "code",
                                          name="uq_course_faculty_code"),)
    id             = db.Column(db.Integer, primary_key=True)
    code           = db.Column(db.String(20),  nullable=False)
    faculty        = db.Column(db.String(40),  default="cs_ai", nullable=False)
    name           = db.Column(db.String(200), nullable=False)
    credit_hours   = db.Column(db.Integer, nullable=False)
    level          = db.Column(db.Integer, nullable=False)          # 1-4
    semester       = db.Column(db.Integer, nullable=False)          # 1 (fall) or 2 (spring)
    is_elective    = db.Column(db.Boolean, default=False)
    programs       = db.Column(db.String(80), nullable=False, default="ai,bioinformatics,cyber_security")
    prerequisites  = db.relationship('CoursePrerequisite',
                                     foreign_keys='CoursePrerequisite.course_id',
                                     backref='course', lazy=True,
                                     cascade='all, delete-orphan')

    def to_dict(self):
        return {
            "code":           self.code,
            "faculty":        self.faculty,
            "name":           self.name,
            "credit_hours":   self.credit_hours,
            "level":          self.level,
            "semester":       self.semester,
            "is_elective":    self.is_elective,
            "programs":       self.programs.split(","),
            "prerequisites":  _dedup([p.prereq.code for p in self.prerequisites]),
        }

class CoursePrerequisite(db.Model):
    """متطلب سابق: لازم الطالب ينجح في prereq قبل course"""
    id         = db.Column(db.Integer, primary_key=True)
    course_id  = db.Column(db.Integer, db.ForeignKey('course.id'), nullable=False)
    prereq_id  = db.Column(db.Integer, db.ForeignKey('course.id'), nullable=False)
    prereq     = db.relationship('Course', foreign_keys=[prereq_id])

class Enrollment(db.Model):
    """درجات الطالب في المواد (سجل مكتمل/جاري)"""
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    course_id  = db.Column(db.Integer, db.ForeignKey('course.id'), nullable=False)
    grade      = db.Column(db.String(3),  nullable=False)   # A+ .. F / P
    points     = db.Column(db.Float,   nullable=False, default=0.0)
    status     = db.Column(db.String(20), nullable=False, default="passed")  # passed / failed / in_progress
    term       = db.Column(db.String(50), default="")       # مثال: Fall 2024
    term_year  = db.Column(db.Integer, default=0)           # academic year of the term (item 6)
    term_type  = db.Column(db.String(20), default="")       # fall | spring | summer (item 6)
    archived   = db.Column(db.Boolean, default=False)       # note 41: old-term archive flag (display grouping only — still counts in GPA/hours)
    created_at = db.Column(db.DateTime, default=db.func.current_timestamp())
    course     = db.relationship('Course')
    __table_args__ = (db.UniqueConstraint('user_id', 'course_id', name='uq_user_course'),)

    def to_dict(self):
        return {
            "id":           self.id,
            "course_code":  self.course.code if self.course else None,
            "course_name":  self.course.name if self.course else None,
            "credit_hours": self.course.credit_hours if self.course else 0,
            "grade":        self.grade,
            "points":       self.points,
            "status":       self.status,
            "term":         self.term,
            "term_year":    self.term_year or 0,
            "term_type":    self.term_type or "",
            "archived":     bool(self.archived),
        }

class CourseContent(db.Model):
    """Per-course content material (2026-12-11 item 2): text about ONE
    course of ONE faculty, uploaded by that faculty's admin (or the owner
    scoped university->faculty->course). status draft = invisible to
    students/visitors until reviewed and published; published chunks are
    retrieved for the bot inside that faculty only."""
    id           = db.Column(db.Integer, primary_key=True)
    university   = db.Column(db.String(40), default="", index=True)
    faculty      = db.Column(db.String(40), default="", index=True)
    course_code  = db.Column(db.String(20), default="", index=True)
    title        = db.Column(db.String(200), default="")
    body         = db.Column(db.Text, default="")
    status       = db.Column(db.String(20), default="draft")  # draft | published
    source_name  = db.Column(db.String(200), default="")
    created_by   = db.Column(db.String(120), default="")  # actor label (owner / admin username)
    created_at   = db.Column(db.DateTime, default=db.func.current_timestamp())
    updated_at   = db.Column(db.DateTime, default=db.func.current_timestamp(),
                             onupdate=db.func.current_timestamp())
    published_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self, with_body=True):
        out = {"id": self.id, "university": self.university or "",
               "faculty": self.faculty or "",
               "course_code": self.course_code or "",
               "title": self.title or "", "status": self.status or "draft",
               "source_name": self.source_name or "",
               "created_by": self.created_by or "",
               "created_at": str(self.created_at) if self.created_at else "",
               "updated_at": str(self.updated_at) if self.updated_at else "",
               "published_at": str(self.published_at) if self.published_at else "",
               "chars": len(self.body or "")}
        if with_body:
            out["body"] = self.body or ""
        return out

class PublicRateLimit(db.Model):
    """DB-backed rate-limit counters for public endpoints (item 29):
    one row per key+window so limits hold across gunicorn workers."""
    __table_args__ = (db.UniqueConstraint("key", "window_start",
                                          name="uq_public_rate_key_window"),)
    id           = db.Column(db.Integer, primary_key=True)
    key          = db.Column(db.String(200), nullable=False, index=True)
    window_start = db.Column(db.DateTime, nullable=False)
    count        = db.Column(db.Integer, default=0)

def advisor_display_name(advisor_id):
    """Public display name of a student's assigned human advisor ('' if none)."""
    if not advisor_id:
        return ""
    a = AdminAccount.query.get(advisor_id)
    if not a or (a.scope_type or "") != "advisor":
        return ""
    return a.display_name or a.username


