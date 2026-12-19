# -*- coding: utf-8 -*-
"""Admin: owner / university / faculty / advisor dashboards and APIs —
Blueprint extracted from app.py (2026-12-11, split stage 5).
"""
import json
import os
import re
import sys
import threading

from flask import (Blueprint, current_app, jsonify, render_template, request,
                   session)
from werkzeug.security import check_password_hash, generate_password_hash

import agent_tools
import course_content_split
import faculties
import regulation_extract
import route_common
import route_lookup
import route_semantic
from blueprints.chat import ROUTE_LABELS, response_cache
from blueprints.platform import _hash_api_key
from curriculum import SPECIALIZATIONS
from data_import import _IMPORT_APPLIERS, _IMPORT_VALIDATORS
from helpers import (ADMIN_PASSWORD, ADMIN_USERNAME, CURRICULUM_FACULTY,
                     DEMO_UNIVERSITY_SLUG, IS_PRODUCTION,
                     RETENTION_DEFAULT_DAYS, _admin_scope, _admin_scope_type,
                     _attendance_rows, _audit, _date_relevant,
                     _demo_content_visible, _extract_text_upload,
                     _faculty_attendance_rules, _get_draft, _login_failed,
                     _login_lock_response, _login_succeeded, _make_draft,
                     RESET_CODE_NEUTRAL_MSG, _notify, _read_table_upload,
                     _review_student_info, check_password_reset_code,
                     issue_password_reset_code,
                     _subscription_row, connected_platforms, mail_configured,
                     platform_connected, self_registration_open, send_mail,
                     validate_arabic_text, validate_email,
                     validate_english_text, validate_password,
                     validate_username)
from models import (AdminAccount, AdminData, AdvisorNote, AttendanceRecord,
                    AuditLog, Chat, Course, CourseContent,
                    CoursePrerequisite,
                    DeletedAccountNotice, EmailVerificationToken, Enrollment,
                    FacultyAttendanceRule, FacultyDate, FacultySubscription,
                    LaunchNonce, MemoryNote, Notification,
                    PasswordResetToken, PlatformConnection, QuizGrade,
                    ReviewRequest, StudentProfile, SyncLog, UnmatchedQuestion,
                    UploadDraft, User, WarningNotice, advisor_display_name,
                    db, get_site_setting, set_site_setting)

bp = Blueprint("admin", __name__)
base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def admin_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("is_admin"):
            return jsonify({"error": "غير مصرح لك"}), 401
        aid = session.get("admin_account_id")
        if aid:
            # DB admin account: the session must still be valid — account
            # active and session_version unchanged (sign-out-everywhere and
            # password changes bump the version and revoke other sessions).
            acct = AdminAccount.query.get(aid)
            if not acct or not acct.is_active:
                return jsonify({"error": "هذا الحساب موقوف أو محذوف — سجل الدخول من جديد"}), 401
            if (session.get("admin_sv") or 1) != (acct.session_version or 1):
                return jsonify({"error": "انتهت هذه الجلسة (تم تسجيل الخروج من كل الأجهزة) — سجل الدخول من جديد",
                                "session_revoked": True}), 401
            if session.get("must_change_password"):
                # temporary creation password: nothing works until it is
                # replaced (settings + me + logout stay reachable).
                if not request.path.startswith(("/admin/api/settings",
                                                "/admin/api/me",
                                                "/admin/logout")):
                    return jsonify({
                        "error": "يجب تغيير كلمة المرور المؤقتة قبل استخدام لوحة الإدارة",
                        "must_change_password": True}), 403
        return f(*args, **kwargs)
    return decorated

def _current_admin():
    """The signed-in AdminAccount row, or None for the env owner."""
    aid = session.get("admin_account_id")
    return AdminAccount.query.get(aid) if aid else None

def _advisor_own_students():
    """user_id -> StudentProfile for the signed-in advisor's students."""
    acc = _current_admin()
    if not acc or acc.scope_type != "advisor":
        return {}
    return {p.user_id: p for p in
            StudentProfile.query.filter_by(advisor_id=acc.id).all()}

@bp.route("/admin/api/quiz-grades/preview", methods=["POST"])
@admin_required
def api_quiz_preview():
    """Note 32: the advisor uploads a quiz-grade sheet for ONE course and
    quiz title. Rows match HIS students by university ID; unmatched rows
    are reported, never guessed. Nothing is written until commit."""
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "رفع درجات الكويزات متاح للمرشد الأكاديمي فقط (طلابه فقط)"}), 403
    acc = _current_admin()
    course_code = str(request.form.get("course_code") or "").strip().upper()
    quiz_title = str(request.form.get("quiz_title") or "").strip()
    default_max = request.form.get("max_score") or "20"
    f = request.files.get("file")
    if not course_code or not quiz_title or f is None:
        return jsonify({"error": "اختر المقرر وعنوان الكويز والملف"}), 400
    cur = route_lookup._load(acc.faculty or "")
    if not cur or course_code not in cur["by_code"]:
        return jsonify({"error": f"مقرر غير موجود في كلية المرشد: {course_code}"}), 400
    rows, err = _read_table_upload(f)
    if err:
        return jsonify({"error": err}), 400
    mine = _advisor_own_students()
    by_sid = {p.student_id: p for p in mine.values() if p.student_id}
    valid, errors = [], []
    for i, row in enumerate(rows, start=2):
        sid = str(row.get("student_id") or row.get("id") or "").strip()
        raw = row.get("score") or row.get("grade") or row.get("mark") or ""
        raw_max = row.get("max_score") or default_max
        if not sid and not raw:
            continue
        try:
            score = float(raw)
            mx = float(raw_max)
        except (TypeError, ValueError):
            errors.append({"row": i, "message": f"درجة غير صحيحة: {raw}"})
            continue
        prof = by_sid.get(sid)
        if not prof:
            errors.append({"row": i, "message": f"رقم جامعي غير موجود بين طلابك: {sid}"})
            continue
        if score < 0 or score > mx:
            errors.append({"row": i, "message": f"الدرجة {score} خارج النطاق 0..{mx}"})
            continue
        valid.append({"user_id": prof.user_id, "student_id": sid,
                      "name": prof.full_name, "score": score, "max_score": mx})
    draft = _make_draft(acc.id, "quiz", acc.faculty or "",
                        {"course_code": course_code, "quiz_title": quiz_title,
                         "rows": valid})
    return jsonify({"success": True, "draft_id": draft.id,
                    "summary": {"total": len(valid) + len(errors),
                                "valid": len(valid), "errors": len(errors)},
                    "rows": valid, "errors": errors})

@bp.route("/admin/api/quiz-grades/commit", methods=["POST"])
@admin_required
def api_quiz_commit():
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "رفع درجات الكويزات متاح للمرشد الأكاديمي فقط"}), 403
    acc = _current_admin()
    body = request.get_json() or {}
    draft, payload = _get_draft(int(body.get("draft_id") or 0), acc.id, "quiz")
    if draft is None:
        return jsonify({"error": "مسودة غير موجودة — أعد الرفع والمعاينة"}), 404
    mine = _advisor_own_students()
    written = 0
    for r in payload.get("rows", []):
        if r["user_id"] not in mine:
            continue  # scope may have changed since preview — re-check
        db.session.add(QuizGrade(
            user_id=r["user_id"], course_code=payload["course_code"],
            quiz_title=payload["quiz_title"], score=r["score"],
            max_score=r["max_score"], advisor_id=acc.id))
        written += 1
    db.session.delete(draft)
    db.session.commit()
    _audit("quiz_grades.upload", target=payload.get("course_code", ""),
           details=f"quiz={payload.get('quiz_title', '')} rows={written}")
    for r in payload.get("rows", []):
        if r["user_id"] in mine:
            _notify(r["user_id"], "quiz",
                    f"درجة كويز جديدة: {payload['course_code']}",
                    f"{payload['quiz_title']}: {r['score']:g} من {r['max_score']:g}. "
                    "راجعها في تبويب السجل الأكاديمي بحسابك.")
    return jsonify({"success": True, "written": written})

@bp.route("/admin/api/warnings/preview", methods=["POST"])
@admin_required
def api_warnings_preview():
    """Notes 35/43: one combined file of warning notices. The text is split
    into per-student sections by the students' university IDs; sections
    that cannot be matched are returned for the advisor to assign by hand
    in the preview — nothing is delivered before his confirmation."""
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "توزيع الإنذارات متاح للمرشد الأكاديمي فقط (طلابه فقط)"}), 403
    acc = _current_admin()
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "اختر ملف الإنذارات"}), 400
    title = str(request.form.get("title") or "").strip() or "إنذار أكاديمي"
    text, err = _extract_text_upload(f)
    if err:
        return jsonify({"error": err}), 400
    if not text or len(text.strip()) < 10:
        return jsonify({"error": "لم يتم استخراج نص كافٍ من الملف"}), 400
    mine = _advisor_own_students()
    by_sid = {p.student_id: p for p in mine.values() if p.student_id}
    # split by occurrences of the advisor's students' university IDs
    import re as _re
    hits = []
    for sid in by_sid:
        for m in _re.finditer(_re.escape(sid), text):
            hits.append((m.start(), sid))
    hits.sort()
    sections, unmatched = [], []
    if not hits:
        unmatched.append({"index": 0, "text": text.strip()[:4000]})
    else:
        if text[:hits[0][0]].strip():
            unmatched.append({"index": 0,
                              "text": text[:hits[0][0]].strip()[:4000]})
        for i, (pos, sid) in enumerate(hits):
            end = hits[i + 1][0] if i + 1 < len(hits) else len(text)
            prof = by_sid[sid]
            sections.append({"index": i + 1, "user_id": prof.user_id,
                             "student_id": sid, "name": prof.full_name,
                             "text": text[pos:end].strip()[:4000]})
    draft = _make_draft(acc.id, "warnings", acc.faculty or "",
                        {"title": title, "source_file": f.filename or "",
                         "sections": sections, "unmatched": unmatched})
    return jsonify({"success": True, "draft_id": draft.id,
                    "summary": {"matched": len(sections),
                                "unmatched": len(unmatched)},
                    "sections": sections, "unmatched": unmatched})

@bp.route("/admin/api/warnings/commit", methods=["POST"])
@admin_required
def api_warnings_commit():
    """Commit the confirmed distribution. Unmatched sections are delivered
    ONLY to the students the advisor explicitly assigned them to in the
    request body ({assignments: {"<index>": user_id}}); unassigned sections
    are skipped and reported."""
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "توزيع الإنذارات متاح للمرشد الأكاديمي فقط"}), 403
    acc = _current_admin()
    body = request.get_json() or {}
    draft, payload = _get_draft(int(body.get("draft_id") or 0), acc.id,
                                "warnings")
    if draft is None:
        return jsonify({"error": "مسودة غير موجودة — أعد الرفع والمعاينة"}), 404
    mine = _advisor_own_students()
    assignments = body.get("assignments") or {}
    delivered, skipped = 0, 0
    targets = [(s["user_id"], s["text"]) for s in payload.get("sections", [])]
    for u in payload.get("unmatched", []):
        uid = assignments.get(str(u["index"]))
        if uid and int(uid) in mine:
            targets.append((int(uid), u["text"]))
        else:
            skipped += 1
    for uid, text in targets:
        if uid not in mine:
            skipped += 1
            continue
        db.session.add(WarningNotice(
            user_id=uid, advisor_id=acc.id, title=payload.get("title") or "",
            content=text, source_file=payload.get("source_file") or ""))
        delivered += 1
    db.session.delete(draft)
    db.session.commit()
    _audit("warnings.distribute", target=payload.get("source_file", ""),
           details=f"delivered={delivered} skipped={skipped}")
    for uid, _t in targets:
        if uid in mine:
            _notify(uid, "warning",
                    f"إنذار رسمي جديد: {payload.get('title') or 'إنذار أكاديمي'}",
                    "وصل إليك إنذار رسمي من مرشدك الأكاديمي. اقرأه في تبويب "
                    "«مواعيدي وإشعاراتي»، واطبعه ووقّع عليه وسلّمه من حسابك.")
    return jsonify({"success": True, "delivered": delivered,
                    "skipped": skipped})

@bp.route("/admin/api/advisor/students/<int:uid>/notes", methods=["GET", "POST"])
@admin_required
def api_advisor_notes(uid):
    """Note 33: PRIVATE follow-up notes — visible only to this advisor."""
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "المتابعة الخاصة متاحة للمرشد الأكاديمي فقط"}), 403
    acc = _current_admin()
    if uid not in _advisor_own_students():
        return jsonify({"error": "هذا الطالب ليس من طلابك"}), 403
    if request.method == "GET":
        rows = (AdvisorNote.query.filter_by(advisor_id=acc.id, user_id=uid)
                .order_by(AdvisorNote.id.desc()).all())
        return jsonify({"success": True, "notes": [r.to_dict() for r in rows]})
    text = str((request.get_json() or {}).get("text") or "").strip()
    if not text:
        return jsonify({"error": "نص المتابعة فارغ"}), 400
    row = AdvisorNote(advisor_id=acc.id, user_id=uid, text=text[:2000])
    db.session.add(row)
    db.session.commit()
    return jsonify({"success": True, "note": row.to_dict()})

@bp.route("/admin/api/advisor/notes/<int:note_id>", methods=["DELETE"])
@admin_required
def api_advisor_note_delete(note_id):
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "المتابعة الخاصة متاحة للمرشد الأكاديمي فقط"}), 403
    acc = _current_admin()
    row = AdvisorNote.query.filter_by(id=note_id,
                                      advisor_id=acc.id).first_or_404()
    db.session.delete(row)
    db.session.commit()
    return jsonify({"success": True})

@bp.route("/admin/api/review-requests/<int:req_id>/reply", methods=["POST"])
@admin_required
def api_review_reply(req_id):
    """Note 33: the advisor replies WITH a message; the student sees it in
    his account and gets a notification."""
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "الرد على طلبات المراجعة متاح للمرشد الأكاديمي فقط"}), 403
    from datetime import datetime
    acc = _current_admin()
    rr = ReviewRequest.query.get_or_404(req_id)
    profile = StudentProfile.query.filter_by(user_id=rr.user_id).first()
    if not profile or profile.advisor_id != acc.id:
        return jsonify({"error": "هذا الطلب ليس لطالب من طلابك"}), 403
    reply = str((request.get_json() or {}).get("reply") or "").strip()
    if not reply:
        return jsonify({"error": "نص الرد فارغ"}), 400
    rr.advisor_reply = reply[:2000]
    rr.replied_at = datetime.utcnow()
    rr.status = "done"
    rr.resolved_at = datetime.utcnow()
    db.session.commit()
    _notify(rr.user_id, "advisor_reply", "رد مرشدك الأكاديمي على طلب المراجعة",
            reply[:300])
    return jsonify({"success": True,
                    "request": rr.to_dict(_review_student_info(rr.user_id))})

@bp.route("/admin/api/assignments/bulk", methods=["POST"])
@admin_required
def api_assignments_bulk():
    """Note 27: advisor-first assignment — the admin picks an advisor and
    the exact set of his students; everyone else of that advisor in the
    faculty is unassigned. A student can never have two advisors (the
    single advisor_id column enforces it structurally)."""
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "إسناد الطلاب للمرشدين من صلاحيات إدارة الكلية فقط"}), 403
    acc = _current_admin()
    body = request.get_json() or {}
    advisor = AdminAccount.query.filter_by(
        id=int(body.get("advisor_id") or 0), scope_type="advisor",
        faculty=acc.faculty, is_active=True).first()
    if not advisor:
        return jsonify({"error": "مرشد غير موجود في كليتك"}), 404
    wanted = set()
    for uid in body.get("user_ids") or []:
        prof = StudentProfile.query.filter_by(
            user_id=int(uid), faculty=acc.faculty).first()
        if prof:
            wanted.add(prof.user_id)
    current = {p.user_id for p in
               StudentProfile.query.filter_by(advisor_id=advisor.id,
                                              faculty=acc.faculty).all()}
    for uid in current - wanted:
        StudentProfile.query.filter_by(user_id=uid).first().advisor_id = None
    for uid in wanted:
        StudentProfile.query.filter_by(user_id=uid).first().advisor_id = advisor.id
    db.session.commit()
    _audit("assignments.bulk", target=advisor.username,
           details=f"assigned={len(wanted)} unassigned={len(current - wanted)}")
    return jsonify({"success": True, "assigned": len(wanted),
                    "unassigned": len(current - wanted)})

_DATE_KINDS = {"exam": "جدول امتحانات", "committee": "لجان ومراقبة",
               "lecture": "محاضرات", "section": "سكاشن",
               "general": "موعد عام"}

_WEEKDAYS = {"الاثنين": 0, "monday": 0, "الثلاثاء": 1, "tuesday": 1,
             "الأربعاء": 2, "الاربعاء": 2, "wednesday": 2, "الخميس": 3,
             "thursday": 3, "الجمعة": 4, "friday": 4, "السبت": 5,
             "saturday": 5, "الأحد": 6, "الاحد": 6, "sunday": 6}

def _parse_date_value(v):
    from datetime import datetime as _dt
    v = str(v or "").strip()
    if not v:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return _dt.strptime(v, fmt).date()
        except ValueError:
            continue
    return None

def _validate_date_row(row, faculty):
    """Validate one schedule/date row (client-edited preview rows go
    through the same validation at commit — note 43)."""
    kind = str(row.get("kind") or "general").strip()
    kind_map = {"امتحان": "exam", "امتحانات": "exam", "لجنة": "committee",
                "لجان": "committee", "محاضرة": "lecture", "محاضرات": "lecture",
                "سكشن": "section", "قسم": "section", "سكاشن": "section",
                "عام": "general"}
    kind = kind_map.get(kind, kind)
    if kind not in _DATE_KINDS:
        return None, f"نوع غير معروف: {kind}"
    title = str(row.get("title") or "").strip()
    code = str(row.get("course_code") or "").strip().upper()
    if code:
        cur = route_lookup._load(faculty)
        if not cur or code not in cur["by_code"]:
            return None, f"مقرر غير موجود في الكلية: {code}"
        if not title:
            title = cur["by_code"][code]["name"]
    if not title:
        return None, "العنوان مطلوب عندما لا يُذكر رمز المقرر"
    d = _parse_date_value(row.get("date"))
    wd_raw = str(row.get("weekday") or "").strip().lower()
    wd = _WEEKDAYS.get(wd_raw)
    if wd is None and wd_raw:
        try:
            wd = int(wd_raw)
            if not 0 <= wd <= 6:
                wd = None
        except ValueError:
            wd = None
    if d is None and wd is None:
        return None, "يلزم تاريخ محدد أو يوم أسبوعي متكرر"
    try:
        level = int(row.get("level") or 0)
    except (TypeError, ValueError):
        level = 0
    spec = str(row.get("specialization") or "").strip()
    if spec and spec not in SPECIALIZATIONS:
        return None, f"تخصص غير معروف: {spec}"
    return {"faculty": faculty, "kind": kind, "title": title[:200],
            "course_code": code, "specialization": spec,
            "group_name": str(row.get("group") or "").strip()[:40],
            "level": level, "date": d, "weekday": wd,
            "time_text": str(row.get("time_text") or row.get("time") or "").strip()[:60],
            "location": str(row.get("location") or "").strip()[:120],
            "details": str(row.get("details") or "").strip()[:300]}, None

def _dates_scope_guard():
    if _admin_scope_type() not in ("faculty", "advisor"):
        return jsonify({"error": "إدارة المواعيد والجداول من صلاحيات إدارة الكلية والمرشد الأكاديمي فقط"}), 403
    return None

@bp.route("/admin/api/dates", methods=["GET", "POST"])
@admin_required
def api_admin_dates():
    guard = _dates_scope_guard()
    if guard:
        return guard
    acc = _current_admin()
    if request.method == "GET":
        rows = (FacultyDate.query.filter_by(faculty=acc.faculty)
                .order_by(FacultyDate.id.desc()).limit(300).all())
        return jsonify({"success": True, "dates": [r.to_dict() for r in rows]})
    clean, err = _validate_date_row(request.get_json() or {}, acc.faculty)
    if err:
        return jsonify({"error": err}), 400
    row = FacultyDate(created_by=acc.id, **clean)
    db.session.add(row)
    db.session.commit()
    _audit("dates.add", target=clean["title"],
           details=f"kind={clean['kind']} course={clean['course_code']}")
    _notify_date_students(row)
    return jsonify({"success": True, "date": row.to_dict()})

def _notify_date_students(date_row):
    """Notify the students this date actually targets (same relevance
    rules the students' dates page uses)."""
    for prof in StudentProfile.query.filter_by(
            faculty=date_row.faculty).all():
        enrolled = {e.course.code for e in
                    Enrollment.query.filter_by(user_id=prof.user_id).all()
                    if e.course}
        if _date_relevant(date_row, prof, enrolled):
            _notify(prof.user_id, "date",
                    f"موعد جديد يخصك: {date_row.title}",
                    (date_row.date.isoformat() if date_row.date else "موعد أسبوعي متكرر")
                    + (f" — {date_row.time_text}" if date_row.time_text else "")
                    + (f" — {date_row.location}" if date_row.location else ""))

@bp.route("/admin/api/dates/<int:date_id>", methods=["DELETE"])
@admin_required
def api_admin_date_delete(date_id):
    guard = _dates_scope_guard()
    if guard:
        return guard
    acc = _current_admin()
    row = FacultyDate.query.filter_by(id=date_id,
                                      faculty=acc.faculty).first_or_404()
    db.session.delete(row)
    db.session.commit()
    return jsonify({"success": True})

@bp.route("/admin/api/dates/preview", methods=["POST"])
@admin_required
def api_dates_preview():
    """Notes 37/38/43: upload a schedule file (exam timetable, committees,
    lecture/section schedule). CSV/Excel parse directly; a PDF's extracted
    text is scanned for dated/course lines as a best-effort draft — the
    admin reviews and CORRECTS every row in the editable preview before
    commit; nothing is saved at preview time."""
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "رفع ملفات الجداول من صلاحيات إدارة الكلية فقط"}), 403
    acc = _current_admin()
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "اختر ملف الجدول"}), 400
    name = (f.filename or "").lower()
    raw_text = ""
    if name.endswith((".csv", ".xlsx", ".xlsm")):
        rows, err = _read_table_upload(f)
        if err:
            return jsonify({"error": err}), 400
        draft_rows = [{
            "kind": r.get("kind") or "general",
            "title": r.get("title") or "",
            "course_code": r.get("course_code") or "",
            "date": r.get("date") or "",
            "weekday": r.get("weekday") or "",
            "time_text": r.get("time_text") or r.get("time") or "",
            "location": r.get("location") or "",
            "specialization": r.get("specialization") or "",
            "group": r.get("group") or r.get("group_name") or "",
            "level": r.get("level") or "",
            "details": r.get("details") or "",
        } for r in rows]
    else:
        text, err = _extract_text_upload(f)
        if err:
            return jsonify({"error": err}), 400
        raw_text = text
        draft_rows = _scan_schedule_text(text, acc.faculty)
    draft = _make_draft(acc.id, "schedule", acc.faculty,
                        {"rows": draft_rows})
    return jsonify({"success": True, "draft_id": draft.id,
                    "rows": draft_rows, "raw_text": raw_text[:20000],
                    "note": "راجع كل صف وصحّحه قبل التأكيد — لن يُحفظ شيء قبل التأكيد."})

def _scan_schedule_text(text, faculty):
    """Best-effort draft rows from extracted PDF text: lines carrying a
    date or a course code become candidate rows for the admin to fix in
    the preview (note 43: model-extracted rows are always confirmed)."""
    import re as _re
    cur = route_lookup._load(faculty)
    codes = set(cur["by_code"]) if cur else set()
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if len(line) < 6:
            continue
        m = _re.search(r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})", line)
        found = [c for c in codes if _re.search(rf"\b{_re.escape(c)}\b", line)]
        if not m and not found:
            continue
        out.append({"kind": "general", "title": line[:200],
                    "course_code": found[0] if found else "",
                    "date": m.group(1) if m else "", "weekday": "",
                    "specialization": "", "group": "", "level": "",
                    "time_text": "", "location": "", "details": ""})
    return out[:200]

@bp.route("/admin/api/dates/commit", methods=["POST"])
@admin_required
def api_dates_commit():
    """Commit the admin-corrected rows from the preview. Every row is
    re-validated server-side; invalid rows are reported, not saved."""
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "رفع ملفات الجداول من صلاحيات إدارة الكلية فقط"}), 403
    acc = _current_admin()
    body = request.get_json() or {}
    draft, _payload = _get_draft(int(body.get("draft_id") or 0), acc.id,
                                 "schedule")
    if draft is None:
        return jsonify({"error": "مسودة غير موجودة — أعد الرفع والمعاينة"}), 404
    saved, errors, created = 0, [], []
    for i, row in enumerate(body.get("rows") or [], start=1):
        clean, err = _validate_date_row(row, acc.faculty)
        if err:
            errors.append({"row": i, "message": err})
            continue
        obj = FacultyDate(created_by=acc.id, **clean)
        db.session.add(obj)
        created.append(obj)
        saved += 1
    if draft:
        db.session.delete(draft)
    db.session.commit()
    _audit("dates.import", details=f"saved={saved} errors={len(errors)}")
    for obj in created:
        _notify_date_students(obj)
    return jsonify({"success": True, "saved": saved, "errors": errors})

@bp.route("/admin/advisor/report")
@admin_required
def advisor_report_page():
    """Note 33: printable advisor report — his students, most at risk
    first, with their warnings and attendance risks."""
    if _admin_scope_type() != "advisor":
        return "هذا التقرير متاح للمرشد الأكاديمي فقط", 403
    acc = _current_admin()
    profiles = (StudentProfile.query.filter_by(advisor_id=acc.id)
                .order_by(StudentProfile.id).all())
    rows = [_advisor_student_row(p) for p in profiles]
    rows.sort(key=lambda r: (not r["has_probation"],
                             -_SEV_RANK.get(r["max_severity"], 0),
                             r["gpa"], -r["warnings_count"]))
    for r in rows:
        r["attendance"] = [a for a in _attendance_rows(r["user_id"])
                           if a["at_risk"] or a["near_limit"]]
        r["quiz_count"] = QuizGrade.query.filter_by(
            user_id=r["user_id"]).count()
    return render_template("advisor_report.html", advisor=acc.to_dict(),
                           students=rows)

def _is_advisor():
    """True when the signed-in admin is a human academic advisor account."""
    return bool(session.get("is_admin")) and _admin_scope_type() == "advisor"

def _my_advisor_id():
    return session.get("admin_account_id") if _is_advisor() else None

def _advisor_blocked():
    """403 response for general admin endpoints an advisor must not use."""
    return jsonify({"error": "حساب المرشد الأكاديمي له صفحته الخاصة بطلابه فقط"}), 403

def _owner_blocked():
    """403 for student-level / faculty-content endpoints (v12 redesign).

    The platform owner manages the PLATFORM only: the universities registry
    (clients), platform aggregate counts, university-admin accounts and the
    access policy. He must NOT enter a university's private data — individual
    students, their grades/questions/warnings, faculty bot content — that
    data belongs to the university and its own admins."""
    return jsonify({"error": "مالك المنصة يدير المنصة فقط ولا يطّلع على بيانات الطلاب الفردية داخل الجامعات"}), 403

def _my_student_ids():
    """user_ids of the students assigned to the signed-in advisor."""
    aid = _my_advisor_id()
    if not aid:
        return set()
    return {p.user_id for p in StudentProfile.query.filter_by(advisor_id=aid).all()}

def _allowed_faculties():
    """Set of faculty slugs this admin may see/manage.
    None = global scope (owner super admin) — every faculty."""
    if not session.get("is_admin"):
        return set()
    t = _admin_scope_type()
    if t == "global":
        return None
    if t == "university":
        return set(faculties.faculties_of_university(session.get("admin_scope_id", "")))
    return {session.get("admin_faculty", "")} - {""}

def _in_scope(faculty):
    allowed = _allowed_faculties()
    return allowed is None or (faculty or "") in allowed

def _is_super_admin():
    return bool(session.get("is_admin")) and _admin_scope_type() == "global"

def super_admin_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("is_admin"):
            return jsonify({"error": "غير مصرح لك"}), 401
        if not _is_super_admin():
            return jsonify({"error": "إدارة الحسابات متاحة للمسؤول العام فقط"}), 403
        return f(*args, **kwargs)


    return decorated

@bp.route("/admin/api/attendance-rules")
@admin_required
def admin_attendance_rules_get():
    """v16 note 5c: the faculty's attendance warning/deprivation thresholds.
    Faculty admin only — the thresholds come from HIS faculty's real rules."""
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "قواعد الحضور والغياب يحددها مسؤول الكلية فقط"}), 403
    fac = _admin_scope()
    rules = _faculty_attendance_rules(fac)
    out = {}
    for stype in ("lecture", "section"):
        r = rules.get(stype) or {}
        out[stype] = {"warn1_pct": r.get("warn1_pct"),
                      "warn2_pct": r.get("warn2_pct"),
                      "deprive_pct": r.get("deprive_pct")}
    return jsonify({"success": True, "faculty": fac, "rules": out,
                    "regulation_floor_pct": 75})

@bp.route("/admin/api/attendance-rules", methods=["POST"])
@admin_required
def admin_attendance_rules_save():
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "قواعد الحضور والغياب يحددها مسؤول الكلية فقط"}), 403
    fac = _admin_scope()
    body = request.get_json() or {}
    parsed = {}
    for stype in ("lecture", "section"):
        spec = body.get(stype) or {}
        vals = {}
        for key in ("warn1_pct", "warn2_pct", "deprive_pct"):
            v = spec.get(key)
            if v is None or v == "":
                vals[key] = None
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                return jsonify({"error": "نسب الغياب يجب أن تكون أرقاماً بين 0 و100"}), 400
            if fv < 0 or fv > 100:
                return jsonify({"error": "نسب الغياب يجب أن تكون بين 0 و100"}), 400
            vals[key] = fv
        seq = [vals[k] for k in ("warn1_pct", "warn2_pct", "deprive_pct")
               if vals[k] is not None]
        if seq != sorted(seq):
            return jsonify({"error": "ترتيب الحدود غير صحيح: الإنذار الأول ≤ الإنذار الثاني ≤ الحرمان"}), 400
        parsed[stype] = vals
    for stype, vals in parsed.items():
        row = FacultyAttendanceRule.query.filter_by(
            faculty=fac, session_type=stype).first()
        if not row:
            row = FacultyAttendanceRule(faculty=fac, session_type=stype)
            db.session.add(row)
        row.warn1_pct = vals["warn1_pct"]
        row.warn2_pct = vals["warn2_pct"]
        row.deprive_pct = vals["deprive_pct"]
    db.session.commit()
    _audit("attendance_rules.change", target=fac,
           details=json.dumps(parsed, ensure_ascii=False))
    return jsonify({"success": True,
                    "rules": _faculty_attendance_rules(fac)})

REG_HEADING = ("النص الرسمي للائحة الكلية كما نشرته إدارة الكلية، ويشمل قواعد "
               "التسجيل وساعات التخرج والمعدل ونسبة الحضور والتدريب ومشروع التخرج:")

UPD_HEADING = "معلومات وتحديثات الكلية كما نشرتها إدارة الكلية:"

SECTION_END = "─" * 40

def _faculty_admin_or_403():
    """(account, None) for a faculty-scoped admin, else (None, 403 reply).
    Owner, university admins and advisors never get the regulation section."""
    if _admin_scope_type() != "faculty":
        return None, (jsonify({
            "error": "قسم لائحة الكلية متاح لمسؤول الكلية فقط، ولكليته هو حصراً"}), 403)
    acc = _current_admin()
    if not acc or not acc.faculty:
        return None, (jsonify({
            "error": "حساب مسؤول الكلية هذا غير مرتبط بكلية"}), 403)
    return acc, None

def _regulation_target(create=False):
    """v19 (comment 5): resolve WHICH faculty a regulation call acts on.
    Returns (faculty_slug, error_response).

    - Faculty admin: ALWAYS his own faculty (scope forced server-side);
      a parameter naming another faculty is refused.
    - Owner: the faculty named in the request, which must exist in the
      system under the named university — EXCEPT on upload calls with
      create=True, where a faculty not yet in the system gets its
      registry entry created under the chosen university on the spot
      (content track, independent of subscriptions). Uploading for an
      EXISTING faculty is an update, never an error or a duplicate.
    - University admins and advisors never reach the regulation section.
    The owner path reads no student data — the v12 boundary stands."""
    t = _admin_scope_type()
    if request.method in ("GET", "DELETE"):
        src = request.args
    elif request.is_json:
        src = request.get_json(silent=True) or {}
    else:
        src = request.form
    asked = str(src.get("faculty") or "").strip()
    if t == "faculty":
        acc = _current_admin()
        if not acc or not acc.faculty:
            return None, (jsonify({
                "error": "حساب مسؤول الكلية هذا غير مرتبط بكلية"}), 403)
        if asked and asked != acc.faculty:
            return None, (jsonify({
                "error": "لا يمكنك التعامل مع لائحة كلية أخرى"}), 403)
        return acc.faculty, None
    if t == "global":
        university = str(src.get("university") or "").strip()
        if not university or not faculties.university(university):
            return None, (jsonify({
                "error": "اختر الجامعة أولاً ثم الكلية التابعة لها"}), 400)
        if asked and faculties.get(asked):
            owner_uni = faculties.university_of_faculty(asked)
            if university and owner_uni and owner_uni != university:
                return None, (jsonify({
                    "error": "هذه الكلية تابعة لجامعة أخرى — اللائحة "
                             "تُربط بكلية واحدة في جامعة واحدة"}), 400)
            return asked, None
        if create:
            if not university or not faculties.university(university):
                return None, (jsonify({
                    "error": "اختر الجامعة من قائمة النظام أولاً"}), 400)
            name_ar = str(src.get("name_ar") or "").strip()
            name_en = str(src.get("name_en") or "").strip()
            err = (validate_arabic_text(name_ar, "اسم الكلية بالعربية")
                   or validate_english_text(name_en,
                                             "اسم الكلية بالإنجليزية"))
            if err:
                return None, (jsonify({"error": err}), 400)
            slug = asked or re.sub(r"_+", "_", re.sub(
                r"[^a-z0-9_]+", "_", name_en.lower()).strip("_"))
            if not slug:
                return None, (jsonify({
                    "error": "تعذر اشتقاق كود الكلية من اسمها"}), 400)
            err = _ensure_faculty_registry_entry(university, slug,
                                                 name_ar, name_en)
            if err:
                return None, (jsonify({"error": err}), 400)
            return slug, None
        return None, (jsonify({
            "error": "اختر الجامعة والكلية من قوائم النظام أولاً"}), 400)
    return None, (jsonify({
        "error": "قسم لائحة الكلية متاح لمسؤول الكلية (لكليته هو فقط) "
                  "أو لمالك المنصة (لأي كلية يختارها من القوائم)"}), 403)

def _ensure_faculty_folder(slug):
    """Create faculties/<slug>/config.json from the registry names when
    the faculty is known (e.g. a known_names entry) but has no folder
    yet — publishing must never fail just for that."""
    cfg_path = os.path.join(_faculty_folder(slug), "config.json")
    if os.path.isfile(cfg_path):
        return
    info = faculties.get(slug) or {}
    os.makedirs(_faculty_folder(slug), exist_ok=True)
    cfg = {"slug": slug, "status": "no_data",
           "name_ar": info.get("name_ar") or slug,
           "name_en": info.get("name_en") or slug,
           "aliases": info.get("aliases") or [], "rules": {}}
    tmp = cfg_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, cfg_path)

def _activate_faculty_config(slug):
    """After a regulation publish: flip the faculty's config status to
    active when its knowledge text now exists, so the faculty becomes
    visible (registration, bot data) exactly at publish — never before."""
    _ensure_faculty_folder(slug)
    cfg_path = os.path.join(_faculty_folder(slug), "config.json")
    kpath = os.path.join(_faculty_folder(slug), "knowledge.txt")
    text = ""
    if os.path.isfile(kpath):
        with open(kpath, encoding="utf-8", errors="ignore") as f:
            text = f.read().strip()
    if not text:
        return
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)
    if cfg.get("status") != "active":
        cfg["status"] = "active"
        tmp = cfg_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, cfg_path)

def _faculty_folder(slug):
    return os.path.join(base_dir, "faculties", slug)

def _replace_knowledge_section(slug, heading, body):
    """Insert or replace one published section inside the faculty's
    knowledge.txt. A section starts at its heading line and ends at the
    SECTION_END line. An empty body removes the section. The rest of the
    file is left untouched."""
    path = os.path.join(_faculty_folder(slug), "knowledge.txt")
    text = ""
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
    lines = text.split("\n")
    start = next((i for i, ln in enumerate(lines)
                  if ln.strip() == heading), None)
    if start is not None:
        end = start + 1
        while end < len(lines) and lines[end].strip() != SECTION_END:
            end += 1
        if end < len(lines):
            end += 1                    # drop the END line itself too
        lines = lines[:start] + lines[end:]
    if body and body.strip():
        section = [heading] + body.strip().split("\n") + [SECTION_END]
        lines = (lines + [""] + section) if any(
            ln.strip() for ln in lines) else section
    out = "\n".join(lines).strip() + "\n"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(out)

def _refresh_faculty_knowledge(slug):
    """After a publish: reload the faculty registry from disk and drop the
    faculty's cached semantic index so the bot answers from the new text.
    The on-disk embeddings file is refreshed in the background when an
    embedder is available; passages missing from it are embedded on demand
    at runtime either way, so a stale file is slower, never wrong."""
    faculties.load()
    try:
        route_lookup.reload()
    except Exception:
        pass
    for _k in [k for k in response_cache if k and k[0] == slug]:
        response_cache.pop(_k, None)
    for lang in ("ar", "en"):
        route_semantic._chunk_cache.pop((slug, lang), None)
    route_semantic._faq_cache.pop(slug, None)

    def _bg():
        try:
            emb = route_semantic._get_embedder()
            if emb is not None:
                route_semantic.build_file(slug, emb)
                route_semantic._seeded.discard(slug)
        except Exception as e:
            print(f"[regulation] embeddings rebuild for {slug} skipped: {e}",
                  flush=True)
    threading.Thread(target=_bg, daemon=True).start()

def _apply_regulation_rules(slug, values):
    """Write the non-null extracted values into faculties/<slug>/config.json
    "rules" (atomically). Returns (changes {key: [old, new]}, error)."""
    path = os.path.join(_faculty_folder(slug), "config.json")
    if not os.path.isfile(path):
        return None, "ملف إعدادات الكلية غير موجود على الخادم"
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    rules = cfg.setdefault("rules", {})
    changes = {}
    for spec in regulation_extract.FIELD_SPECS:
        key = spec["key"]
        if key not in values:
            continue
        node = rules
        for part in spec["config_path"][:-1]:
            node = node.setdefault(part, {})
        leaf = spec["config_path"][-1]
        old = node.get(leaf)
        if old != values[key]:
            changes[key] = [old, values[key]]
            node[leaf] = values[key]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return changes, None

def _apply_regulation_prereqs(slug, prereqs):
    """Apply extracted prerequisites to the faculty's own prereq data:
    faculties/<slug>/curriculum.json, plus DB course rows when the faculty
    has any. Returns (applied_codes, skipped_codes) — unknown course codes
    are reported, never silently merged."""
    applied, skipped = [], []
    if not prereqs:
        return applied, skipped
    cpath = os.path.join(_faculty_folder(slug), "curriculum.json")
    known = set()
    if os.path.isfile(cpath):
        with open(cpath, encoding="utf-8") as f:
            data = json.load(f)
        by_code = {str(c.get("code") or "").upper(): c
                   for c in data.get("courses", [])}
        changed = False
        for item in prereqs:
            course = by_code.get(item["course"])
            if course is None:
                continue
            known.add(item["course"])
            if course.get("prerequisites", []) != item["prerequisites"]:
                course["prerequisites"] = item["prerequisites"]
                changed = True
        if changed:
            tmp = cpath + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, cpath)
    for item in prereqs:
        course = Course.query.filter_by(faculty=slug,
                                        code=item["course"]).first()
        if course is not None:
            known.add(item["course"])
            CoursePrerequisite.query.filter_by(course_id=course.id).delete()
            for pcode in item["prerequisites"]:
                pre = Course.query.filter_by(faculty=slug, code=pcode).first()
                if pre:
                    db.session.add(CoursePrerequisite(
                        course_id=course.id, prereq_id=pre.id))
        if item["course"] in known:
            applied.append(item["course"])
        else:
            skipped.append(item["course"])
    db.session.commit()
    return applied, skipped

def _regulation_name_check(text, faculty):
    """Item 26: compare university/faculty names found inside the
    uploaded regulation with the selected ones. Returns dict with
    status ok|not_found|mismatch and a human warning. A mismatch blocks
    publish until the uploader explicitly confirms."""
    uni = faculties.university_of_faculty(faculty)
    uni_name = faculties.university_name(uni)
    fac = faculties.get(faculty) or {}
    norm_text = faculties.normalize(text or "")
    def _found(name):
        toks = [t for t in faculties._tokens(name or "")
                if t not in ("كليه", "جامعه", "faculty", "of", "university")]
        return bool(toks) and all(t in norm_text for t in toks)
    uni_found = _found(uni_name)
    fac_found = _found(fac.get("name_ar")) or _found(fac.get("name_en"))
    other_uni = [u["name_ar"] for u in faculties.universities()
                 if u["slug"] != uni and _found(u["name_ar"])]
    other_fac = [f["name_ar"] for f in faculties.all_known()
                 if f["slug"] != faculty
                 and faculties.university_of_faculty(f["slug"]) == uni
                 and _found(f["name_ar"])]
    if (other_uni and not uni_found) or (other_fac and not fac_found):
        return {"status": "mismatch",
                "warning": "تنبيه: أسماء داخل الملف لا تطابق الاختيار — "
                           f"الملف يذكر: {'، '.join(other_uni + other_fac)} "
                           f"بينما اخترت {uni_name} / {fac.get('name_ar', faculty)}. "
                           "لن يُنشر قبل تأكيدك الصريح أن الاختيار صحيح."}
    if not uni_found and not fac_found:
        return {"status": "not_found",
                "warning": "لم يُعثر داخل الملف على اسم الجامعة أو الكلية "
                           "المختارة — راجع أن الملف يخص "
                           f"{uni_name} / {fac.get('name_ar', faculty)} قبل النشر."}
    return {"status": "ok", "warning": ""}

def _regulation_draft_row(faculty):
    return (UploadDraft.query.filter_by(kind="regulation", faculty=faculty)
            .order_by(UploadDraft.id.desc()).first())

def _draft_json(row):
    if not row:
        return None
    try:
        p = json.loads(row.payload or "{}")
    except Exception:
        p = {}
    return {"id": row.id, "filename": p.get("filename", ""),
            "created_at": str(row.created_at) if row.created_at else "",
            "status": p.get("status", "draft"),
            "extraction_status": p.get("extraction_status", ""),
            "extraction_error": p.get("extraction_error", ""),
            "text": p.get("text", ""),
               "values": p.get("values", {}),
            "name_check": p.get("name_check", {}),
            "prerequisites": p.get("prerequisites", [])}

def _save_draft_payload(row, payload):
    row.payload = json.dumps(payload, ensure_ascii=False)
    db.session.commit()

def _run_regulation_extraction(payload):
    """Run the model extraction over the draft text, in place. Returns an
    honest error message, or None on success. On ModelNotConfigured the
    draft text is kept intact and the status says so — values are never
    faked or defaulted."""
    try:
        result = regulation_extract.extract(payload.get("text") or "")
    except regulation_extract.ModelNotConfigured as e:
        payload["extraction_status"] = "needs_model"
        payload["extraction_error"] = str(e)
        return str(e)
    except Exception as e:
        payload["extraction_status"] = "failed"
        payload["extraction_error"] = f"تعذر الاستخراج التلقائي من الملف: {e}"
        return payload["extraction_error"]
    payload["values"] = result.get("values", {})
    payload["prerequisites"] = result.get("prerequisites", [])
    payload["extraction_status"] = "done"
    payload["extraction_error"] = ""
    return None

def _update_items(faculty):
    rows = (UploadDraft.query.filter_by(kind="faculty_update",
                                        faculty=faculty)
            .order_by(UploadDraft.id.asc()).all())
    out = []
    for r in rows:
        try:
            p = json.loads(r.payload or "{}")
        except Exception:
            p = {}
        out.append({"id": r.id, "title": p.get("title", ""),
                    "source": p.get("source", "text"),
                    "filename": p.get("filename", ""),
                    "status": p.get("status", "draft"),
                    "text": p.get("text", ""),
                    "created_at": str(r.created_at) if r.created_at else ""})
    return out

def _sync_updates_section(faculty):
    """Regenerate the published-updates section of the faculty's knowledge
    from its published update items, then refresh the bot's index."""
    parts = []
    for item in _update_items(faculty):
        if item["status"] == "published" and item["text"].strip():
            parts.append(f"{item['title']}: {item['text']}"
                         if item["title"] else item["text"])
    _replace_knowledge_section(faculty, UPD_HEADING, "\n\n".join(parts))
    _refresh_faculty_knowledge(faculty)

@bp.route("/admin/api/regulation")
@admin_required
def admin_regulation_state():
    """v17 note 20 + v19 comment 5: regulation section state. Faculty
    admin: his own faculty only. Owner: the faculty he picked from the
    system lists (university + faculty parameters)."""
    faculty, err = _regulation_target()
    if err:
        return err
    return jsonify({
        "success": True, "faculty": faculty,
        "faculty_name": faculties.display_name(faculty),
        "university": faculties.university_of_faculty(faculty),
        "live_rules": faculties.rules(faculty),
        "has_data": faculties.has_data(faculty),
        "model_available": regulation_extract.model_available(),
        "draft": _draft_json(_regulation_draft_row(faculty)),
        "updates": _update_items(faculty),
        "fields": [{"key": s["key"], "label_ar": s["label_ar"]}
                   for s in regulation_extract.FIELD_SPECS],
    })

@bp.route("/admin/api/regulation/upload", methods=["POST"])
@admin_required
def admin_regulation_upload():
    """Upload the faculty's official regulation file -> text extracted ->
    model extraction into a DRAFT. Nothing goes live here. v19 comment 5:
    the target faculty comes from _regulation_target — for the owner an
    unknown faculty is CREATED in the registry under his chosen
    university; re-uploading an existing faculty's regulation replaces
    its draft (an update), never an error or a duplicate."""
    faculty, err = _regulation_target(create=True)
    if err:
        return err
    acc = _current_admin()
    owner_id = acc.id if acc else 0
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "اختر ملف اللائحة أولاً"}), 400
    text, xerr = _extract_text_upload(f)
    if xerr:
        return jsonify({"error": xerr}), 400
    if not text or len(text.strip()) < 20:
        return jsonify({"error": "الملف لا يحتوي نصاً كافياً يمكن استخدامه لائحة"}), 400
    old = _regulation_draft_row(faculty)
    if old:
        db.session.delete(old)
        db.session.commit()
    payload = {"filename": f.filename or "", "text": text,
               "status": "draft", "extraction_status": "pending",
               "extraction_error": "", "values": {}, "prerequisites": [],
               "name_check": _regulation_name_check(text, faculty)}
    row = _make_draft(owner_id, "regulation", faculty, payload)
    extract_err = _run_regulation_extraction(payload)
    _save_draft_payload(row, payload)
    _warn = (payload.get("name_check") or {}).get("warning", "")
    return jsonify({"success": True,
                    "message": (("تم حفظ مسودة اللائحة. " + extract_err)
                               if extract_err else
                               "تم استخراج نص اللائحة وأرقامها — راجعها ثم انشرها.")
                               + ((" " + _warn) if _warn else ""),
                    "name_check": payload.get("name_check", {}),
                    "draft": _draft_json(row)})

@bp.route("/admin/api/regulation/extract", methods=["POST"])
@admin_required
def admin_regulation_extract():
    """Re-run the model extraction on the existing draft text (e.g. after
    the model key was configured on the server)."""
    faculty, err = _regulation_target()
    if err:
        return err
    row = _regulation_draft_row(faculty)
    if not row:
        return jsonify({"error": "لا توجد مسودة لائحة بعد — ارفع الملف أولاً"}), 404
    payload = json.loads(row.payload or "{}")
    if payload.get("status") == "published":
        return jsonify({"error": "هذه النسخة منشورة بالفعل — ارفع ملفاً جديداً لاستخراج جديد"}), 400
    extract_err = _run_regulation_extraction(payload)
    _save_draft_payload(row, payload)
    if extract_err:
        return jsonify({"success": False, "error": extract_err,
                        "draft": _draft_json(row)}), 422
    return jsonify({"success": True, "draft": _draft_json(row)})

@bp.route("/admin/api/regulation/correct", methods=["POST"])
@admin_required
def admin_regulation_correct():
    """Correct ONE wrongly extracted value in the draft. This is a
    correction of the model's extraction — not a manual-entry path: it is
    only possible on an existing draft after extraction ran."""
    faculty, err = _regulation_target()
    if err:
        return err
    row = _regulation_draft_row(faculty)
    if not row:
        return jsonify({"error": "لا توجد مسودة لائحة بعد"}), 404
    payload = json.loads(row.payload or "{}")
    if payload.get("status") == "published":
        return jsonify({"error": "هذه النسخة منشورة بالفعل"}), 400
    if payload.get("extraction_status") != "done":
        return jsonify({"error": "التصحيح متاح بعد اكتمال الاستخراج التلقائي أولاً"}), 400
    body = request.get_json() or {}
    key = str(body.get("key") or "")
    spec = next((s for s in regulation_extract.FIELD_SPECS
                 if s["key"] == key), None)
    if not spec:
        return jsonify({"error": "حقل غير معروف"}), 400
    value, needs_review = regulation_extract._validate(
        spec, body.get("value"), "high")
    if needs_review:
        return jsonify({"error": f"قيمة غير صالحة لحقل «{spec['label_ar']}»"}), 400
    values = payload.setdefault("values", {})
    values[key] = {"value": value, "needs_review": False, "corrected": True}
    _save_draft_payload(row, payload)
    return jsonify({"success": True, "draft": _draft_json(row)})

@bp.route("/admin/api/regulation/publish", methods=["POST"])
@admin_required
def admin_regulation_publish():
    """Publish the reviewed draft atomically: structured values become the
    faculty's live config, the regulation text joins its knowledge base
    (semantic index refreshed), prerequisites update its prereq data, and
    the change is audit-logged with old -> new per value. Flagged/empty
    fields are NOT published — the live value stays as it is. v19
    comment 5: publishing for a faculty whose entry was just created
    flips its config status to active, so it becomes visible to
    registration and the bot exactly at publish — atomically replacing
    any previous live regulation (update semantics)."""
    faculty, err = _regulation_target()
    if err:
        return err
    row = _regulation_draft_row(faculty)
    if not row:
        return jsonify({"error": "لا توجد مسودة لائحة بعد"}), 404
    payload = json.loads(row.payload or "{}")
    if payload.get("status") == "published":
        return jsonify({"error": "هذه النسخة منشورة بالفعل"}), 400
    if payload.get("extraction_status") != "done":
        return jsonify({"error": payload.get("extraction_error") or
                        "لا يمكن النشر قبل اكتمال الاستخراج التلقائي ومراجعته"}), 400
    _nc = payload.get("name_check") or _regulation_name_check(
        payload.get("text") or "", faculty)
    _body = request.get_json(silent=True) or {}
    if _nc.get("status") in ("mismatch", "not_found") and \
            not _body.get("confirm_name_mismatch"):
        return jsonify({"error": _nc.get("warning") or
                        "راجع مطابقة أسماء الجامعة والكلية داخل الملف",
                        "name_check": _nc,
                        "needs_name_confirmation": True}), 409
    values = {k: v["value"] for k, v in (payload.get("values") or {}).items()
              if isinstance(v, dict) and v.get("value") is not None}
    prereqs = payload.get("prerequisites") or []
    if not values and not prereqs:
        return jsonify({"error": "لا توجد قيم مستخرجة صالحة للنشر — كل الحقول تحتاج مراجعة أولاً"}), 400
    _ensure_faculty_folder(faculty)
    changes, cerr = _apply_regulation_rules(faculty, values)
    if cerr:
        return jsonify({"error": cerr}), 400
    applied, skipped = _apply_regulation_prereqs(faculty, prereqs)
    _replace_knowledge_section(faculty, REG_HEADING, payload.get("text"))
    _activate_faculty_config(faculty)
    payload["status"] = "published"
    _save_draft_payload(row, payload)
    _refresh_faculty_knowledge(faculty)
    _audit("regulation.publish", target=faculty,
           details=json.dumps({"changes": changes,
                               "prereq_applied": applied,
                               "prereq_skipped": skipped},
                              ensure_ascii=False))
    return jsonify({"success": True, "changes": changes,
                    "prereq_applied": applied, "prereq_skipped": skipped,
                    "message": "تم نشر لائحة الكلية — القيم والنص أصبحا معتمدين لطلاب كليتك الآن."})

@bp.route("/admin/api/regulation/discard", methods=["POST"])
@admin_required
def admin_regulation_discard():
    """Discard the draft. Live config and knowledge stay exactly as they are."""
    faculty, err = _regulation_target()
    if err:
        return err
    row = _regulation_draft_row(faculty)
    if not row:
        return jsonify({"error": "لا توجد مسودة لائحة بعد"}), 404
    payload = json.loads(row.payload or "{}")
    if payload.get("status") == "published":
        return jsonify({"error": "هذه النسخة منشورة بالفعل ولا يمكن تجاهلها"}), 400
    db.session.delete(row)
    db.session.commit()
    return jsonify({"success": True})

@bp.route("/admin/api/regulation/updates", methods=["POST"])
@admin_required
def admin_regulation_update_add():
    """v17 note 20c: add a faculty information/update item as a DRAFT —
    either typed text or an uploaded file (title required)."""
    faculty, err = _regulation_target()
    if err:
        return err
    acc = _current_admin()
    owner_id = acc.id if acc else 0
    if request.files.get("file") is not None:
        f = request.files["file"]
        title = str(request.form.get("title") or "").strip()
        text, xerr = _extract_text_upload(f)
        if xerr:
            return jsonify({"error": xerr}), 400
        source, filename = "file", f.filename or ""
    else:
        body = request.get_json() or {}
        title = str(body.get("title") or "").strip()
        text = str(body.get("text") or "")
        source, filename = "text", ""
    if not title:
        return jsonify({"error": "اكتب عنواناً للمعلومة أو التحديث"}), 400
    if not text or len(text.strip()) < 10:
        return jsonify({"error": "النص قصير جداً — أضف المعلومة كاملة"}), 400
    row = _make_draft(owner_id, "faculty_update", faculty,
                      {"title": title, "text": text, "source": source,
                       "filename": filename, "status": "draft"})
    return jsonify({"success": True, "id": row.id,
                    "updates": _update_items(faculty)})

@bp.route("/admin/api/regulation/updates/<int:item_id>/<action>",
           methods=["POST", "DELETE"])
@admin_required
def admin_regulation_update_action(item_id, action):
    """Publish / unpublish / delete one of the TARGET faculty's update
    items. Publishing makes the item part of the faculty knowledge base
    the bot answers from; unpublishing or deleting removes it again."""
    faculty, err = _regulation_target()
    if err:
        return err
    row = UploadDraft.query.get(item_id)
    if (not row or row.kind != "faculty_update"
            or row.faculty != faculty):
        return jsonify({"error": "العنصر غير موجود في هذه الكلية"}), 404
    if request.method == "DELETE" or action == "delete":
        db.session.delete(row)
        db.session.commit()
        _sync_updates_section(faculty)
        _audit("regulation.update_delete", target=faculty,
               details=f"item {item_id}")
        return jsonify({"success": True,
                        "updates": _update_items(faculty)})
    payload = json.loads(row.payload or "{}")
    if action == "publish":
        payload["status"] = "published"
    elif action == "unpublish":
        payload["status"] = "draft"
    else:
        return jsonify({"error": "إجراء غير معروف"}), 400
    _save_draft_payload(row, payload)
    _sync_updates_section(faculty)
    _audit(f"regulation.update_{action}", target=faculty,
           details=f"item {item_id}: {payload.get('title', '')}")
    return jsonify({"success": True, "updates": _update_items(faculty)})

def _scope_user_ids(scope=None):
    """user_ids of students in this admin's scope.
    Global scope -> None, meaning 'no filtering'. `scope` (a single faculty
    slug) is still honoured for backward compatibility."""
    allowed = _allowed_faculties()
    if allowed is None:
        return None
    if scope is not None:
        allowed = {scope}
    return {p.user_id for p in StudentProfile.query.all()
            if (p.faculty or "") in allowed}

def _student_faculty(user_id):
    p = StudentProfile.query.filter_by(user_id=user_id).first()
    return (p.faculty or "") if p else ""

def _scope_forbidden(scope, faculty):
    """True when this admin tries to touch data outside their scope.
    `scope` is accepted for backward compatibility and ignored."""
    return not _in_scope(faculty)

@bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        data = request.get_json() or {}
        username = data.get("username", "").strip()
        password = data.get("password", "").strip()
        locked = _login_lock_response("admin", username)
        if locked:
            return locked
        # 1) env super admin (the owner) — unchanged behaviour, global scope
        if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
            _login_succeeded("admin", username)
            session.permanent = True
            session["is_admin"] = True
            session["admin_username"] = username
            session["admin_faculty"] = ""
            session["admin_scope_type"] = "global"
            session["admin_scope_id"] = ""
            session["admin_account_id"] = None
            session.pop("admin_sv", None)
            session.pop("must_change_password", None)
            return jsonify({"success": True, "scope": "all", "scope_type": "global"})
        # 2) DB admin accounts: faculty / university / human-advisor scoped
        acct = AdminAccount.query.filter_by(username=username).first()
        if acct and acct.is_active and check_password_hash(acct.password_hash, password):
            from datetime import datetime
            _login_succeeded("admin", username)
            acct.last_login_at = datetime.utcnow()
            db.session.commit()
            session.permanent = True
            session["is_admin"] = True
            session["admin_username"] = acct.username
            session["admin_account_id"] = acct.id
            session["admin_sv"] = acct.session_version or 1
            session["must_change_password"] = bool(acct.must_change_password)
            if (acct.scope_type or "faculty") == "university":
                session["admin_faculty"] = ""
                session["admin_scope_type"] = "university"
                session["admin_scope_id"] = acct.scope_id or ""
                return jsonify({"success": True, "scope_type": "university",
                                "scope": acct.scope_id or ""})
            if (acct.scope_type or "faculty") == "advisor":
                session["admin_faculty"] = acct.faculty or ""
                session["admin_scope_type"] = "advisor"
                session["admin_scope_id"] = acct.faculty or ""
                return jsonify({"success": True, "scope": acct.faculty or "",
                                "scope_type": "advisor"})
            session["admin_faculty"] = acct.faculty or ""
            session["admin_scope_type"] = "faculty"
            session["admin_scope_id"] = acct.faculty or ""
            return jsonify({"success": True, "scope": acct.faculty or "all",
                            "scope_type": "faculty"})
        _login_failed("admin", username)
        return jsonify({"error": "اسم المستخدم أو كلمة المرور غير صحيحة"}), 401
    return render_template("admin_login.html")

@bp.route("/admin/logout", methods=["POST"])
def admin_logout():
    for k in ("is_admin", "admin_username", "admin_faculty",
              "admin_scope_type", "admin_scope_id", "admin_account_id",
              "admin_sv", "must_change_password"):
        session.pop(k, None)
    return jsonify({"success": True})

@bp.route("/admin/api/me")
@admin_required
def admin_me():
    t = _admin_scope_type()
    scope = _admin_scope()
    if t == "global":
        name = "إدارة المنصة"
    elif t == "university":
        name = faculties.university_name(session.get("admin_scope_id", ""))
    else:
        name = faculties.display_name(scope) if scope else ""
    disp = ""
    acct = None
    if session.get("admin_account_id"):
        acct = AdminAccount.query.get(session["admin_account_id"])
        disp = (acct.display_name or "") if acct else ""
    return jsonify({"success": True,
                    "username": session.get("admin_username", ""),
                    "display_name": disp,
                    "is_super": _is_super_admin(),
                    "scope_type": t,
                    "scope_id": session.get("admin_scope_id", ""),
                    "scope_name": name,
                    "university": (session.get("admin_scope_id", "")
                                   if t == "university" else
                                   faculties.university_of_faculty(scope or "")),
                    "faculty": scope or "",
                    "faculty_name": faculties.display_name(scope) if scope else "كل الكليات",
                    "must_change_password": bool(
                        session.get("must_change_password")),
                    "contact_email": (acct.contact_email or "") if acct else "",
                    "last_login_at": (str(acct.last_login_at)
                                      if acct and acct.last_login_at else ""),
                    "email_recovery_active": mail_configured()})

def _my_account():
    aid = session.get("admin_account_id")
    return AdminAccount.query.get(aid) if aid else None

def _owner_env_note():
    return jsonify({"error": "حساب مالك المنصة يُدار من إعدادات بيئة الخادم (ملف .env) ولا يُغيَّر من داخل النظام"}), 403

@bp.route("/admin/api/settings")
@admin_required
def admin_settings_get():
    acct = _my_account()
    if not acct:
        return jsonify({"success": True, "is_owner_env": True,
                        "username": session.get("admin_username", ""),
                        "scope_type": "global",
                        "email_recovery_active": mail_configured(),
                        "note": "بيانات دخول مالك المنصة تُدار من إعدادات بيئة الخادم (ملف .env)."})
    return jsonify({"success": True, "is_owner_env": False,
                    "username": acct.username,
                    "display_name": acct.display_name or "",
                    "contact_email": acct.contact_email or "",
                    "scope_type": acct.scope_type or "faculty",
                    "must_change_password": bool(acct.must_change_password),
                    "last_login_at": str(acct.last_login_at)
                                     if acct.last_login_at else "",
                    "email_recovery_active": mail_configured()})

@bp.route("/admin/api/settings/profile", methods=["POST"])
@admin_required
def admin_settings_profile():
    acct = _my_account()
    if not acct:
        return _owner_env_note()
    body = request.get_json() or {}
    email = str(body.get("contact_email") or "").strip()
    err = validate_email(email)
    if err:
        return jsonify({"error": err}), 400
    if "display_name" in body:
        acct.display_name = str(body.get("display_name") or "").strip()[:120]
    acct.contact_email = email
    db.session.commit()
    return jsonify({"success": True, "display_name": acct.display_name or "",
                    "contact_email": acct.contact_email or ""})

@bp.route("/admin/api/settings/username", methods=["POST"])
@admin_required
def admin_settings_username():
    acct = _my_account()
    if not acct:
        return _owner_env_note()
    body = request.get_json() or {}
    new_name = str(body.get("new_username") or "").strip()
    current = str(body.get("current_password") or "")
    err = validate_username(new_name)
    if err:
        return jsonify({"error": err}), 400
    if not check_password_hash(acct.password_hash, current):
        return jsonify({"error": "كلمة المرور الحالية غير صحيحة"}), 403
    if new_name == ADMIN_USERNAME:
        return jsonify({"error": "اسم المستخدم ده محجوز للمسؤول العام"}), 400
    other = AdminAccount.query.filter_by(username=new_name).first()
    if other and other.id != acct.id:
        return jsonify({"error": "اسم المستخدم موجود قبل كده"}), 400
    if User.query.filter_by(username=new_name).first():
        return jsonify({"error": "اسم المستخدم مستخدم كحساب طالب"}), 400
    acct.username = new_name
    db.session.commit()
    session["admin_username"] = new_name
    return jsonify({"success": True, "username": new_name})

@bp.route("/admin/api/settings/password", methods=["POST"])
@admin_required
def admin_settings_password():
    acct = _my_account()
    if not acct:
        return _owner_env_note()
    body = request.get_json() or {}
    current = str(body.get("current_password") or "")
    new_pw = str(body.get("new_password") or "")
    if not check_password_hash(acct.password_hash, current):
        return jsonify({"error": "كلمة المرور الحالية غير صحيحة"}), 403
    err = validate_password(new_pw)
    if err:
        return jsonify({"error": err}), 400
    acct.password_hash = generate_password_hash(new_pw)
    acct.must_change_password = False
    # a password change revokes every OTHER session; this one survives
    acct.session_version = (acct.session_version or 1) + 1
    db.session.commit()
    session["admin_sv"] = acct.session_version
    session["must_change_password"] = False
    _audit("account.password_change", target=acct.username)
    return jsonify({"success": True})

@bp.route("/admin/api/settings/sign-out-everywhere", methods=["POST"])
@admin_required
def admin_settings_sign_out_everywhere():
    acct = _my_account()
    if not acct:
        return _owner_env_note()
    acct.session_version = (acct.session_version or 1) + 1
    db.session.commit()
    session["admin_sv"] = acct.session_version
    return jsonify({"success": True})

@bp.route("/admin/api/password-reset/status")
def admin_password_reset_status():
    return jsonify({"success": True,
                    "email_recovery_active": mail_configured()})

@bp.route("/admin/api/password-reset/request", methods=["POST"])
def admin_password_reset_request():
    """Forgot password for DB admin accounts: 6-digit code to the
    registered contact email (2026-12-18, replacing the reset link).
    Neutral response — never reveals whether the account/email exists.
    The env owner account has no contact email in the system and is
    managed from the server environment, so no code is issued for it."""
    body = request.get_json() or {}
    ident = str(body.get("username") or body.get("email") or "").strip()
    if not ident:
        return jsonify({"error": "اكتب اسم المستخدم أو البريد الإلكتروني المسجل"}), 400
    acct = (AdminAccount.query.filter_by(username=ident).first()
            or AdminAccount.query.filter_by(
                contact_email=ident.lower()).first())
    dev_code = None
    if acct and acct.is_active and (acct.contact_email or ""):
        issued = issue_password_reset_code(
            "admin", acct.id, acct.contact_email)
        if isinstance(issued, str):
            dev_code = issued
    out = {"success": True, "message": RESET_CODE_NEUTRAL_MSG}
    if dev_code:
        out["dev_code"] = dev_code
    return jsonify(out)


@bp.route("/admin/api/password-reset/confirm-code", methods=["POST"])
def admin_password_reset_confirm_code():
    body = request.get_json() or {}
    ident = str(body.get("username") or body.get("email") or "").strip()
    new_pw = str(body.get("new_password") or "")
    confirm = str(body.get("confirm_password") or "")
    if new_pw != confirm:
        return jsonify({"error": "تأكيد كلمة المرور الجديدة غير مطابق"}), 400
    err = validate_password(new_pw)
    if err:
        return jsonify({"error": err}), 400
    acct = (AdminAccount.query.filter_by(username=ident).first()
            or AdminAccount.query.filter_by(
                contact_email=ident.lower()).first())
    if not acct or not acct.is_active or not (acct.contact_email or ""):
        return jsonify({"error": "الكود غير صحيح — تأكد منه وحاول مرة أخرى"}), 400
    ok, code_err = check_password_reset_code("admin", acct.id,
                                            body.get("code"))
    if not ok:
        return jsonify({"error": code_err}), 400
    acct.password_hash = generate_password_hash(new_pw)
    acct.must_change_password = False
    acct.session_version = (acct.session_version or 1) + 1
    db.session.commit()
    _audit("account.password_reset", target=acct.username,
           details="admin password reset by email code; sessions revoked")
    return jsonify({"success": True,
                    "message": "تم تعيين كلمة المرور الجديدة — يمكنك تسجيل الدخول الآن"})


@bp.route("/admin/reset-password")
def admin_reset_password_page():
    return render_template("reset_password.html",
                           token=request.args.get("token", ""))

@bp.route("/admin/api/password-reset/confirm", methods=["POST"])
def admin_password_reset_confirm():
    import hashlib
    from datetime import datetime
    body = request.get_json() or {}
    token = str(body.get("token") or "")
    new_pw = str(body.get("new_password") or "")
    if not token:
        return jsonify({"error": "رابط الاستعادة غير صالح"}), 400
    row = PasswordResetToken.query.filter_by(
        token_hash=hashlib.sha256(token.encode()).hexdigest()).first()
    if not row or row.used_at or row.expires_at < datetime.utcnow():
        return jsonify({"error": "رابط الاستعادة غير صالح أو منتهي الصلاحية — اطلب رابطاً جديداً"}), 400
    err = validate_password(new_pw)
    if err:
        return jsonify({"error": err}), 400
    acct = AdminAccount.query.get(row.account_id)
    if not acct or not acct.is_active:
        return jsonify({"error": "الحساب غير موجود أو موقوف"}), 400
    acct.password_hash = generate_password_hash(new_pw)
    acct.must_change_password = False
    acct.session_version = (acct.session_version or 1) + 1   # revoke sessions
    row.used_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"success": True,
                    "message": "تم تعيين كلمة المرور الجديدة — يمكنك تسجيل الدخول الآن"})

@bp.route("/admin/dashboard")
def admin_dashboard():
    if not session.get("is_admin"):
        return render_template("admin_login.html")
    return render_template("admin_dashboard.html")

@bp.route("/admin/api/access-policy", methods=["GET"])
@super_admin_required
def admin_get_access_policy():
    return jsonify({"success": True,
                    "self_registration_open": self_registration_open(),
                    "university_login_available": platform_connected(),
                    "connected_platforms": connected_platforms()})

@bp.route("/admin/api/access-policy", methods=["POST"])
@super_admin_required
def admin_set_access_policy():
    body = request.get_json() or {}
    open_ = body.get("self_registration_open")
    if not isinstance(open_, bool):
        return jsonify({"error": "لازم تبعت self_registration_open بقيمة true أو false"}), 400
    set_site_setting("self_registration_open", "true" if open_ else "false")
    _audit("access_policy.change",
           details=f"self_registration_open={open_}")
    return jsonify({"success": True, "self_registration_open": open_})

def _faculty_info_target(src):
    """Item 27: «معلومات وتحديثات الكلية» belongs to the faculty admin;
    the owner keeps it TEMPORARILY but must select university then
    faculty so the update lands in the right faculty's data.
    Returns (faculty, error_response)."""
    t = _admin_scope_type()
    if t == "faculty":
        fac = _admin_scope() or ""
        asked = str(src.get("faculty") or "").strip()
        if asked and asked != fac:
            return None, (jsonify({"error": "لا يمكنك التعامل مع بيانات كلية أخرى"}), 403)
        return fac, None
    if t == "global":
        uni = str(src.get("university") or "").strip()
        fac = str(src.get("faculty") or "").strip()
        if not uni or not faculties.university(uni):
            return None, (jsonify({"error": "اختر الجامعة أولاً"}), 400)
        if fac not in faculties.faculties_of_university(uni):
            return None, (jsonify({"error": "اختر كلية تابعة للجامعة المختارة"}), 400)
        return fac, None
    return None, (jsonify({"error": "معلومات وتحديثات الكلية من اختصاص مسؤول الكلية فقط"}), 403)

@bp.route("/admin/api/data", methods=["GET"])
@admin_required
def admin_get_data():
    if _is_advisor():
        return _advisor_blocked()
    fac, err = _faculty_info_target(request.args)
    if err:
        return err
    rows = (AdminData.query.filter_by(faculty=fac)
            .order_by(AdminData.created_at.desc()).all())
    return jsonify({"success": True, "faculty": fac,
                    "university": faculties.university_of_faculty(fac),
                    "data": [r.to_dict() for r in rows]})

@bp.route("/admin/api/data", methods=["POST"])
@admin_required
def admin_add_data():
    if _is_advisor():
        return _advisor_blocked()
    body  = request.get_json() or {}
    fac, err = _faculty_info_target(body)
    if err:
        return err
    key   = str(body.get("key") or "").strip()
    value = str(body.get("value") or "").strip()
    if not key or not value:
        return jsonify({"error": "الحقلان مطلوبان"}), 400
    uni = faculties.university_of_faculty(fac)
    existing = AdminData.query.filter_by(key=key, faculty=fac).first()
    if existing:
        existing.value = value
        existing.university = uni
    else:
        db.session.add(AdminData(key=key, value=value, faculty=fac,
                                 university=uni))
    db.session.commit()
    for _k in [k for k in response_cache if k and k[0] == fac]:
        response_cache.pop(_k, None)
    _audit("faculty_info.upsert", target=fac, details=key[:120])
    return jsonify({"success": True, "faculty": fac, "university": uni})

@bp.route("/admin/api/data/<int:row_id>", methods=["DELETE"])
@admin_required
def admin_delete_data(row_id):
    if _is_advisor():
        return _advisor_blocked()
    row = AdminData.query.get_or_404(row_id)
    fac, err = _faculty_info_target(
        {"university": faculties.university_of_faculty(row.faculty or ""),
         "faculty": row.faculty or ""})
    if err or fac != (row.faculty or ""):
        return jsonify({"error": "لا يمكنك حذف بيانات خارج نطاق حسابك"}), 403
    db.session.delete(row)
    db.session.commit()
    response_cache.clear()
    return jsonify({"success": True})

def _owner_university_stats():
    """Per-university REAL aggregate statistics for the owner surfaces.

    The registry alone used to inflate every owner number: a university
    row with nine name-only faculty shells counted as 9 faculties, and
    the demo university counted as a university. Now a university is
    COUNTED in the platform totals only when it is real in one of these
    senses: one of its faculties has published data, it has an
    active/retention subscription, or it has recorded students. Each
    university is also classified so the owner can SEE the difference
    settled in v19: «مشتركة» (a real subscription) vs «بياناتها في
    النظام» (its regulation/data is in the system, no subscription) vs
    «مسجلة في السجل فقط» (a registry name only — never counted).
    In production the demo university/faculties are invisible here too
    (the same rule as every other surface). AGGREGATE COUNTS ONLY — the
    v12 owner boundary: no names, no question texts, no individual rows.
    """
    from datetime import datetime, timedelta

    now = datetime.utcnow()
    demo_visible = _demo_content_visible()
    profiles = StudentProfile.query.all()
    profile_by_user = {p.user_id: p for p in profiles}

    subs_by_uni = {}
    for s in FacultySubscription.query.all():
        subs_by_uni.setdefault(s.university, []).append(s)

    stats = {}
    faculty_university = {}
    for uni in faculties.universities():
        uslug = uni["slug"]
        if not demo_visible and uslug == DEMO_UNIVERSITY_SLUG:
            continue
        facs = []
        for f in uni.get("faculties", []):
            if not demo_visible and f["slug"].startswith("demo_"):
                continue
            facs.append({"slug": f["slug"], "name_ar": f["name_ar"],
                         "name_en": f["name_en"],
                         "has_data": faculties.has_data(f["slug"])})
            faculty_university[f["slug"]] = uslug
        statuses = {(s.status or "active")
                    for s in subs_by_uni.get(uslug, [])}
        if "active" in statuses:
            group, state = "subscribed", "subscribed"
        elif "retention" in statuses:
            group, state = "subscribed", "retention"
        elif any(f["has_data"] for f in facs):
            group, state = "has_data", "has_data"
        else:
            group, state = "registry_only", "registry_only"
        stats[uslug] = {
            "slug": uslug, "name_ar": uni.get("name_ar") or uslug,
            "name_en": uni.get("name_en") or "",
            "faculties": facs,
            "faculties_count": len(facs),
            "faculties_with_data": sum(1 for f in facs if f["has_data"]),
            "students": 0, "questions": 0, "answered": 0,
            "clarifications": 0, "pending_learning": 0,
            "questions_7d": 0, "questions_30d": 0,
            "_active_7d": set(), "_active_30d": set(),
            "group": group, "state": state,
            "subscription_status": (
                "active" if "active" in statuses else
                "retention" if "retention" in statuses else
                "ended" if "ended" in statuses else "none"),
            "counted": group != "registry_only",
        }

    for profile in profiles:
        uslug = faculty_university.get(profile.faculty or "")
        if uslug in stats:
            stats[uslug]["students"] += 1

    answered_routes = {"registration", "lookup", "semantic", "personal",
                       "gemini"}
    for chat in Chat.query.all():
        profile = profile_by_user.get(chat.user_id)
        uslug = faculty_university.get((profile.faculty or "")
                                       if profile else "")
        if uslug not in stats:
            continue
        bucket = stats[uslug]
        bucket["questions"] += 1
        route = chat.route or "gate"
        if route in answered_routes:
            bucket["answered"] += 1
        elif route == "clarify":
            bucket["clarifications"] += 1
        ts = chat.timestamp
        if ts:
            if ts >= now - timedelta(days=7):
                bucket["_active_7d"].add(chat.user_id)
                bucket["questions_7d"] += 1
            if ts >= now - timedelta(days=30):
                bucket["_active_30d"].add(chat.user_id)
                bucket["questions_30d"] += 1

    for row in UnmatchedQuestion.query.all():
        if row.status != "pending":
            continue
        uslug = faculty_university.get(row.faculty or "")
        if uslug in stats:
            stats[uslug]["pending_learning"] += 1

    for bucket in stats.values():
        # a university with real recorded students is real even before
        # any regulation is published for it (platform-imported data)
        if bucket["students"] > 0 and bucket["group"] == "registry_only":
            bucket["group"] = bucket["state"] = "has_data"
            bucket["counted"] = True
        bucket["active_students_7d"] = len(bucket.pop("_active_7d"))
        bucket["active_students_30d"] = len(bucket.pop("_active_30d"))
        bucket["answer_rate"] = (
            round(100.0 * bucket["answered"] / bucket["questions"], 1)
            if bucket["questions"] else 0.0)
    return stats

@bp.route("/admin/api/platform-analytics")
@admin_required
def admin_platform_analytics():
    """Platform-wide operating counts for the platform owner only.

    This endpoint is deliberately aggregate-only: counts and percentages
    across the whole platform and per university. It never returns a
    student's name, username, question text, grade, warning or any other
    individual record — the v12 privacy boundary stays intact.

    Definitions used by the page:
      * a "question" is a logged-in student chat turn stored in Chat;
      * an "answered question" is a turn whose route returned a substantive
        reply (registration rules, course lookup, semantic regulation
        search, the student's recorded data, or the model fallback);
      * clarification requests and faculty-gate/no-data replies are counted
        separately, not as answered questions;
      * "pending learning" is the unmatched-question review queue. A model
        may already have replied to such a question, so this is a review
        count, not an unanswered count.
      * (live-round issues 3+4) the headline university/faculty counts are
        REAL counts: a university counts when it is subscribed or has a
        faculty with published data or recorded students, and a faculty
        counts when its data is published. Registry name entries alone
        never inflate a number; the raw registry sizes are reported
        separately as registry_universities / registry_faculties. Each
        university row carries its state (subscribed / has_data) and its
        own engagement counts (questions, active students 7/30 days).
    """
    if not _is_super_admin():
        return jsonify({"error": "تحليلات المنصة متاحة لمالك المنصة فقط"}), 403

    from collections import Counter
    from datetime import datetime, timedelta

    now = datetime.utcnow()
    profiles = StudentProfile.query.all()

    # live-round issues 3+4: per-university numbers come from REAL data
    # (recorded students and their recorded questions) via the shared
    # helper, split by state (subscribed vs has-data). Registry-only
    # universities never appear here, and in production neither does the
    # demo university.
    uni_stats = _owner_university_stats()

    answered_routes = {"registration", "lookup", "semantic", "personal",
                       "gemini"}
    route_counts = Counter()
    active_7d, active_30d = set(), set()
    questions_7d = questions_30d = 0
    chats = Chat.query.all()
    for chat in chats:
        route = chat.route or "gate"
        route_counts[route] += 1
        ts = chat.timestamp
        if ts:
            if ts >= now - timedelta(days=7):
                active_7d.add(chat.user_id)
                questions_7d += 1
            if ts >= now - timedelta(days=30):
                active_30d.add(chat.user_id)
                questions_30d += 1

    # platform-wide learning-queue totals count every recorded row, as
    # before (a row's faculty may sit outside the counted universities).
    pending_learning = sum(
        1 for row in UnmatchedQuestion.query.all()
        if row.status == "pending")
    resolved_learning = sum(
        1 for row in UnmatchedQuestion.query.all()
        if row.status == "resolved")

    total_questions = len(chats)
    answered = sum(route_counts[r] for r in answered_routes)
    accounts = AdminAccount.query.all()
    account_counts = Counter((a.scope_type or "") for a in accounts)
    connections = PlatformConnection.query.all()
    sync_logs = SyncLog.query.all()
    last_sync = max((row.created_at for row in sync_logs if row.created_at),
                    default=None)
    review_rows = ReviewRequest.query.all()

    def _rate(part, whole):
        return round((100.0 * part / whole), 1) if whole else 0.0

    universities_out = []
    for slug, bucket in uni_stats.items():
        if not bucket["counted"]:
            continue
        universities_out.append({
            "slug": slug,
            "name_ar": bucket["name_ar"],
            "state": bucket["state"],
            "group": bucket["group"],
            "students": bucket["students"],
            "questions": bucket["questions"],
            "answered": bucket["answered"],
            "answer_rate": bucket["answer_rate"],
            "clarifications": bucket["clarifications"],
            "pending_learning": bucket["pending_learning"],
            "active_students_7d": bucket["active_students_7d"],
            "active_students_30d": bucket["active_students_30d"],
            "questions_7d": bucket["questions_7d"],
            "questions_30d": bucket["questions_30d"],
        })
    universities_out.sort(key=lambda u: (-u["students"], -u["questions"],
                                         u["slug"]))
    counted_stats = [b for b in uni_stats.values() if b["counted"]]

    route_labels = {
        "registration": "قواعد التسجيل واللائحة",
        "lookup": "بيانات المقررات",
        "semantic": "البحث في اللائحة",
        "personal": "البيانات المسجلة للطالب",
        "gemini": "النموذج الذكي",
        "clarify": "طلب توضيح",
        "gate": "اختيار الكلية أو عدم توفر بيانات",
        "greeting": "تحية وكلام اجتماعي",
    }
    return jsonify({
        "success": True,
        "scope": "owner",
        "generated_at": now.isoformat(),
        "totals": {
            # live-round issue 3: headline counts are REAL counts —
            # universities that are subscribed or have published data /
            # recorded students, and faculties with published data. The
            # raw registry sizes stay available under their own names.
            "universities": len(counted_stats),
            "subscribed_universities": sum(
                1 for b in counted_stats if b["group"] == "subscribed"),
            "data_universities": sum(
                1 for b in counted_stats if b["group"] == "has_data"),
            "faculties": sum(b["faculties_with_data"]
                             for b in counted_stats),
            "registry_universities": len(uni_stats),
            "registry_faculties": sum(b["faculties_count"]
                                      for b in uni_stats.values()),
            "active_faculties": len(faculties.active_list()),
            "known_faculties": len(faculties.all_known()),
            "student_accounts": User.query.count(),
            "student_profiles": len(profiles),
            "questions_total": total_questions,
            "questions_answered": answered,
            "answer_rate": _rate(answered, total_questions),
            "clarifications": route_counts.get("clarify", 0),
            "gate_or_no_data": route_counts.get("gate", 0),
            "pending_learning": pending_learning,
            "resolved_learning": resolved_learning,
            "active_students_7d": len(active_7d),
            "active_students_30d": len(active_30d),
            "questions_7d": questions_7d,
            "questions_30d": questions_30d,
            "review_requests_total": len(review_rows),
            "review_requests_pending": sum(
                1 for r in review_rows if r.status == "pending"),
            "review_requests_done": sum(
                1 for r in review_rows if r.status == "done"),
            "admin_accounts": len(accounts),
            "university_admins": account_counts.get("university", 0),
            "faculty_admins": account_counts.get("faculty", 0),
            "advisor_accounts": account_counts.get("advisor", 0),
            "connected_universities": sum(
                1 for c in connections
                if c.is_active and c.api_key_hash),
            "sync_operations": len(sync_logs),
            "sync_valid_rows": sum((r.valid_rows or 0) for r in sync_logs),
            "sync_error_rows": sum((r.error_rows or 0) for r in sync_logs),
            "last_sync_at": str(last_sync) if last_sync else "",
        },
        "route_counts": [
            {"route": route, "label": route_labels.get(route, route),
             "count": count,
             "rate": _rate(count, total_questions)}
            for route, count in route_counts.most_common()
        ],
        "universities": universities_out,
    })

@bp.route("/admin/api/analytics")
@admin_required
def admin_analytics():
    """Management view built from data the system already stores:
    (a) most-asked chat routes + repeated questions, (b) courses with the
    most failures, (c) projected next-semester demand from students' plans,
    (d) students at risk (probation)."""
    if _is_advisor():
        return _advisor_blocked()
    if _is_super_admin():
        return _owner_blocked()   # analytics expose student-level data (v12)
    if _admin_scope_type() == "university":
        # v16 notes 17+18 (superseding review notes 23/24): a university
        # admin sees ONLY his faculties and the student count per faculty.
        # No question topics (note 17 — question data stays with the advisor
        # and the faculty admin), no at-risk/probation figures and no
        # advisor counts (note 18).
        allowed = _allowed_faculties() or set()
        fac_rows = []
        for slug in sorted(allowed):
            profs = StudentProfile.query.filter_by(faculty=slug).all()
            fac_rows.append({
                "faculty": slug,
                "faculty_name": faculties.display_name(slug),
                "students": len(profs),
            })
        return jsonify({
            "success": True, "scope": "university",
            "scope_type": "university",
            "university_name": faculties.university_name(
                session.get("admin_scope_id", "")),
            "faculties": fac_rows,
            "totals": {"students": sum(f["students"] for f in fac_rows),
                       "faculties": len(fac_rows)}})
    from collections import Counter
    allowed = _allowed_faculties()
    scope_uids = _scope_user_ids()          # None = all students (super admin)
    route_counts = Counter()
    question_counts = Counter()
    chats = Chat.query.all()
    if scope_uids is not None:
        chats = [c for c in chats if c.user_id in scope_uids]
    for c in chats:
        route_counts[c.route or "gemini"] += 1
        q = " ".join((c.user_message or "").split())[:120]
        if q:
            question_counts[q] += 1
    fail_counts = Counter()
    pass_counts = Counter()
    enrollments = Enrollment.query.all()
    if scope_uids is not None:
        enrollments = [e for e in enrollments if e.user_id in scope_uids]
    for e in enrollments:
        if not e.course:
            continue
        if e.status == "failed":
            fail_counts[e.course.code] += 1
        elif e.status == "passed":
            pass_counts[e.course.code] += 1
    course_by_code = {c.code: c for c in Course.query.all()}
    failures = [{"code": code, "name": course_by_code[code].name,
                 "failures": n, "passes": pass_counts.get(code, 0)}
                for code, n in fail_counts.most_common(10) if code in course_by_code]

    demand_counts = Counter()
    at_risk = []
    profiles = StudentProfile.query.all()
    if allowed is not None:
        profiles = [p for p in profiles if (p.faculty or "") in allowed]
    for p in profiles:
        try:
            plan = agent_tools.plan_next_semester(db, Course, Enrollment, p, "fall")
            for c in plan["courses"]:
                if c["credit_hours"] > 0:  # skip 0h remedial courses
                    demand_counts[c["code"]] += 1
        except Exception:
            pass
        if (p.credit_hours_completed or 0) > 0 and (p.gpa or 0) < 2.0:
            u = User.query.get(p.user_id)
            at_risk.append({"username": u.username if u else "",
                            "full_name": p.full_name or "",
                            "gpa": p.gpa, "hours": p.credit_hours_completed})
    demand = [{"code": code, "name": course_by_code[code].name, "students": n}
              for code, n in demand_counts.most_common(12) if code in course_by_code]
    _t = _admin_scope_type()
    _scope_label = ("كل الكليات وكل الجامعات" if _t == "global" else
                    faculties.university_name(session.get("admin_scope_id", ""))
                    if _t == "university" else
                    faculties.display_name(_admin_scope() or ""))
    return jsonify({"success": True,
                    "scope_type": _t,
                    "faculty": _admin_scope() or "",
                    "faculty_name": _scope_label,
                    "totals": {"users": (len(scope_uids) if scope_uids is not None
                                         else User.query.count()),
                               "students_with_grades": len(profiles),
                               "chats": len(chats),
                               "enrollments": len(enrollments)},
                    "route_counts": [{"route": r, "label": ROUTE_LABELS.get(r, r), "count": n}
                                     for r, n in route_counts.most_common()],
                    "top_questions": [{"question": q, "count": n}
                                      for q, n in question_counts.most_common(8)],
                    "course_failures": failures,
                    "projected_demand": demand,
                    "students_at_risk": sorted(at_risk, key=lambda s: s["gpa"])})

@bp.route("/admin/api/students")
@admin_required
def admin_students():
    if _is_advisor():
        return _advisor_blocked()
    if _is_super_admin():
        return _owner_blocked()
    if _admin_scope_type() == "university":
        return jsonify({"error": "مسؤول الجامعة يطّلع على إحصائيات مجمعة فقط، دون قوائم الطلاب الفردية"}), 403
    allowed = _allowed_faculties()
    profiles = StudentProfile.query.order_by(StudentProfile.id).all()
    if allowed is not None:
        profiles = [p for p in profiles if (p.faculty or "") in allowed]
    rows = []
    for p in profiles:
        u = User.query.get(p.user_id)
        rows.append({
            "user_id": p.user_id,
            "username": u.username if u else "",
            "full_name": p.full_name or "",
            "student_id": p.student_id or "",
            "faculty": p.faculty or "",
            "faculty_name": faculties.display_name(p.faculty or ""),
            "university": faculties.university_of_faculty(p.faculty or ""),
            "university_name": faculties.university_name(
                faculties.university_of_faculty(p.faculty or "")),
            "specialization": SPECIALIZATIONS.get(p.specialization,
                                                  p.specialization),
            "level": p.level, "gpa": p.gpa,
            "hours": p.credit_hours_completed,
            "advisor_id": p.advisor_id,
            "advisor_name": advisor_display_name(p.advisor_id)})
    return jsonify({"success": True, "students": rows,
                    "count": len(rows)})

@bp.route("/admin/api/review-requests")
@admin_required
def admin_review_requests():
    if _is_super_admin():
        return _owner_blocked()   # review requests carry student snapshots (v12)
    if not _is_advisor():
        # Review note 2: review requests belong to the student's own human
        # advisor ONLY — faculty and university admins no longer see them.
        return jsonify({"error": "طلبات المراجعة تخص المرشد الأكاديمي المسؤول عن الطالب فقط"}), 403
    rows = ReviewRequest.query.order_by(
        ReviewRequest.status.desc(), ReviewRequest.id.desc()).all()
    mine = _my_student_ids()
    rows = [r for r in rows if r.user_id in mine]
    rows.sort(key=lambda r: (r.status != "pending", -r.id))
    return jsonify({"success": True,
                    "requests": [r.to_dict(_review_student_info(r.user_id)) for r in rows],
                    "pending_count": sum(1 for r in rows if r.status == "pending")})

@bp.route("/admin/api/review-requests/<int:req_id>/done", methods=["POST"])
@admin_required
def admin_review_request_done(req_id):
    from datetime import datetime
    if _is_super_admin():
        return _owner_blocked()
    if not _is_advisor():
        return jsonify({"error": "طلبات المراجعة تخص المرشد الأكاديمي المسؤول عن الطالب فقط"}), 403
    rr = ReviewRequest.query.get_or_404(req_id)
    if rr.user_id not in _my_student_ids():
        return jsonify({"error": "هذا الطلب ليس من طلابك"}), 403
    rr.status = "done"
    rr.resolved_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"success": True,
                    "request": rr.to_dict(_review_student_info(rr.user_id))})

_SEV_RANK = {"high": 3, "medium": 2, "info": 1}

def _advisor_student_row(profile):
    progress = agent_tools.get_student_progress(db, Enrollment, profile)
    warnings = agent_tools.early_warnings(db, Course, Enrollment, profile)
    pending = (ReviewRequest.query
               .filter_by(user_id=profile.user_id, status="pending").count())
    u = User.query.get(profile.user_id)
    return {
        "user_id": profile.user_id,
        "username": u.username if u else "",
        "full_name": profile.full_name or "",
        "student_id": profile.student_id or "",
        "faculty": profile.faculty or "",
        "specialization": SPECIALIZATIONS.get(profile.specialization,
                                              profile.specialization),
        "level": profile.level,
        "gpa": progress["gpa"],
        "hours": progress["credit_hours_completed"],
        "total_hours": progress["total_hours_required"],
        "warnings_count": len(warnings),
        "max_severity": (max((w["severity"] for w in warnings),
                             key=lambda s: _SEV_RANK.get(s, 0))
                         if warnings else ""),
        "has_probation": any(w["type"] in ("gpa_probation", "gpa_severe")
                             for w in warnings),
        "has_blocked": any(w["type"] == "blocked_course" for w in warnings),
        "pending_requests": pending,
    }

@bp.route("/admin/api/advisor/students")
@admin_required
def advisor_students():
    if not _is_advisor():
        return jsonify({"error": "هذه الصفحة متاحة لحسابات المرشدين الأكاديميين فقط"}), 403
    acct = AdminAccount.query.get(_my_advisor_id())
    profiles = (StudentProfile.query.filter_by(advisor_id=_my_advisor_id())
                .order_by(StudentProfile.id).all())
    rows = [_advisor_student_row(p) for p in profiles]
    # note 33: most at-risk first — probation, then warning severity,
    # then lowest GPA, then most warnings
    rows.sort(key=lambda r: (not r["has_probation"],
                             -_SEV_RANK.get(r["max_severity"], 0),
                             r["gpa"], -r["warnings_count"]))
    return jsonify({"success": True,
                    "advisor": {"username": acct.username if acct else "",
                                "display_name": (acct.display_name or "")
                                                if acct else "",
                                "faculty": _admin_scope() or "",
                                "faculty_name": faculties.display_name(
                                    _admin_scope() or "")},
                    "summary": {
                        "students": len(rows),
                        "probation": sum(1 for r in rows if r["has_probation"]),
                        "blocked": sum(1 for r in rows if r["has_blocked"]),
                        "pending_requests": sum(r["pending_requests"]
                                                for r in rows)},
                    "students": rows})

@bp.route("/admin/api/advisor/students/<int:user_id>")
@admin_required
def advisor_student_detail(user_id):
    if not _is_advisor():
        return jsonify({"error": "هذه الصفحة متاحة لحسابات المرشدين الأكاديميين فقط"}), 403
    profile = StudentProfile.query.filter_by(user_id=user_id).first()
    if not profile or profile.advisor_id != _my_advisor_id():
        return jsonify({"error": "الطالب ده مش من طلابك"}), 403
    progress = agent_tools.get_student_progress(db, Enrollment, profile)
    warnings = agent_tools.early_warnings(db, Course, Enrollment, profile)
    try:
        eligibility = agent_tools.check_graduation_eligibility(
            db, Enrollment, profile)
    except Exception:
        eligibility = None
    # Review note 3: the advisor sees the student's most frequent questions
    # as AGGREGATE topics with counts — not the student's individual chat
    # transcripts.
    from collections import Counter
    _qc = Counter()
    for c in Chat.query.filter_by(user_id=user_id).all():
        q = " ".join((c.user_message or "").split())[:120]
        if q:
            _qc[q] += 1
    reqs = (ReviewRequest.query.filter_by(user_id=user_id)
            .order_by(ReviewRequest.id.desc()).all())
    return jsonify({"success": True,
                    "student": _advisor_student_row(profile),
                    "profile": profile.to_dict(),
                    "progress": progress,
                    "eligibility": eligibility,
                    "warnings": warnings,
                    "questions_total": sum(_qc.values()),
                    "top_questions": [{"question": q, "count": n}
                                      for q, n in _qc.most_common(10)],
                    "review_requests": [r.to_dict(_review_student_info(user_id))
                                        for r in reqs]})

@bp.route("/admin/api/assignments")
@admin_required
def admin_assignments():
    if _is_advisor():
        return _advisor_blocked()
    if _is_super_admin():
        return _owner_blocked()   # assignments name individual students (v12)
    if _admin_scope_type() != "faculty":
        # review note 22: student->advisor assignment belongs to the
        # faculty admin only; the university admin no longer has it.
        return jsonify({"error": "تعيين الطلاب للمرشدين من اختصاص مسؤول الكلية فقط"}), 403
    allowed = _allowed_faculties()
    groups = []
    for f in faculties.all_known():
        slug = f["slug"]
        if allowed is not None and slug not in allowed:
            continue
        advisors = [a for a in AdminAccount.query
                    .filter_by(scope_type="advisor", faculty=slug)
                    .order_by(AdminAccount.id).all()]
        profiles = (StudentProfile.query.filter_by(faculty=slug)
                    .order_by(StudentProfile.id).all())
        if not advisors and not profiles:
            continue
        students = []
        for p in profiles:
            u = User.query.get(p.user_id)
            students.append({
                "user_id": p.user_id,
                "username": u.username if u else "",
                "full_name": p.full_name or "",
                "student_id": p.student_id or "",
                "level": p.level, "gpa": p.gpa,
                "hours": p.credit_hours_completed,
                "advisor_id": p.advisor_id,
                "advisor_name": advisor_display_name(p.advisor_id)})
        groups.append({"faculty": slug, "faculty_name": f["name_ar"],
                       "university": f.get("university", ""),
                       "advisors": [a.to_dict() for a in advisors],
                       "students": students})
    return jsonify({"success": True, "groups": groups})

@bp.route("/admin/api/assignments", methods=["POST"])
@admin_required
def admin_assignments_set():
    if _is_advisor():
        return _advisor_blocked()
    if _is_super_admin():
        return _owner_blocked()
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "تعيين الطلاب للمرشدين من اختصاص مسؤول الكلية فقط"}), 403
    body = request.get_json() or {}
    try:
        user_id = int(body.get("user_id") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "طالب غير معروف"}), 400
    advisor_id = body.get("advisor_id")
    profile = StudentProfile.query.filter_by(user_id=user_id).first()
    if not profile:
        return jsonify({"error": "الطالب غير موجود"}), 404
    if not _in_scope(profile.faculty):
        return jsonify({"error": "الطالب ده خارج نطاق حسابك"}), 403
    if advisor_id in (None, "", 0):
        profile.advisor_id = None
    else:
        try:
            advisor_id = int(advisor_id)
        except (TypeError, ValueError):
            return jsonify({"error": "مرشد غير معروف"}), 400
        acct = AdminAccount.query.get(advisor_id)
        if not acct or (acct.scope_type or "") != "advisor" or not acct.is_active:
            return jsonify({"error": "حساب المرشد غير موجود أو موقوف"}), 400
        if (acct.faculty or "") != (profile.faculty or ""):
            return jsonify({"error": "المرشد ده مش من نفس كلية الطالب"}), 400
        profile.advisor_id = advisor_id
    db.session.commit()
    _audit("assignments.change", target=str(profile.user_id),
           details=f"advisor_id={advisor_id}")
    return jsonify({"success": True,
                    "student": {"user_id": profile.user_id,
                                "advisor_id": profile.advisor_id,
                                "advisor_name": advisor_display_name(
                                    profile.advisor_id)}})

def _teach_alias(slug, code, alias):
    """Append `alias` as a new colloquial name for course `code` of faculty
    `slug`. Returns (course_name, None) on success or (None, error_message)."""
    cur = route_lookup._load(slug)
    if not cur or code not in cur["by_code"]:
        return None, f"مفيش مادة بالكود {code} في كلية {slug}"
    apath = os.path.join(base_dir, "faculties", slug, "course_aliases.json")
    try:
        with open(apath, encoding="utf-8") as f:
            aliases = json.load(f)
    except Exception:
        aliases = {}
    lst = aliases.setdefault(code, [])
    if route_common.norm(alias) not in {route_common.norm(a) for a in lst}:
        lst.append(alias)
    with open(apath, "w", encoding="utf-8") as f:
        json.dump(aliases, f, ensure_ascii=False, indent=1)
    route_lookup.reload()                   # the new alias works immediately
    return cur["by_code"][code]["name"], None

@bp.route("/admin/api/unmatched")
@admin_required
def admin_unmatched():
    if _is_super_admin():
        return _owner_blocked()   # unmatched questions are students' own words (v12)
    if not _is_advisor():
        return jsonify({"error": "الأسئلة غير المجاب عنها تظهر للمرشد الأكاديمي لطلابه فقط"}), 403
    mine = _my_student_ids()
    rows = (UnmatchedQuestion.query.order_by(UnmatchedQuestion.id.desc())
            .limit(200).all())
    rows = [r for r in rows if r.user_id in mine]
    rows.sort(key=lambda r: (r.status != "pending", -r.id))
    return jsonify({"success": True,
                    "questions": [r.to_dict() for r in rows],
                    "pending_count": sum(1 for r in rows if r.status == "pending")})

@bp.route("/admin/api/unmatched/<int:q_id>/alias", methods=["POST"])
@admin_required
def admin_unmatched_add_alias(q_id):
    """Teach the bot: append a phrase as a new alias for a course, mark resolved.
    Body: {"course_code": "BAS113", "alias": "لينير"} — alias defaults to the
    question text itself (students will phrase it the same way again).
    Allowed for the advisor (his own students' questions) and for the
    faculty admin of the question's faculty (bot-data management)."""
    if _is_super_admin():
        return _owner_blocked()
    from datetime import datetime
    row = UnmatchedQuestion.query.get_or_404(q_id)
    if _is_advisor():
        if row.user_id not in _my_student_ids():
            return jsonify({"error": "هذا السؤال ليس من طلابك"}), 403
    elif _admin_scope_type() == "faculty":
        if not _in_scope(row.faculty):
            return jsonify({"error": "هذا السؤال يخص كلية أخرى"}), 403
    else:
        return jsonify({"error": "تعليم البوت أسماء بديلة متاح للمرشد الأكاديمي ومسؤول الكلية فقط"}), 403
    body = request.get_json() or {}
    code = str(body.get("course_code") or "").strip().upper()
    alias = " ".join(str(body.get("alias") or row.message).split())[:300]
    slug = row.faculty or CURRICULUM_FACULTY
    if not code:
        return jsonify({"error": "اكتب كود المادة"}), 400
    course_name, err = _teach_alias(slug, code, alias)
    if err:
        return jsonify({"error": err}), 400
    row.status = "resolved"
    row.alias_added = alias
    row.course_code = code
    row.resolved_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"success": True, "question": row.to_dict(),
                    "course": course_name})

@bp.route("/admin/api/unmatched/<int:q_id>/dismiss", methods=["POST"])
@admin_required
def admin_unmatched_dismiss(q_id):
    if _is_super_admin():
        return _owner_blocked()
    if not _is_advisor():
        return jsonify({"error": "الأسئلة غير المجاب عنها تخص المرشد الأكاديمي لطلابه فقط"}), 403
    from datetime import datetime
    row = UnmatchedQuestion.query.get_or_404(q_id)
    if row.user_id not in _my_student_ids():
        return jsonify({"error": "هذا السؤال ليس من طلابك"}), 403
    row.status = "resolved"
    row.resolved_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"success": True, "question": row.to_dict()})

@bp.route("/admin/api/aliases", methods=["POST"])
@admin_required
def admin_add_alias():
    """Faculty-admin bot-data management (review note 26/29): teach the bot a
    colloquial alias for a course of HIS faculty directly — course code +
    alias — without the unmatched-questions list (that list is the
    advisor's). Body: {"course_code": "CSC125", "alias": "برمجة"}"""
    if _is_super_admin():
        return _owner_blocked()
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "إضافة الأسماء البديلة للمقررات من اختصاص مسؤول الكلية"}), 403
    body = request.get_json() or {}
    code = str(body.get("course_code") or "").strip().upper()
    alias = " ".join(str(body.get("alias") or "").split())[:300]
    if not code or not alias:
        return jsonify({"error": "اكتب كود المادة والاسم البديل"}), 400
    course_name, err = _teach_alias(_admin_scope() or CURRICULUM_FACULTY,
                                    code, alias)
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"success": True, "course": course_name,
                    "course_code": code, "alias": alias})

IMPORT_KINDS = {
    "students": {
        "label": "بيانات الطلاب",
        "columns": ["student_id", "full_name", "faculty", "specialization",
                    "group", "semesters_completed", "attendance_rate",
                    "training_done"],
        "examples": [
            ["EXAMPLE-001", "اسم الطالب مثال", "demo_cs_ai", "ai", "A",
             "2", "95", "0"],
            ["EXAMPLE-002", "اسم طالبة مثال", "demo_business", "undecided",
             "B", "4", "90", "1"],
        ],
    },
    "grades": {
        "label": "درجات الطلاب",
        "columns": ["student_id", "course_code", "grade", "term"],
        "examples": [
            ["EXAMPLE-001", "CSC115", "A", "Fall 2026"],
            ["EXAMPLE-002", "BUS101", "B+", "Fall 2026"],
        ],
    },
    "assignments": {
        "label": "تعيين المرشدين للطلاب",
        "columns": ["advisor_username", "student_id"],
        "examples": [
            ["advisor_username_here", "EXAMPLE-001"],
        ],
    },
    "attendance": {
        "label": "حضور الطلاب لكل مقرر",
        "columns": ["student_id", "course_code", "session_type",
                    "sessions_held", "sessions_attended"],
        "examples": [
            ["EXAMPLE-001", "CSC115", "lecture", "12", "10"],
            ["EXAMPLE-001", "CSC115", "section", "6", "5"],
            ["EXAMPLE-002", "BUS101", "lecture", "12", "12"],
        ],
    },
}

def _import_scope():
    """(university_slug, allowed_faculty_set) for the signed-in admin.
    (None, set()) for the owner/advisor — they never receive data files."""
    t = _admin_scope_type()
    if t == "university":
        uni = session.get("admin_scope_id", "")
        return uni, set(faculties.faculties_of_university(uni))
    if t == "faculty":
        fac = _admin_scope() or ""
        return faculties.university_of_faculty(fac), {fac} - {""}
    return None, set()

def _read_import_rows():
    """CSV text from the uploaded file (or raw body) -> ([(row_no, dict)], error)."""
    raw = ""
    if request.files.get("file"):
        raw = request.files["file"].read().decode("utf-8-sig", errors="replace")
    elif request.get_data():
        raw = request.get_data().decode("utf-8-sig", errors="replace")
    if not raw.strip():
        return None, "لم يتم استلام أي ملف بيانات"
    import csv, io
    reader = csv.DictReader(io.StringIO(raw))
    if not reader.fieldnames:
        return None, "الملف فارغ أو غير مقروء كملف CSV"
    rows = []
    for i, row in enumerate(reader, start=2):
        clean = {(k or "").strip(): (str(v).strip() if v is not None else "")
                 for k, v in row.items() if k}
        rows.append((i, clean))
    return rows, None

@bp.route("/admin/api/import/templates/<kind>")
@admin_required
def admin_import_template(kind):
    if kind not in IMPORT_KINDS:
        return jsonify({"error": "قالب غير معروف"}), 404
    if _is_super_admin():
        return _owner_blocked()
    if _is_advisor():
        return _advisor_blocked()
    uni, allowed = _import_scope()
    if uni is None:
        return jsonify({"error": "استقبال البيانات متاح لمسؤولي الجامعات والكليات فقط"}), 403
    import csv, io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(IMPORT_KINDS[kind]["columns"])
    for ex in IMPORT_KINDS[kind]["examples"]:
        w.writerow(ex)
    resp = current_app.make_response("\ufeff" + buf.getvalue())  # BOM so Excel reads Arabic correctly
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = \
        f"attachment; filename=advisor-template-{kind}.csv"
    return resp

@bp.route("/admin/api/import/<kind>", methods=["POST"])
@admin_required
def admin_import(kind):
    """Preview (default) or commit a data file. Preview writes NOTHING;
    commit re-validates the same file and applies the valid rows only,
    returning the same error report for the skipped rows."""
    if kind not in IMPORT_KINDS:
        return jsonify({"error": "نوع بيانات غير معروف"}), 404
    if _is_super_admin():
        return _owner_blocked()
    if _is_advisor():
        return _advisor_blocked()
    uni, allowed = _import_scope()
    if uni is None:
        return jsonify({"error": "استقبال البيانات متاح لمسؤولي الجامعات والكليات فقط"}), 403
    rows, err = _read_import_rows()
    if err:
        return jsonify({"error": err}), 400
    actions, errors, skipped = _IMPORT_VALIDATORS[kind](rows, uni, allowed)
    stage = (request.form.get("stage") or "preview").strip().lower()
    resp = {"success": True, "kind": kind,
            "kind_label": IMPORT_KINDS[kind]["label"],
            "stage": stage, "university": uni,
            "total_rows": len(rows), "valid_rows": len(actions),
            "error_rows": len(errors), "skipped_examples": skipped,
            "errors": errors}
    if stage == "commit":
        resp["applied"] = _IMPORT_APPLIERS[kind](actions, uni)
        db.session.commit()
        _audit(f"import.{kind}", target=uni,
               details=f"valid={len(actions)} errors={len(errors)} "
                       f"skipped_examples={skipped}")
    return jsonify(resp)

@bp.route("/admin/api/audit")
@admin_required
def api_admin_audit():
    """The audit trail, scoped: a faculty admin sees his faculty's trail,
    a university admin his university's, the owner only platform-level
    entries (university creation, access policy, his account actions).
    Advisors do not get the trail (their actions are recorded under their
    faculty for the faculty admin)."""
    t = _admin_scope_type()
    if t == "advisor":
        return jsonify({"error": "سجل التدقيق متاح لإدارات الجامعة والكلية ومالك المنصة فقط"}), 403
    q = AuditLog.query
    if t == "faculty":
        q = q.filter_by(faculty=_admin_scope() or "")
    elif t == "university":
        q = q.filter_by(university=session.get("admin_scope_id") or "")
    else:  # owner: platform-level only — never a university's inner trail
        q = q.filter_by(faculty="", university="")
    rows = q.order_by(AuditLog.id.desc()).limit(200).all()
    return jsonify({"success": True, "entries": [r.to_dict() for r in rows]})

_EXPORT_KINDS = ("students", "grades", "assignments", "attendance")

@bp.route("/admin/api/export/<kind>")
@admin_required
def api_admin_export(kind):
    """Note 41: a university/faculty exports ITS OWN data back, in the
    same CSV formats the import pipeline accepts (round-trip). The owner
    and advisors are blocked — the data belongs to the university."""
    if kind not in _EXPORT_KINDS:
        return jsonify({"error": "نوع تصدير غير معروف"}), 404
    if _is_super_admin():
        return _owner_blocked()
    if _is_advisor():
        return _advisor_blocked()
    uni, allowed = _import_scope()
    if uni is None:
        return jsonify({"error": "التصدير متاح لمسؤولي الجامعات والكليات فقط"}), 403
    import csv as _csv
    import io as _io
    profiles = (StudentProfile.query
                .filter(StudentProfile.faculty.in_(allowed))
                .order_by(StudentProfile.faculty, StudentProfile.student_id)
                .all())
    by_uid = {p.user_id: p for p in profiles}
    out = _io.StringIO()
    w = _csv.writer(out)
    if kind == "students":
        w.writerow(IMPORT_KINDS["students"]["columns"])
        for p in profiles:
            w.writerow([p.student_id, p.full_name, p.faculty,
                        p.specialization or "undecided", p.group_name or "",
                        p.semesters_completed or 0,
                        p.attendance_rate if p.attendance_rate is not None else "",
                        1 if p.training_done else 0])
    elif kind == "grades":
        w.writerow(IMPORT_KINDS["grades"]["columns"])
        for e in (Enrollment.query
                  .filter(Enrollment.user_id.in_(list(by_uid) or [-1]))
                  .order_by(Enrollment.user_id).all()):
            p = by_uid.get(e.user_id)
            if p and e.course:
                w.writerow([p.student_id, e.course.code, e.grade, e.term or ""])
    elif kind == "assignments":
        w.writerow(IMPORT_KINDS["assignments"]["columns"])
        names = {a.id: a.username for a in AdminAccount.query.all()}
        for p in profiles:
            if p.advisor_id and names.get(p.advisor_id):
                w.writerow([names[p.advisor_id], p.student_id])
    else:  # attendance
        w.writerow(IMPORT_KINDS["attendance"]["columns"])
        for r in (AttendanceRecord.query
                  .filter(AttendanceRecord.user_id.in_(list(by_uid) or [-1]))
                  .order_by(AttendanceRecord.user_id).all()):
            p = by_uid.get(r.user_id)
            if p:
                w.writerow([p.student_id, r.course_code,
                            r.session_type or "lecture",
                            r.sessions_held, r.sessions_attended])
    _audit(f"export.{kind}", target=uni,
           details=f"faculties={len(allowed)}")
    from flask import Response
    body = "﻿" + out.getvalue()
    return Response(body, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f"attachment; filename=export-{kind}.csv"})

def _faculty_current_term(faculty):
    return get_site_setting(f"current_term:{faculty}", "")

@bp.route("/admin/api/semester", methods=["GET", "POST"])
@admin_required
def api_admin_semester():
    """Note 41: continuous progression across semesters. The faculty admin
    sets the current term; at rollover every student's completed-semesters
    count advances by one and his still-open (in-progress) enrollments are
    stamped with the closing term and archived. Archiving is for record
    organization only — archived enrollments still count in GPA/hours."""
    if _admin_scope_type() != "faculty":
        return jsonify({"error": "إدارة الفصول الدراسية من صلاحيات إدارة الكلية فقط"}), 403
    fac = _admin_scope() or ""
    if request.method == "GET":
        # v16 note 15a: the «إنهاء الفصل الدراسي» wizard shows this summary
        # BEFORE anything happens — how many students will advance and how
        # many open enrollments will be sealed under the closing term.
        profiles = StudentProfile.query.filter_by(faculty=fac).all()
        uids = [p.user_id for p in profiles]
        open_count = (Enrollment.query
                      .filter(Enrollment.user_id.in_(uids or [-1]),
                              Enrollment.status == "in_progress").count())
        return jsonify({"success": True, "faculty": fac,
                        "current_term": _faculty_current_term(fac),
                        "summary": {"students": len(profiles),
                                    "open_enrollments": open_count}})
    body = request.get_json() or {}
    action = str(body.get("action") or "").strip()
    if action == "set_term":
        term = str(body.get("term") or "").strip()[:50]
        if not term:
            return jsonify({"error": "اكتب اسم الفصل الدراسي"}), 400
        set_site_setting(f"current_term:{fac}", term)
        _audit("semester.set_term", target=fac, details=term)
        return jsonify({"success": True, "current_term": term})
    if action == "rollover":
        new_term = str(body.get("new_term") or "").strip()[:50]
        if not new_term:
            return jsonify({"error": "اكتب اسم الفصل الدراسي الجديد"}), 400
        old_term = _faculty_current_term(fac)
        profiles = StudentProfile.query.filter_by(faculty=fac).all()
        advanced = archived = 0
        for p in profiles:
            p.semesters_completed = (p.semesters_completed or 0) + 1
            advanced += 1
            for e in Enrollment.query.filter_by(user_id=p.user_id,
                                                status="in_progress").all():
                if not e.term:
                    e.term = old_term
                e.archived = True
                archived += 1
        set_site_setting(f"current_term:{fac}", new_term)
        db.session.commit()
        _audit("semester.rollover", target=fac,
               details=f"from={old_term} to={new_term} "
                       f"students_advanced={advanced} archived={archived}")
        return jsonify({"success": True, "current_term": new_term,
                        "students_advanced": advanced,
                        "enrollments_archived": archived})
    return jsonify({"error": "إجراء غير معروف"}), 400

def _accounts_visible():
    """Accounts this admin may see: owner -> UNIVERSITY-ADMIN accounts only
    (v12: faculty/advisor accounts inside a university are that university
    admin's business, not the platform owner's); university admin -> the
    FACULTY-ADMIN accounts of its own faculties only (review note 23:
    advisor accounts are created and managed by the faculty admin);
    faculty admin -> the advisor accounts of his own faculty; advisor -> none."""
    accts = AdminAccount.query.order_by(AdminAccount.id).all()
    if _is_super_admin():
        return [a for a in accts if (a.scope_type or "") == "university"
                or getattr(a, "is_tryout", False)]
    if _admin_scope_type() == "university":
        allowed = _allowed_faculties()
        return [a for a in accts
                if (a.scope_type or "faculty") == "faculty"
                and (a.faculty or "") in allowed]
    if _admin_scope_type() == "faculty":
        return [a for a in accts
                if (a.scope_type or "") == "advisor"
                and (a.faculty or "") == (_admin_scope() or "")]
    return []

def _scoped_registry():
    """(faculties, universities) lists trimmed to the caller's scope (v11 fix).

    Previously this endpoint handed EVERY admin the full faculty list and the
    full university registry, so a faculty admin could enumerate all
    universities/faculties of the platform. Owner -> everything; university
    admin -> his university and its faculties only; faculty admin -> his own
    faculty and (for that faculty only) its university entry.
    """
    all_fac = faculties.all_known()
    all_unis = [{"slug": u["slug"], "name_ar": u["name_ar"],
                 "name_en": u["name_en"],
                 "faculties": [f["slug"] for f in u["faculties"]]}
                for u in faculties.universities()]
    if not _demo_content_visible():
        all_fac = [f for f in all_fac
                   if not f["slug"].startswith("demo_")]
        all_unis = [u for u in all_unis
                    if u["slug"] != DEMO_UNIVERSITY_SLUG]
    if _is_super_admin():
        return all_fac, all_unis
    if _admin_scope_type() == "university":
        allowed = _allowed_faculties() or set()
        my_uni = session.get("admin_scope_id", "")
        facs = [f for f in all_fac if f["slug"] in allowed]
        unis = [{"slug": u["slug"], "name_ar": u["name_ar"],
                 "name_en": u["name_en"],
                 "faculties": [s for s in u["faculties"] if s in allowed]}
                for u in all_unis if u["slug"] == my_uni]
        return facs, unis
    if _admin_scope_type() == "faculty":
        scope = _admin_scope() or ""
        facs = [f for f in all_fac if f["slug"] == scope]
        unis = [{"slug": u["slug"], "name_ar": u["name_ar"],
                 "name_en": u["name_en"], "faculties": [scope]}
                for u in all_unis if scope in u["faculties"]]
        return facs, unis
    return [], []

def _courses_of(faculty):
    """[{"code", "name"}] for ONE faculty: DB rows first, curriculum file
    as the fallback (same sources the content picker already used)."""
    courses = [{"code": c.code, "name": c.name}
               for c in Course.query.filter_by(faculty=faculty)
               .order_by(Course.level, Course.semester, Course.code).all()]
    seen = {c["code"].strip().upper() for c in courses}
    cur = route_lookup._load(faculty or "")
    if cur:
        for c in cur.get("courses", []):
            if c["code"].strip().upper() not in seen:
                courses.append({"code": c["code"], "name": c["name"]})
    return courses

def _course_codes_of(faculty):
    codes = {c.code for c in Course.query.filter_by(faculty=faculty).all()}
    cur = route_lookup._load(faculty or "")
    if cur:
        codes |= set(cur.get("by_code") or {})
    return codes

def _content_row_or_404(content_id):
    row = CourseContent.query.get(content_id)
    if not row:
        return None, (jsonify({"error": "المحتوى غير موجود"}), 404)
    fac, err = _faculty_info_target(
        {"university": row.university or
         faculties.university_of_faculty(row.faculty or ""),
         "faculty": row.faculty or ""})
    if err or fac != row.faculty:
        return None, (jsonify({"error": "المحتوى خارج نطاق حسابك"}), 403)
    return row, None

@bp.route("/admin/api/course-content")
@admin_required
def admin_course_content_list():
    """Item 2: per-course content of the target faculty (drafts +
    published), with its course list for the picker."""
    if _is_advisor():
        return _advisor_blocked()
    fac, err = _faculty_info_target(request.args)
    if err:
        return err
    rows = (CourseContent.query.filter_by(faculty=fac)
            .order_by(CourseContent.course_code, CourseContent.id).all())
    courses = [{"code": c.code, "name": c.name}
               for c in Course.query.filter_by(faculty=fac)
               .order_by(Course.level, Course.semester, Course.code).all()]
    if not courses:
        cur = route_lookup._load(fac or "")
        if cur:
            courses = [{"code": c["code"], "name": c["name"]}
                       for c in cur.get("courses", [])]
    return jsonify({"success": True, "faculty": fac,
                    "university": faculties.university_of_faculty(fac),
                    "courses": courses,
                    "items": [r.to_dict(with_body=False) for r in rows]})

@bp.route("/admin/api/course-content", methods=["POST"])
@admin_required
def admin_course_content_create():
    """Upload (PDF/Word/text) or paste course content -> DRAFT for review.
    Nothing reaches students/visitors before publish."""
    if _is_advisor():
        return _advisor_blocked()
    src = request.form if request.files.get("file") is not None else \
        (request.get_json(silent=True) or {})
    fac, err = _faculty_info_target(src)
    if err:
        return err
    code = str(src.get("course_code") or "").strip().upper()
    if code not in _course_codes_of(fac):
        return jsonify({"error": f"اختر مقرراً من مقررات الكلية: {code}"}), 400
    title = str(src.get("title") or "").strip()[:200]
    source_name = ""
    if request.files.get("file") is not None:
        f = request.files["file"]
        text, xerr = _extract_text_upload(f)
        if xerr:
            return jsonify({"error": xerr}), 400
        source_name = f.filename or ""
    else:
        text = str(src.get("body") or src.get("text") or "")
    if not text or len(text.strip()) < 20:
        return jsonify({"error": "المحتوى قصير جداً — أضف نصاً كافياً عن المقرر"}), 400
    row = CourseContent(
        university=faculties.university_of_faculty(fac), faculty=fac,
        course_code=code, title=title, body=text.strip(),
        status="draft", source_name=source_name,
        created_by=session.get("admin_username", ""))
    db.session.add(row)
    db.session.commit()
    _audit("course_content.create", target=f"{fac}/{code}",
           details=f"draft id={row.id}")
    return jsonify({"success": True, "item": row.to_dict()})

@bp.route("/admin/api/course-content/bulk", methods=["POST"])
@admin_required
def admin_course_content_bulk():
    """One file covering several courses -> one DRAFT per course for human
    review. Gemini classifies the original text blocks against THIS
    faculty's course list only (works with no course codes in the file);
    unclear material becomes an unclassified draft, never a guess. When
    Gemini is unavailable the deterministic course-code-heading split is
    used and the response says so honestly. Nothing auto-publishes."""
    if _is_advisor():
        return _advisor_blocked()
    src = request.form if request.files.get("file") is not None else \
        (request.get_json(silent=True) or {})
    fac, err = _faculty_info_target(src)
    if err:
        return err
    if request.files.get("file") is not None:
        f = request.files["file"]
        text, xerr = _extract_text_upload(f)
        if xerr:
            return jsonify({"error": xerr}), 400
        source_name = f.filename or ""
    else:
        text = str(src.get("body") or src.get("text") or "")
        source_name = ""
    if not text or len(text.strip()) < 20:
        return jsonify({"error": "الملف قصير جداً — أضف نصاً كافياً"}), 400
    courses = _courses_of(fac)
    if not courses:
        return jsonify({"error": "لا توجد مقررات مسجلة لهذه الكلية بعد"}), 400
    names = {c["code"].strip().upper(): c["name"] for c in courses}
    method = "gemini"
    try:
        sections = course_content_split.split_with_gemini(text, courses)
    except course_content_split.SplitUnavailable:
        method = "fallback_headings"
        sections = course_content_split.split_by_headings(text, courses)
        if not sections:
            return jsonify({
                "error": "تعذر استخدام Gemini لتقسيم الملف حالياً، ولم "
                         "يُعثر فيه على عناوين برموز مقررات الكلية — "
                         "حاول مرة أخرى لاحقاً، أو ضع رمز كل مقرر في "
                         "سطر عنوان قبل محتواه، أو ارفع كل مقرر على حدة",
                "method": method}), 400
    created, unclassified = [], 0
    for section in sections:
        body = (section.get("body") or "").strip()
        if len(body) < 10:
            continue
        code = (section.get("course_code") or "").strip().upper()
        if code and code not in names:
            code = ""  # never trust a code outside this faculty
        if code:
            title = (section.get("title") or
                     f"{code} — {names[code]}").strip()[:200]
            created.append(code)
        else:
            title = "غير مصنف — يحتاج مراجعة واختيار المقرر"
            unclassified += 1
        db.session.add(CourseContent(
            university=faculties.university_of_faculty(fac), faculty=fac,
            course_code=code, title=title, body=body, status="draft",
            source_name=source_name,
            created_by=session.get("admin_username", "")))
    if not created and not unclassified:
        return jsonify({"error": "الأقسام المستخرجة قصيرة جداً — راجع الملف"}), 400
    db.session.commit()
    _audit("course_content.bulk", target=fac,
           details=f"method={method} drafts={len(created)} "
                   f"unclassified={unclassified}")
    total = len(created) + unclassified
    if method == "gemini":
        message = (f"قسّم Gemini الملف وأُنشئت {total} مسودة"
                   + (f"، منها {unclassified} غير مصنفة" if unclassified else "")
                   + " — راجع كل مسودة واختر مقرر غير المصنف ثم انشر.")
    else:
        message = ("تعذر استخدام Gemini حالياً، فاستخدم النظام التقسيم "
                   f"بعناوين أكواد المقررات وأُنشئت {total} مسودة"
                   + (f"، منها {unclassified} غير مصنفة" if unclassified else "")
                   + " — راجع كل مسودة ثم انشرها.")
    return jsonify({"success": True, "method": method,
                    "created_drafts": created,
                    "unclassified_drafts": unclassified,
                    "message": message})

@bp.route("/admin/api/course-content/<int:content_id>",
          methods=["GET", "PUT", "DELETE"])
@admin_required
def admin_course_content_item(content_id):
    if _is_advisor():
        return _advisor_blocked()
    row, err = _content_row_or_404(content_id)
    if err:
        return err
    if request.method == "GET":
        return jsonify({"success": True, "item": row.to_dict()})
    if request.method == "DELETE":
        fac = row.faculty
        db.session.delete(row)
        db.session.commit()
        for _k in [k for k in response_cache if k and k[0] == fac]:
            response_cache.pop(_k, None)
        return jsonify({"success": True})
    body = request.get_json() or {}
    if "title" in body:
        row.title = str(body["title"] or "").strip()[:200]
    if "body" in body:
        text = str(body["body"] or "").strip()
        if len(text) < 20:
            return jsonify({"error": "المحتوى قصير جداً"}), 400
        row.body = text
    if "course_code" in body:
        code = str(body["course_code"] or "").strip().upper()
        # "" = back to unclassified (review state); anything else must be
        # a course of this row's own faculty.
        if code and code not in _course_codes_of(row.faculty):
            return jsonify({"error": "اختر مقرراً من مقررات الكلية"}), 400
        row.course_code = code
        if not code and row.status == "published":
            row.status = "draft"
            row.published_at = None
    db.session.commit()
    return jsonify({"success": True, "item": row.to_dict()})

@bp.route("/admin/api/course-content/<int:content_id>/<action>",
          methods=["POST"])
@admin_required
def admin_course_content_action(content_id, action):
    if _is_advisor():
        return _advisor_blocked()
    row, err = _content_row_or_404(content_id)
    if err:
        return err
    from datetime import datetime as _dt
    if action == "publish":
        if not row.course_code or \
                row.course_code not in _course_codes_of(row.faculty):
            return jsonify({"error": "هذا المحتوى غير مصنف — اختر مقرره "
                                     "من مقررات الكلية أولاً ثم انشره"}), 400
        row.status = "published"
        row.published_at = _dt.utcnow()
    elif action == "unpublish":
        row.status = "draft"
        row.published_at = None
    else:
        return jsonify({"error": "إجراء غير معروف"}), 400
    db.session.commit()
    for _k in [k for k in response_cache if k and k[0] == row.faculty]:
        response_cache.pop(_k, None)
    _audit(f"course_content.{action}",
           target=f"{row.faculty}/{row.course_code}",
           details=f"id={row.id}")
    return jsonify({"success": True, "item": row.to_dict(with_body=False)})

@bp.route("/admin/api/advisor/import-students", methods=["POST"])
@admin_required
def admin_advisor_import_students():
    """Item 21: an advisor uploads a file of HIS students' data.
    Preview writes nothing; commit imports (scoped to his faculty only)
    and assigns those students to him. A student of another faculty or
    university is an error row, never silently taken."""
    if _admin_scope_type() != "advisor":
        return jsonify({"error": "رفع ملف الطلاب متاح للمرشد الأكاديمي فقط"}), 403
    acc = _current_admin()
    uni = faculties.university_of_faculty(acc.faculty or "")
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "اختر ملف بيانات الطلاب أولاً"}), 400
    rows, rerr = _read_table_upload(f)
    if rerr:
        return jsonify({"error": rerr}), 400
    # faculty column defaults to the advisor's faculty when omitted
    norm_rows = []
    for n, row in enumerate(rows, start=2):
        row = dict(row)
        if not str(row.get("faculty") or "").strip():
            row["faculty"] = acc.faculty or ""
        norm_rows.append((n, row))
    from data_import import _apply_students
    actions, errors, skipped = _IMPORT_VALIDATORS["students"](
        norm_rows, uni, {acc.faculty})
    stage = (request.form.get("stage") or "preview").strip().lower()
    resp = {"success": True, "stage": stage, "faculty": acc.faculty,
            "university": uni, "total_rows": len(rows),
            "valid_rows": len(actions), "error_rows": len(errors),
            "errors": errors}
    if stage == "commit":
        applied = _apply_students(actions, uni, origin="advisor")
        assigned = 0
        for n, row in norm_rows:
            sid = str(row.get("student_id") or "").strip()
            if not sid or sid.startswith("EXAMPLE"):
                continue
            prof = StudentProfile.query.filter_by(
                student_id=sid, faculty=acc.faculty).first()
            if prof and prof.advisor_id in (None, acc.id):
                prof.advisor_id = acc.id
                assigned += 1
        db.session.commit()
        resp["applied"] = applied
        resp["assigned_to_you"] = assigned
        _audit("advisor.import_students", target=acc.faculty,
               details=f"valid={len(actions)} errors={len(errors)} "
                       f"assigned={assigned}")
    return jsonify(resp)

@bp.route("/admin/api/scope-options")
@admin_required
def admin_scope_options():
    """Item 28: dependent university->faculty picker data, trimmed to the
    caller's scope. mode=advisor|visitor|content limits faculties to
    those whose regulation is in the system (has_data)."""
    mode = str(request.args.get("mode") or "").strip()
    t = _admin_scope_type()
    out = []
    for u in faculties.universities():
        if not _demo_content_visible() and u["slug"] == DEMO_UNIVERSITY_SLUG:
            continue
        if t == "university" and u["slug"] != session.get("admin_scope_id"):
            continue
        facs = []
        for f in u["faculties"]:
            if not _demo_content_visible() and f["slug"].startswith("demo_"):
                continue
            if t == "faculty" and f["slug"] != _admin_scope():
                continue
            if t == "advisor" and f["slug"] != _admin_scope():
                continue
            has = faculties.has_data(f["slug"])
            if mode in ("advisor", "visitor", "content") and not has:
                continue
            facs.append({"slug": f["slug"], "name_ar": f["name_ar"],
                         "name_en": f["name_en"], "has_data": has,
                         "status": f["status"]})
        if facs or t == "global":
            out.append({"slug": u["slug"], "name_ar": u["name_ar"],
                        "name_en": u["name_en"], "faculties": facs})
    return jsonify({"success": True, "universities": out})

@bp.route("/admin/api/accounts")
@admin_required
def admin_accounts_list():
    if _is_advisor():
        return _advisor_blocked()
    facs, unis = _scoped_registry()
    return jsonify({"success": True,
                    "accounts": [a.to_dict() for a in _accounts_visible()],
                    "faculties": facs,
                    "universities": unis})

@bp.route("/admin/api/accounts", methods=["POST"])
@admin_required
def admin_accounts_create():
    body = request.get_json() or {}
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "").strip()
    scope_type = str(body.get("scope_type") or "faculty").strip()
    faculty_slug = str(body.get("faculty") or "").strip()
    university_slug = str(body.get("university") or body.get("scope_id") or "").strip()
    display_name = str(body.get("display_name") or "").strip()[:120]
    if not username or not password:
        return jsonify({"error": "اسم المستخدم وكلمة المرور مطلوبان"}), 400
    err = validate_username(username) or validate_password(password)
    if err:
        return jsonify({"error": err}), 400
    my_type = _admin_scope_type()
    if my_type == "advisor":
        return _advisor_blocked()
    # Item 21 (temporary): the owner may create an ADVISOR-TRYOUT account
    # so advisors can try the system before any university subscribes —
    # university then faculty (dependent), regulation-bearing faculties
    # only. Removed when the university subscribes.
    tryout = bool(body.get("tryout")) and my_type == "global" \
        and scope_type == "advisor"
    if my_type == "global" and scope_type != "university" and not tryout:
        return jsonify({"error": "مالك المنصة ينشئ حسابات مسؤولي الجامعات فقط — وحسابات المرشدين التجريبية المؤقتة لكليات لها لائحة في النظام"}), 403
    if tryout:
        if not university_slug or not faculties.university(university_slug):
            return jsonify({"error": "اختر الجامعة أولاً"}), 400
        if faculty_slug not in faculties.faculties_of_university(university_slug):
            return jsonify({"error": "اختر كلية تابعة للجامعة المختارة"}), 400
        if not faculties.has_data(faculty_slug):
            return jsonify({"error": "المرشد التجريبي يُضاف فقط لكلية لائحتها موجودة في النظام"}), 400
    if my_type == "faculty":
        # a faculty admin may ONLY create human-advisor accounts of his faculty
        if scope_type != "advisor":
            return jsonify({"error": "أدمن الكلية ينشئ حسابات مرشدين لكليته فقط"}), 403
        faculty_slug = _admin_scope() or ""
    if my_type == "university":
        if scope_type != "faculty":
            # review note 23: a university admin creates FACULTY-ADMIN
            # accounts only — advisor accounts are the faculty admin's.
            return jsonify({"error": "مسؤول الجامعة ينشئ حسابات مسؤولي الكليات فقط — حسابات المرشدين ينشئها مسؤول الكلية"}), 403
        if faculty_slug not in _allowed_faculties():
            return jsonify({"error": "الكلية دي مش تابعة لجامعتك"}), 403
    if scope_type == "university":
        if not university_slug or not faculties.university(university_slug):
            return jsonify({"error": "اختار جامعة صحيحة للحساب"}), 400
        faculty_slug = ""
    elif scope_type in ("faculty", "advisor"):
        if not faculty_slug or not faculties.get(faculty_slug):
            return jsonify({"error": "اختار كلية صحيحة للحساب"}), 400
        if scope_type == "advisor" and not faculties.has_data(faculty_slug):
            return jsonify({"error": "حساب المرشد يُضاف فقط لكلية لائحتها موجودة في النظام"}), 400
    else:
        return jsonify({"error": "نوع حساب غير معروف"}), 400
    if username == ADMIN_USERNAME:
        return jsonify({"error": "اسم المستخدم ده محجوز للمسؤول العام"}), 400
    if AdminAccount.query.filter_by(username=username).first():
        return jsonify({"error": "اسم المستخدم موجود قبل كده"}), 400
    if User.query.filter_by(username=username).first():
        return jsonify({"error": "اسم المستخدم مستخدم كحساب طالب"}), 400
    acct = AdminAccount(username=username,
                        password_hash=generate_password_hash(password),
                        faculty=faculty_slug, scope_type=scope_type,
                        scope_id=university_slug if scope_type == "university" else "",
                        display_name=display_name,
                        is_active=True, is_tryout=tryout,
                        # note 14: the creation password is TEMPORARY — the
                        # holder must replace it at first login, so the
                        # creator never knows the account's real password.
                        must_change_password=True)
    db.session.add(acct)
    db.session.commit()
    _audit("account.create", target=username,
           details=f"scope_type={scope_type} faculty={faculty_slug} university={university_slug}")
    return jsonify({"success": True, "account": acct.to_dict(),
                    "temporary_password": True})

def _account_manage_forbidden(acct):
    """None when the caller may activate/deactivate/delete `acct`, else a 403.

    v11 fix: these actions were owner-only, so a university admin could not
    suspend a faculty/advisor account of his own university and a faculty
    admin could not suspend his own advisors. Now any admin above the advisor
    may manage exactly the accounts _accounts_visible() shows him — which
    never includes his own account or anything outside his scope. (v12: for
    the owner that visible set is university-admin accounts only, so he gets
    403 when trying to manage a faculty/advisor account.)
    """
    if _is_advisor():
        return _advisor_blocked()
    if acct.id not in {a.id for a in _accounts_visible()}:
        return jsonify({"error": "الحساب ده خارج نطاق حسابك"}), 403
    return None

@bp.route("/admin/api/accounts/<int:acct_id>/deactivate", methods=["POST"])
@admin_required
def admin_accounts_deactivate(acct_id):
    acct = AdminAccount.query.get_or_404(acct_id)
    denied = _account_manage_forbidden(acct)
    if denied is not None:
        return denied
    acct.is_active = False
    db.session.commit()
    return jsonify({"success": True, "account": acct.to_dict()})

@bp.route("/admin/api/accounts/<int:acct_id>/activate", methods=["POST"])
@admin_required
def admin_accounts_activate(acct_id):
    acct = AdminAccount.query.get_or_404(acct_id)
    denied = _account_manage_forbidden(acct)
    if denied is not None:
        return denied
    acct.is_active = True
    db.session.commit()
    return jsonify({"success": True, "account": acct.to_dict()})

@bp.route("/admin/api/accounts/<int:acct_id>", methods=["DELETE"])
@admin_required
def admin_accounts_delete(acct_id):
    acct = AdminAccount.query.get_or_404(acct_id)
    denied = _account_manage_forbidden(acct)
    if denied is not None:
        return denied
    db.session.delete(acct)
    db.session.commit()
    return jsonify({"success": True})

def _save_universities_registry():
    reg = {}
    for u in faculties.universities():
        reg[u["slug"]] = {"name_ar": u["name_ar"], "name_en": u["name_en"],
                          "faculties": [f["slug"] for f in u["faculties"]]}
    path = os.path.join(base_dir, "faculties", "universities.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=2)
    faculties.load()
    return reg

@bp.route("/admin/api/universities")
@admin_required
def admin_universities_list():
    if _admin_scope_type() in ("faculty", "advisor"):
        return jsonify({"error": "غير متاح لأدمن كلية أو مرشد"}), 403
    unis = faculties.universities()
    if _admin_scope_type() == "university":
        unis = [u for u in unis if u["slug"] == session.get("admin_scope_id")]
    # v12: registry rows carry AGGREGATE COUNTS ONLY (faculties / students /
    # admin accounts per university) — never student names or details. This
    # is the owner's platform view: universities as clients, in numbers.
    profiles = StudentProfile.query.all()
    accts = AdminAccount.query.all()
    conns = {c.university: c for c in PlatformConnection.query.all()}
    out = []
    for u in unis:
        fslugs = {f["slug"] for f in u["faculties"]}
        _conn = conns.get(u["slug"])
        out.append({
            "slug": u["slug"], "name_ar": u["name_ar"], "name_en": u["name_en"],
            "connection": {
                "connected": bool(_conn and _conn.is_active
                                  and _conn.api_key_hash),
                "platform_url": (_conn.platform_url or "") if _conn else "",
                "last_sync": _last_sync_entry(u["slug"])},
            "faculties": [{"slug": f["slug"], "name_ar": f["name_ar"],
                           "name_en": f["name_en"], "status": f["status"]}
                          for f in u["faculties"]],
            "faculties_count": len(fslugs),
            "students_count": sum(1 for p in profiles
                                  if (p.faculty or "") in fslugs),
            "admin_accounts_count": sum(
                1 for a in accts
                if ((a.scope_type or "") == "university"
                    and (a.scope_id or "") == u["slug"])
                or (a.faculty or "") in fslugs)})
    # v19 (comment 10): the owner's list also carries each university's
    # subscription state WITH DATES (the minimal comment-9 state) so the
    # end-subscription / delete actions sit next to their facts.
    subs_by_uni = {}
    for s in FacultySubscription.query.all():
        subs_by_uni.setdefault(s.university, []).append(s)
    for entry in out:
        subs = subs_by_uni.get(entry["slug"], [])
        entry["subscriptions"] = [s.to_dict() for s in subs]
        statuses = {(s.status or "active") for s in subs}
        entry["subscription_status"] = (
            "active" if "active" in statuses else
            "retention" if "retention" in statuses else
            "ended" if "ended" in statuses else "none")
    # live-round issues 3+4: every row also carries its REAL aggregate
    # statistics (recorded students and their engagement) and its state
    # classification — subscribed vs has-data vs registry-only — and the
    # totals count REAL universities/faculties only: a registry-only row
    # (or, in production, the demo university) stays listed so the owner
    # can manage/delete it, but it never inflates a platform number.
    uni_stats = _owner_university_stats()
    for entry in out:
        st = uni_stats.get(entry["slug"])
        if st is None:      # production: the demo university row
            entry.update({"state": "registry_only", "group": "registry_only",
                          "counted": False, "faculties_with_data": 0,
                          "stats": {"students": entry["students_count"],
                                    "questions": 0, "answered": 0,
                                    "answer_rate": 0.0, "clarifications": 0,
                                    "pending_learning": 0,
                                    "active_students_7d": 0,
                                    "active_students_30d": 0,
                                    "questions_7d": 0, "questions_30d": 0}})
            continue
        entry.update({
            "state": st["state"], "group": st["group"],
            "counted": st["counted"],
            "faculties_with_data": st["faculties_with_data"],
            "stats": {"students": st["students"],
                      "questions": st["questions"],
                      "answered": st["answered"],
                      "answer_rate": st["answer_rate"],
                      "clarifications": st["clarifications"],
                      "pending_learning": st["pending_learning"],
                      "active_students_7d": st["active_students_7d"],
                      "active_students_30d": st["active_students_30d"],
                      "questions_7d": st["questions_7d"],
                      "questions_30d": st["questions_30d"]}})
    counted = [u for u in out if u.get("counted")]
    totals = {"universities": len(counted),
              "subscribed_universities": sum(
                  1 for u in counted if u["group"] == "subscribed"),
              "data_universities": sum(
                  1 for u in counted if u["group"] == "has_data"),
              "faculties": sum(u["faculties_with_data"] for u in counted),
              "students": sum(u["students_count"] for u in counted),
              "admin_accounts": sum(u["admin_accounts_count"]
                                    for u in counted),
              "registry_universities": len(out),
              "registry_faculties": sum(u["faculties_count"] for u in out)}
    return jsonify({"success": True, "universities": out, "totals": totals})

@bp.route("/admin/api/universities", methods=["POST"])
@super_admin_required
def admin_universities_create():
    """Create a university AND (note 21) its first university-admin account
    in ONE flow — the account data is validated BEFORE anything is written,
    so a bad account never leaves a half-created university behind.
    Separate account management remains for later changes."""
    body = request.get_json() or {}
    slug = re.sub(r"[^a-z0-9_]+", "_", str(body.get("slug") or "").strip().lower()).strip("_")
    name_ar = str(body.get("name_ar") or "").strip()
    name_en = str(body.get("name_en") or "").strip()
    if not slug or not (name_ar or name_en):
        return jsonify({"error": "اكتب كود الجامعة واسمها"}), 400
    err = (validate_arabic_text(name_ar, "اسم الجامعة بالعربية")
           or validate_english_text(name_en, "اسم الجامعة بالإنجليزية"))
    if err:
        return jsonify({"error": err}), 400
    if faculties.university(slug):
        return jsonify({"error": "في جامعة بالكود ده قبل كده"}), 400
    admin_spec = body.get("admin") or {}
    admin_user = str(admin_spec.get("username") or "").strip()
    admin_pass = str(admin_spec.get("password") or "")
    if admin_user or admin_pass:
        err = validate_username(admin_user) or validate_password(admin_pass)
        if err:
            return jsonify({"error": "بيانات حساب مسؤول الجامعة: " + err}), 400
        if admin_user == ADMIN_USERNAME:
            return jsonify({"error": "اسم مستخدم مسؤول الجامعة محجوز للمسؤول العام"}), 400
        if AdminAccount.query.filter_by(username=admin_user).first():
            return jsonify({"error": "اسم مستخدم مسؤول الجامعة موجود قبل كده"}), 400
        if User.query.filter_by(username=admin_user).first():
            return jsonify({"error": "اسم مستخدم مسؤول الجامعة مستخدم كحساب طالب"}), 400
    path = os.path.join(base_dir, "faculties", "universities.json")
    try:
        with open(path, encoding="utf-8") as f:
            reg = json.load(f)
    except Exception:
        reg = {}
    reg[slug] = {"name_ar": name_ar or slug, "name_en": name_en or slug,
                 "faculties": []}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=2)
    faculties.load()
    account = None
    if admin_user:
        acct = AdminAccount(
            username=admin_user,
            password_hash=generate_password_hash(admin_pass),
            faculty="", scope_type="university", scope_id=slug,
            display_name="", is_active=True,
            must_change_password=True)   # temporary creation password
        db.session.add(acct)
        db.session.commit()
        account = acct.to_dict()
    _audit("university.create", target=slug,
           details="with first university-admin account" if account else "")
    return jsonify({"success": True, "university": {"slug": slug,
                    "name_ar": reg[slug]["name_ar"], "name_en": reg[slug]["name_en"],
                    "faculties": []},
                    "account": account,
                    "temporary_password": bool(account)})

@bp.route("/admin/api/universities/<uslug>/faculties", methods=["POST"])
@super_admin_required
def admin_universities_assign_faculty(uslug):
    """Move a faculty (that exists in the faculties system) under a university."""
    body = request.get_json() or {}
    fslug = str(body.get("faculty") or "").strip()
    if not faculties.university(uslug):
        return jsonify({"error": "جامعة غير معروفة"}), 400
    if not fslug or not faculties.get(fslug):
        return jsonify({"error": "كلية غير معروفة"}), 400
    path = os.path.join(base_dir, "faculties", "universities.json")
    with open(path, encoding="utf-8") as f:
        reg = json.load(f)
    for u in reg.values():
        if fslug in u.get("faculties", []):
            u["faculties"].remove(fslug)
    reg[uslug].setdefault("faculties", []).append(fslug)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=2)
    faculties.load()
    return jsonify({"success": True, "faculty": fslug, "university": uslug})

def _ensure_faculty_registry_entry(uni, slug, name_ar="", name_en=""):
    """v19 (comments 4/5): make sure `slug` exists as a faculty entry of
    university `uni` — folder + config.json (status no_data until a
    regulation is published) and a line in universities.json. Returns an
    error string, or None. A slug owned by ANOTHER university is an
    error: a faculty is bound to exactly one university."""
    owner_uni = faculties.university_of_faculty(slug)
    if owner_uni and owner_uni != uni:
        return "هذه الكلية مسجلة تحت جامعة أخرى — لا يمكن ربطها بجامعتين"
    folder = _faculty_folder(slug)
    cfg_path = os.path.join(folder, "config.json")
    if not os.path.isfile(cfg_path):
        os.makedirs(folder, exist_ok=True)
        cfg = {"slug": slug, "status": "no_data",
               "name_ar": name_ar or slug, "name_en": name_en or slug,
               "aliases": [a for a in (name_ar, name_en) if a],
               "rules": {}}
        tmp = cfg_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, cfg_path)
    if not owner_uni:
        path = os.path.join(base_dir, "faculties", "universities.json")
        try:
            with open(path, encoding="utf-8") as f:
                reg = json.load(f)
        except Exception:
            reg = {}
        if uni not in reg:
            return "جامعة غير معروفة"
        reg[uni].setdefault("faculties", [])
        if slug not in reg[uni]["faculties"]:
            reg[uni]["faculties"].append(slug)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(reg, f, ensure_ascii=False, indent=2)
    faculties.load()
    return None

@bp.route("/admin/api/faculties", methods=["POST"])
@admin_required
def admin_faculty_create():
    """Comment 4: the university admin creates a NEW faculty under HIS
    university, together with its first faculty-admin account, in one
    step (the account is validated before anything is written). The new
    faculty is an empty shell — status no_data, the bot honestly answers
    no-data for it, and it stays OUT of student registration until its
    regulation is published through the draft → review → publish flow."""
    if _admin_scope_type() != "university":
        return jsonify({"error": "إنشاء الكليات يتم من حساب مسؤول "
                                 "الجامعة فقط، وتحت جامعته هو"}), 403
    uni = session.get("admin_scope_id", "")
    body = request.get_json() or {}
    name_ar = str(body.get("name_ar") or "").strip()
    name_en = str(body.get("name_en") or "").strip()
    err = (validate_arabic_text(name_ar, "اسم الكلية بالعربية")
           or validate_english_text(name_en, "اسم الكلية بالإنجليزية"))
    if err:
        return jsonify({"error": err}), 400
    slug = re.sub(r"[^a-z0-9_]+", "_",
                  str(body.get("slug") or name_en).strip().lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)
    if not slug:
        return jsonify({"error": "تعذر اشتقاق كود للكلية من اسمها "
                                 "الإنجليزي"}), 400
    if faculties.get(slug) or faculties.university_of_faculty(slug):
        return jsonify({"error": "توجد كلية بهذا الكود/الاسم في النظام "
                                 "من قبل"}), 400
    admin_spec = body.get("admin") or {}
    admin_user = str(admin_spec.get("username") or "").strip()
    admin_pass = str(admin_spec.get("password") or "")
    if not admin_user or not admin_pass:
        return jsonify({"error": "حساب أول مسؤول للكلية (اسم المستخدم "
                                 "وكلمة المرور المؤقتة) جزء من خطوة "
                                 "الإنشاء — أدخلهما معاً"}), 400
    err = validate_username(admin_user) or validate_password(admin_pass)
    if err:
        return jsonify({"error": "بيانات حساب مسؤول الكلية: " + err}), 400
    if admin_user == ADMIN_USERNAME:
        return jsonify({"error": "اسم المستخدم هذا محجوز للمسؤول العام"}), 400
    if AdminAccount.query.filter_by(username=admin_user).first():
        return jsonify({"error": "اسم مستخدم مسؤول الكلية موجود قبل كده"}), 400
    if User.query.filter_by(username=admin_user).first():
        return jsonify({"error": "اسم مستخدم مسؤول الكلية مستخدم كحساب "
                                 "طالب"}), 400
    err = _ensure_faculty_registry_entry(uni, slug, name_ar, name_en)
    if err:
        return jsonify({"error": err}), 400
    acct = AdminAccount(
        username=admin_user,
        password_hash=generate_password_hash(admin_pass),
        faculty=slug, scope_type="faculty", scope_id="",
        display_name=str(admin_spec.get("display_name") or "").strip(),
        is_active=True, must_change_password=True)
    db.session.add(acct)
    db.session.commit()
    _audit("faculty.create", target=f"{uni}/{slug}",
           details="with first faculty-admin account")
    return jsonify({"success": True,
                    "faculty": {"slug": slug, "name_ar": name_ar,
                                "name_en": name_en, "status": "no_data",
                                "university": uni},
                    "account": acct.to_dict(), "temporary_password": True,
                    "message": "أُنشئت الكلية وحساب مسؤولها. الكلية فارغة "
                               "الآن ولن تظهر في تسجيل الطلاب حتى تُنشر "
                               "لائحتها."})

_STUDENT_OWNED_MODELS = None

def _plain_db_url(url):
    """The database URL WITHOUT the SQLAlchemy driver suffix.

    app.config carries e.g. postgresql+psycopg2:// (app.py rewrites the
    env URL so SQLAlchemy picks the shipped psycopg2 driver), but the
    external tools backup.py hands the URL to — pg_dump above all —
    cannot parse a "+driver" scheme and exit nonzero. Every URL that
    leaves the process for an external tool must go through here.
    """
    return re.sub(r"^([a-zA-Z0-9]+)\+[a-zA-Z0-9_]+://", r"\1://",
                  url or "")

def _take_backup(tag):
    """Run the shipped backup.py against the live database and return the
    produced backup file path ('' on failure). The activation and purge
    protocols treat a failed backup as a hard stop — nothing is deleted
    without one."""
    import subprocess
    try:
        env = dict(os.environ)
        from flask import has_app_context
        _uri = (current_app.config["SQLALCHEMY_DATABASE_URI"]
                if has_app_context()
                else __import__("app").app.config["SQLALCHEMY_DATABASE_URI"])
        env["DATABASE_URL"] = _plain_db_url(_uri)
        bdir = os.path.join(base_dir, "backups")
        env["BACKUP_DIR"] = bdir
        before = set(os.listdir(bdir)) if os.path.isdir(bdir) else set()
        r = subprocess.run([sys.executable,
                            os.path.join(base_dir, "backup.py")],
                           cwd=base_dir, env=env, capture_output=True,
                           text=True, timeout=300)
        if r.returncode != 0:
            print(f"[backup] {tag} failed: {r.stdout} {r.stderr}",
                  flush=True)
            return ""
        after = sorted(f for f in os.listdir(bdir)
                       if f.startswith("backup-")
                       and not f.endswith(".json"))
        new = [f for f in after if f not in before] or after
        return os.path.join(bdir, new[-1]) if new else ""
    except Exception as e:
        print(f"[backup] {tag} error: {e}", flush=True)
        return ""

def _delete_student_account(user):
    """Permanently remove one student account and every row it owns.
    Used ONLY by the subscription protocols (comments 3/9) — the caller
    is responsible for the backup, report and tombstone discipline."""
    global _STUDENT_OWNED_MODELS
    if _STUDENT_OWNED_MODELS is None:
        _STUDENT_OWNED_MODELS = [
            Chat, StudentProfile, ReviewRequest, UnmatchedQuestion,
            QuizGrade, WarningNotice, AttendanceRecord, Notification,
            AdvisorNote, EmailVerificationToken,
            MemoryNote, Enrollment]
    for model in _STUDENT_OWNED_MODELS:
        model.query.filter_by(user_id=user.id).delete(
            synchronize_session=False)
    db.session.delete(user)
    db.session.commit()

def _send_trial_deletion_email(profile):
    """Comment 3ز: the deletion notice is also emailed to the student's
    VERIFIED address at deletion time. Returns True when the notice was
    actually delivered (SMTP) or recorded on the dev path."""
    email = (profile.email or "").strip()
    if not email or not profile.email_verified:
        return False
    body = ("حسابك التجريبي في «المرشد الأكاديمي الذكي» حُذف لأن كليتك "
            "اشتركت رسمياً في المنصة.\n"
            "الدخول الآن يكون من منصة الجامعة الرسمية بحسابك الجامعي.\n"
            "— المرشد الأكاديمي الذكي")
    if mail_configured():
        try:
            send_mail(email, "حُذف حسابك التجريبي — كليتك اشتركت رسمياً",
                      body)
            return True
        except Exception as e:
            print(f"[subscription] deletion email failed: {e}", flush=True)
            return False
    if not IS_PRODUCTION:
        try:
            outbox = os.path.join(current_app.instance_path, "dev_outbox.log")
            with open(outbox, "a", encoding="utf-8") as f:
                f.write(f"to={email} subject=trial-deleted body={body}\n")
        except Exception:
            pass
        return True
    return False

@bp.route("/admin/api/subscriptions")
@admin_required
def admin_subscriptions_list():
    """Owner: every subscription row. University admin: his university's
    rows only. Faculty admins/advisors: not available."""
    t = _admin_scope_type()
    if t in ("faculty", "advisor"):
        return jsonify({"error": "غير متاح لهذا النوع من الحسابات"}), 403
    q = FacultySubscription.query
    if t == "university":
        q = q.filter_by(university=session.get("admin_scope_id", ""))
    rows = q.order_by(FacultySubscription.id.desc()).all()
    return jsonify({"success": True,
                    "subscriptions": [r.to_dict() for r in rows],
                    "retention_default_days": RETENTION_DEFAULT_DAYS})

@bp.route("/admin/api/subscriptions/activate", methods=["POST"])
@admin_required
def admin_subscription_activate():
    """Comment 3: activate a faculty's REAL subscription. Protocol, in
    order: (1) the university's platform connection is live and a commit
    sync has run; (2) official platform accounts for THIS faculty exist
    and resolve to working logins; (3) an automatic backup is taken;
    (4) ONLY THEN are the faculty's self-registered (trial) accounts
    permanently deleted, each leaving a minimal tombstone + an emailed
    notice; (5) a deletion report is stored on the subscription row.
    The demo university is a permanent exception: never activatable."""
    if _admin_scope_type() != "university":
        return jsonify({"error": "تفعيل الاشتراك يتم من حساب مسؤول "
                                 "الجامعة المالكة للاتصال"}), 403
    uni = session.get("admin_scope_id", "")
    body = request.get_json() or {}
    faculty = str(body.get("faculty") or "").strip()
    if not faculty or faculty not in faculties.faculties_of_university(uni):
        return jsonify({"error": "اختر كلية من كليات جامعتك"}), 400
    if uni == DEMO_UNIVERSITY_SLUG:
        return jsonify({"error": "الجامعة التجريبية استثناء دائم: تبقى "
                                 "للعرض والتدريب ولا يُفعَّل لها اشتراك "
                                 "حقيقي أبداً"}), 400
    existing = _subscription_row(uni, faculty)
    if existing and (existing.status or "active") in ("active", "retention"):
        return jsonify({"error": "هذه الكلية مشتركة بالفعل (أو في فترة "
                                 "احتفاظ) — لا يمكن تفعيل اشتراك ثانٍ"}), 400
    conn = PlatformConnection.query.filter_by(university=uni).first()
    if not conn or not conn.is_active or not conn.api_key_hash:
        return jsonify({"error": "اتصال منصة الجامعة غير مفعّل أو لا "
                                 "يملك مفتاح مزامنة — فعّل الاتصال "
                                 "وشغّل مزامنة أولاً"}), 400
    synced = SyncLog.query.filter_by(university=uni, stage="commit").first()
    if not synced:
        return jsonify({"error": "لم تصل أي مزامنة ملتزَمة من منصة "
                                 "الجامعة بعد — زامِن بيانات الطلاب "
                                 "الرسمية أولاً"}), 400
    officials = [p for p in StudentProfile.query.filter_by(
        faculty=faculty, origin="platform").all()
        if User.query.get(p.user_id)]
    if not officials:
        return jsonify({"error": "لا توجد حسابات رسمية من المنصة لهذه "
                                 "الكلية بعد — التفعيل يتطلب إنشاء "
                                 "الحسابات الرسمية والتحقق منها أولاً"}), 400
    backup_path = _take_backup("pre-activation")
    if not backup_path:
        return jsonify({"error": "تعذّر أخذ النسخة الاحتياطية الإلزامية "
                                 "— أُوقف التفعيل ولم يتغير أي شيء"}), 500
    deleted_names, emails_sent = [], 0
    trials = StudentProfile.query.filter_by(
        faculty=faculty, origin="self").all()
    for prof in trials:
        user = User.query.get(prof.user_id)
        if not user:
            continue
        sent = _send_trial_deletion_email(prof)
        emails_sent += 1 if sent else 0
        db.session.add(DeletedAccountNotice(
            username=user.username, email=prof.email or "",
            faculty=faculty, university=uni, email_sent=sent))
        db.session.commit()
        deleted_names.append(user.username)
        _delete_student_account(user)
    # Item 21: temporary advisor-tryout accounts of this faculty are
    # removed once the university really subscribes.
    tryout_removed = []
    for acc in AdminAccount.query.filter_by(
            faculty=faculty, scope_type="advisor", is_tryout=True).all():
        for prof in StudentProfile.query.filter_by(advisor_id=acc.id).all():
            prof.advisor_id = None
        tryout_removed.append(acc.username)
        db.session.delete(acc)
    db.session.commit()
    report = {"deleted_usernames": deleted_names,
              "tryout_advisors_removed": tryout_removed,
              "deleted_count": len(deleted_names),
              "notices_emailed": emails_sent,
              "official_students_verified": len(officials),
              "backup": backup_path}
    row = existing or FacultySubscription(university=uni, faculty=faculty)
    row.is_active = True
    row.status = "active"
    row.activated_by = session.get("admin_username", "")
    from datetime import datetime as _dt
    row.activated_at = _dt.utcnow()
    row.backup_path = backup_path
    row.official_students_verified = len(officials)
    row.deleted_count = len(deleted_names)
    row.report = json.dumps(report, ensure_ascii=False)
    db.session.add(row)
    db.session.commit()
    _audit("subscription.activate", target=f"{uni}/{faculty}",
           details=json.dumps({"deleted": len(deleted_names),
                               "officials": len(officials)},
                              ensure_ascii=False))
    return jsonify({"success": True, "subscription": row.to_dict(),
                    "report": report,
                    "message": "تم تفعيل الاشتراك الرسمي للكلية وحذف "
                               "حساباتها التجريبية وفق البروتوكول."})

def _end_subscription_row(row, days, actor):
    """The full Comment 9 end-of-subscription flow for ONE faculty
    subscription row (shared by the per-faculty endpoint and the
    owner's per-university action, comment 10): freeze the faculty's
    official students, disable its faculty admins/advisors, disable the
    university connection when no other faculty stays subscribed, and
    move the row to 'retention'. Returns the end-evidence dict."""
    from datetime import datetime as _dt, timedelta as _td
    uni, faculty = row.university, row.faculty
    days = max(1, min(int(days or RETENTION_DEFAULT_DAYS), 3650))
    frozen = 0
    for prof in StudentProfile.query.filter_by(
            faculty=faculty, origin="platform").all():
        if not prof.account_frozen:
            prof.account_frozen = True
            frozen += 1
    disabled_ids = []
    for acc in AdminAccount.query.filter_by(faculty=faculty).all():
        if (acc.scope_type or "") in ("faculty", "advisor") and acc.is_active:
            acc.is_active = False
            disabled_ids.append(acc.id)
    others_active = FacultySubscription.query.filter_by(
        university=uni, status="active").filter(
        FacultySubscription.faculty != faculty).count()
    connection_disabled = False
    conn = PlatformConnection.query.filter_by(university=uni).first()
    if conn and not others_active and conn.is_active:
        conn.is_active = False
        connection_disabled = True
    row.status = "retention"
    row.is_active = False
    row.ended_by = actor
    row.ended_at = _dt.utcnow()
    row.retention_days = days
    row.retention_until = _dt.utcnow() + _td(days=days)
    row.frozen_count = frozen
    try:
        rep = json.loads(row.report or "{}")
    except Exception:
        rep = {}
    rep["end"] = {"frozen_students": frozen,
                  "disabled_admin_ids": disabled_ids,
                  "connection_disabled": connection_disabled,
                  "retention_days": days}
    row.report = json.dumps(rep, ensure_ascii=False)
    db.session.commit()
    _audit("subscription.end", target=f"{uni}/{faculty}",
           details=json.dumps(rep["end"], ensure_ascii=False))
    return rep["end"]

@bp.route("/admin/api/subscriptions/end", methods=["POST"])
@admin_required
def admin_subscription_end():
    """Comment 9: END a faculty's subscription (owner-level commercial
    act) — see _end_subscription_row for the flow."""
    if not _is_super_admin():
        return jsonify({"error": "إنهاء الاشتراك إجراء تجاري يتم من حساب "
                                 "مالك المنصة فقط"}), 403
    body = request.get_json() or {}
    uni = str(body.get("university") or "").strip()
    faculty = str(body.get("faculty") or "").strip()
    row = _subscription_row(uni, faculty)
    if not row or (row.status or "") != "active":
        return jsonify({"error": "لا يوجد اشتراك نشط لهذه الكلية"}), 400
    try:
        days = int(body.get("retention_days") or RETENTION_DEFAULT_DAYS)
    except (TypeError, ValueError):
        days = RETENTION_DEFAULT_DAYS
    _end_subscription_row(row, days, session.get("admin_username", ""))
    return jsonify({"success": True, "subscription": row.to_dict(),
                    "message": "انتهى الاشتراك: جُمّدت الحسابات الرسمية "
                               "وعُطّل الاتصال خلال فترة الاحتفاظ — لم "
                               "يُحذف أي حساب."})

@bp.route("/admin/api/subscriptions/reactivate", methods=["POST"])
@admin_required
def admin_subscription_reactivate():
    """Comment 9(7): renewal/reactivation inside the retention window
    restores everything exactly as it was — unfreeze the students,
    re-enable the accounts disabled at end, re-enable the connection."""
    if not _is_super_admin():
        return jsonify({"error": "إعادة تفعيل الاشتراك تتم من حساب مالك "
                                 "المنصة فقط"}), 403
    body = request.get_json() or {}
    uni = str(body.get("university") or "").strip()
    faculty = str(body.get("faculty") or "").strip()
    row = _subscription_row(uni, faculty)
    if not row or (row.status or "") != "retention":
        return jsonify({"error": "هذه الكلية ليست في فترة احتفاظ — لا "
                                 "يوجد ما يُعاد تفعيله"}), 400
    for prof in StudentProfile.query.filter_by(faculty=faculty).all():
        if prof.account_frozen:
            prof.account_frozen = False
    try:
        rep = json.loads(row.report or "{}")
    except Exception:
        rep = {}
    for aid in (rep.get("end") or {}).get("disabled_admin_ids", []):
        acc = AdminAccount.query.get(aid)
        if acc and not acc.is_active:
            acc.is_active = True
    conn = PlatformConnection.query.filter_by(university=uni).first()
    if conn and not conn.is_active:
        conn.is_active = True
    row.status = "active"
    row.is_active = True
    rep["reactivated_by"] = session.get("admin_username", "")
    row.report = json.dumps(rep, ensure_ascii=False)
    db.session.commit()
    _audit("subscription.reactivate", target=f"{uni}/{faculty}")
    return jsonify({"success": True, "subscription": row.to_dict(),
                    "message": "أُعيد تفعيل الاشتراك وفُكّ تجميد الحسابات "
                               "كما كانت تماماً."})

@bp.route("/admin/api/subscriptions/finalize", methods=["POST"])
@admin_required
def admin_subscription_finalize():
    """Comment 9(8): after the retention window elapses, the final purge
    of the faculty's official data — with comment 3's discipline:
    mandatory backup first, then deletion, then a stored report and an
    audit entry. The faculty then returns to «موجودة بلائحة»:
    regulation kept, self-registration reopened (status 'ended')."""
    if not _is_super_admin():
        return jsonify({"error": "الحذف النهائي يتم من حساب مالك المنصة "
                                 "فقط"}), 403
    body = request.get_json() or {}
    uni = str(body.get("university") or "").strip()
    faculty = str(body.get("faculty") or "").strip()
    row = _subscription_row(uni, faculty)
    if not row or (row.status or "") != "retention":
        return jsonify({"error": "هذه الكلية ليست في فترة احتفاظ"}), 400
    from datetime import datetime as _dt
    if row.retention_until and row.retention_until > _dt.utcnow():
        return jsonify({"error": "فترة الاحتفاظ لم تنتهِ بعد — الحذف "
                                 "النهائي متاح بعد "
                                 f"{str(row.retention_until)[:10]}"}), 400
    backup_path = _take_backup("pre-purge")
    if not backup_path:
        return jsonify({"error": "تعذّر أخذ النسخة الاحتياطية الإلزامية "
                                 "— أُوقف الحذف ولم يتغير أي شيء"}), 500
    purged = []
    for prof in StudentProfile.query.filter_by(
            faculty=faculty, origin="platform").all():
        user = User.query.get(prof.user_id)
        if user:
            purged.append(user.username)
            _delete_student_account(user)
    try:
        rep = json.loads(row.report or "{}")
    except Exception:
        rep = {}
    for aid in (rep.get("end") or {}).get("disabled_admin_ids", []):
        acc = AdminAccount.query.get(aid)
        if acc and not acc.is_active:
            acc.is_active = True
    row.status = "ended"
    row.purged_count = len(purged)
    row.purge_backup_path = backup_path
    row.purge_report = json.dumps(
        {"purged_usernames": purged, "purged_count": len(purged),
         "backup": backup_path}, ensure_ascii=False)
    db.session.commit()
    _audit("subscription.purge", target=f"{uni}/{faculty}",
           details=json.dumps({"purged": len(purged)},
                              ensure_ascii=False))
    return jsonify({"success": True, "subscription": row.to_dict(),
                    "message": "اكتمل الحذف النهائي بعد فترة الاحتفاظ — "
                               "عادت الكلية إلى حالة «موجودة بلائحة» "
                               "وتسجيلها الذاتي مفتوح من جديد."})

@bp.route("/admin/api/universities/<uslug>/end-subscriptions",
           methods=["POST"])
@admin_required
def admin_university_end_subscriptions(uslug):
    """Comment 10: the owner's per-university «إنهاء الاشتراك» action —
    runs the FULL Comment 9 flow for every ACTIVE faculty subscription
    of this university (freeze + disable + retention). The confirmation
    dialog lives in the owner page; this endpoint is owner-only."""
    if not _is_super_admin():
        return jsonify({"error": "إنهاء الاشتراك يتم من حساب مالك المنصة "
                                 "فقط"}), 403
    if not faculties.university(uslug):
        return jsonify({"error": "جامعة غير معروفة"}), 404
    body = request.get_json() or {}
    try:
        days = int(body.get("retention_days") or RETENTION_DEFAULT_DAYS)
    except (TypeError, ValueError):
        days = RETENTION_DEFAULT_DAYS
    ended = []
    for row in FacultySubscription.query.filter_by(
            university=uslug, status="active").all():
        _end_subscription_row(row, days,
                              session.get("admin_username", ""))
        ended.append(row.faculty)
    if not ended:
        return jsonify({"error": "لا توجد اشتراكات نشطة لهذه الجامعة "
                                 "لإنهائها"}), 400
    return jsonify({"success": True, "ended_faculties": ended,
                    "message": "أُنهيت اشتراكات الجامعة النشطة ودخلت "
                               "كلياتها فترة الاحتفاظ وفق قاعدة الإنهاء."})

@bp.route("/admin/api/universities/<uslug>/delete", methods=["POST"])
@admin_required
def admin_university_delete(uslug):
    """Comment 10: delete a university — its registry entry, its admin
    accounts, and ITS data only. BLOCKED while any of its faculty
    subscriptions is active, and while a retention window is still
    running (Comment 9 must finish first); allowed for never-activated
    and demo universities and after retention expiry. Discipline
    (Comment 3): mandatory automatic backup first, a written deletion
    report, and an audit entry. Faculty folders are ARCHIVED into the
    backup area, not shredded, and the report records where."""
    if not _is_super_admin():
        return jsonify({"error": "حذف الجامعة يتم من حساب مالك المنصة "
                                 "فقط"}), 403
    uni = faculties.university(uslug)
    if not uni:
        return jsonify({"error": "جامعة غير معروفة"}), 404
    from datetime import datetime as _dt
    subs = FacultySubscription.query.filter_by(university=uslug).all()
    for s in subs:
        if (s.status or "") == "active":
            return jsonify({"error": "لا يمكن حذف جامعة اشتراكها نشط — "
                                     "أنهِ الاشتراك أولاً وانتظر انقضاء "
                                     "فترة الاحتفاظ"}), 400
        if (s.status or "") == "retention" and s.retention_until \
                and s.retention_until > _dt.utcnow():
            return jsonify({"error": "لا يمكن حذف الجامعة وفترة احتفاظ "
                                     "اشتراكها ما زالت جارية — الحذف "
                                     "متاح بعد انقضائها"}), 400
    backup_path = _take_backup("pre-university-delete")
    if not backup_path:
        return jsonify({"error": "تعذّر أخذ النسخة الاحتياطية الإلزامية "
                                 "— أُوقف الحذف ولم يتغير أي شيء"}), 500
    fslugs = list(faculties.faculties_of_university(uslug))
    report = {"university": uslug, "university_name": uni.get("name_ar"),
              "faculties": fslugs, "backup": backup_path,
              "deleted_at": str(_dt.utcnow()),
              "deleted_by": session.get("admin_username", ""),
              "students_deleted": 0, "admin_accounts_deleted": 0,
              "archived_faculty_folders": []}
    # student accounts of this university's faculties (any origin)
    for prof in StudentProfile.query.filter(
            StudentProfile.faculty.in_(fslugs or [""])).all():
        user = User.query.get(prof.user_id)
        if user:
            report["students_deleted"] += 1
            _delete_student_account(user)
    # admin accounts: the university's own + its faculties' accounts
    for acc in AdminAccount.query.all():
        if ((acc.scope_type or "") == "university"
                and (acc.scope_id or "") == uslug) \
                or (acc.faculty or "") in fslugs:
            db.session.delete(acc)
            report["admin_accounts_deleted"] += 1
    db.session.commit()
    # the university's platform plumbing + faculty-scoped leftovers
    PlatformConnection.query.filter_by(university=uslug).delete(
        synchronize_session=False)
    SyncLog.query.filter_by(university=uslug).delete(
        synchronize_session=False)
    FacultySubscription.query.filter_by(university=uslug).delete(
        synchronize_session=False)
    DeletedAccountNotice.query.filter_by(university=uslug).delete(
        synchronize_session=False)
    LaunchNonce.query.filter_by(university=uslug).delete(
        synchronize_session=False)
    for model, col in ((AdminData, "faculty"), (UploadDraft, "faculty"),
                       (FacultyAttendanceRule, "faculty"),
                       (FacultyDate, "faculty"),
                       (CourseContent, "faculty"),
                       (UnmatchedQuestion, "faculty")):
        model.query.filter(getattr(model, col).in_(fslugs or [""])).delete(
            synchronize_session=False)
    for course in Course.query.filter(
            Course.faculty.in_(fslugs or [""])).all():
        CoursePrerequisite.query.filter_by(course_id=course.id).delete(
            synchronize_session=False)
        CoursePrerequisite.query.filter_by(prereq_id=course.id).delete(
            synchronize_session=False)
        db.session.delete(course)
    db.session.commit()
    # archive the faculty folders (recoverable), then drop the registry
    import shutil as _shutil
    stamp = _dt.utcnow().strftime("%Y%m%d-%H%M%S")
    archive_root = os.path.join(base_dir, "backups",
                                f"deleted-{uslug}-{stamp}")
    for fslug in fslugs:
        folder = _faculty_folder(fslug)
        if os.path.isdir(folder):
            os.makedirs(archive_root, exist_ok=True)
            _shutil.move(folder, os.path.join(archive_root, fslug))
            report["archived_faculty_folders"].append(
                os.path.join(archive_root, fslug))
    path = os.path.join(base_dir, "faculties", "universities.json")
    try:
        with open(path, encoding="utf-8") as f:
            reg = json.load(f)
    except Exception:
        reg = {}
    reg.pop(uslug, None)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=2)
    faculties.load()
    report_path = os.path.join(
        base_dir, "backups", f"deletion-report-{uslug}-{stamp}.json")
    os.makedirs(os.path.dirname(report_path), exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    report["report_file"] = report_path
    _audit("university.delete", target=uslug,
           details=json.dumps({"students": report["students_deleted"],
                               "admins": report["admin_accounts_deleted"],
                               "backup": os.path.basename(backup_path)},
                              ensure_ascii=False))
    return jsonify({"success": True, "report": report,
                    "message": "حُذفت الجامعة بسجلها وحسابات مسؤوليها "
                               "وبياناتها — النسخة الاحتياطية وتقرير "
                               "الحذف محفوظان."})

def _own_connection():
    """The signed-in university admin's connection row (created on demand).
    None for any other role."""
    if _admin_scope_type() != "university":
        return None
    uni = session.get("admin_scope_id", "")
    conn = PlatformConnection.query.filter_by(university=uni).first()
    if not conn:
        conn = PlatformConnection(university=uni)
        db.session.add(conn)
        db.session.commit()
    return conn

def _last_sync_entry(uni):
    row = (SyncLog.query.filter_by(university=uni)
           .order_by(SyncLog.id.desc()).first())
    return row.to_dict() if row else None

@bp.route("/admin/api/connection")
@admin_required
def admin_connection_get():
    if _is_super_admin():
        # Owner: registry-level view ONLY — which universities are
        # connected and when they last synced. No keys, no secrets, and
        # (as everywhere for the owner) no student data.
        out = []
        for u in faculties.universities():
            conn = PlatformConnection.query.filter_by(
                university=u["slug"]).first()
            out.append({
                "university": u["slug"], "name_ar": u["name_ar"],
                "connected": bool(conn and conn.is_active
                                  and conn.api_key_hash),
                "platform_name": (conn.platform_name or "") if conn else "",
                "platform_url": (conn.platform_url or "") if conn else "",
                "launch_configured": bool(conn and conn.launch_secret),
                "last_sync": _last_sync_entry(u["slug"])})
        return jsonify({"success": True, "scope": "owner", "registry": out})
    conn = _own_connection()
    if conn is None:
        return jsonify({"error": "إعدادات الاتصال متاحة لمسؤول الجامعة فقط"}), 403
    logs = (SyncLog.query.filter_by(university=conn.university)
            .order_by(SyncLog.id.desc()).limit(20).all())
    return jsonify({"success": True, "scope": "university",
                    "connection": conn.to_dict(),
                    "last_sync": _last_sync_entry(conn.university),
                    "sync_log": [r.to_dict() for r in logs]})

@bp.route("/admin/api/connection", methods=["POST"])
@admin_required
def admin_connection_save():
    conn = _own_connection()
    if conn is None:
        return jsonify({"error": "إعدادات الاتصال متاحة لمسؤول الجامعة فقط"}), 403
    body = request.get_json() or {}
    if "platform_name" in body:
        conn.platform_name = str(body.get("platform_name") or "").strip()[:120]
    if "platform_url" in body:
        url = str(body.get("platform_url") or "").strip()[:300]
        if url and not url.startswith(("http://", "https://")):
            return jsonify({"error": "رابط المنصة يجب أن يبدأ بـ http:// أو https://"}), 400
        conn.platform_url = url.rstrip("/")
    if "is_active" in body:
        conn.is_active = bool(body.get("is_active"))
    db.session.commit()
    _audit("connection.update", target=conn.university,
           details=f"url={conn.platform_url} active={conn.is_active}")
    return jsonify({"success": True, "connection": conn.to_dict()})

@bp.route("/admin/api/connection/generate-key", methods=["POST"])
@admin_required
def admin_connection_generate_key():
    """Generate (or rotate) the sync API key. The plaintext is returned
    EXACTLY ONCE — only its SHA-256 hash is stored."""
    conn = _own_connection()
    if conn is None:
        return jsonify({"error": "إعدادات الاتصال متاحة لمسؤول الجامعة فقط"}), 403
    import secrets as _secrets
    key = "pk_" + _secrets.token_urlsafe(32)
    conn.api_key_hash = _hash_api_key(key)
    conn.api_key_prefix = key[:10]
    db.session.commit()
    _audit("connection.key_generate", target=conn.university,
           details=f"prefix={conn.api_key_prefix}")
    return jsonify({"success": True, "api_key": key,
                    "connection": conn.to_dict(),
                    "note": "انسخ المفتاح الآن — لن يظهر مرة أخرى. ضعه في "
                            "إعدادات الاتصال داخل منصة الجامعة."})

@bp.route("/admin/api/connection/launch-secret", methods=["POST"])
@admin_required
def admin_connection_launch_secret():
    """Set the shared launch secret (or generate one when none is given).
    The secret itself is never returned by any endpoint after this call —
    the response only confirms it is configured. The same value must be
    entered in the platform's own connection settings."""
    conn = _own_connection()
    if conn is None:
        return jsonify({"error": "إعدادات الاتصال متاحة لمسؤول الجامعة فقط"}), 403
    body = request.get_json() or {}
    secret = str(body.get("secret") or "").strip()
    generated = False
    if not secret:
        import secrets as _secrets
        secret = _secrets.token_urlsafe(32)
        generated = True
    if len(secret) < 12:
        return jsonify({"error": "السر المشترك يجب ألا يقل عن 12 حرفاً"}), 400
    conn.launch_secret = secret
    db.session.commit()
    _audit("connection.launch_secret_set", target=conn.university,
           details=f"generated={generated}")
    out = {"success": True, "launch_configured": True,
           "connection": conn.to_dict()}
    if generated:
        # a GENERATED secret is shown once (like the key) so it can be
        # copied into the platform; a typed-in secret is never echoed.
        out["launch_secret"] = secret
        out["note"] = "انسخ السر الآن — لن يظهر مرة أخرى. ضعه في إعدادات الاتصال داخل منصة الجامعة."
    return jsonify(out)
