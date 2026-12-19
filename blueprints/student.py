# -*- coding: utf-8 -*-
"""Student pages/APIs — Blueprint extracted from app.py
(2026-12-11, split stage 3).
"""
import json

from flask import (Blueprint, jsonify, redirect, render_template, request,
                   session)
from werkzeug.security import check_password_hash, generate_password_hash

import agent_tools
import faculties
import route_lookup
from blueprints.auth import (_deliver_verification_email,
                             _issue_email_verification)
from curriculum import ALL_GRADES, PASSING_GRADES, SPECIALIZATIONS
from helpers import (IS_PRODUCTION, CATEGORY_ORDER, JOURNEY_TERM_WEEKS,
                     RECORD_OFFICIAL_MSG, SESSION_TYPE_LABELS, TERM_LABELS,
                     _attendance_rows, _audit, _build_student_report,
                     _course_category, _dedup, _grade_points,
                     _program_courses, _review_student_info, _sha256_hex,
                     _student_dates, delete_student_account_rows,
                     get_or_create_profile, mail_configured, next_term_for,
                     recalculate_progress, record_is_official, send_mail,
                     validate_email, validate_password, validate_username)
from models import (AttendanceRecord, Course, EmailChangeCode, Enrollment,
                    Notification, QuizGrade, ReviewRequest, StudentProfile,
                    User, WarningNotice, db)

bp = Blueprint("student", __name__)

def _course_allowed_for_profile(profile, course):
    """Item 18: after specialization choice, manual/CSV record entry may
    only use common courses or courses of that specialization."""
    if not course:
        return False
    if profile.faculty and course.faculty != profile.faculty:
        return False
    spec = (profile.specialization or "").strip()
    if not spec or spec == "undecided":
        return True
    programs = [x.strip() for x in (course.programs or "").split(",") if x.strip()]
    return not programs or spec in programs

@bp.route("/api/student/profile", methods=["GET", "PUT"])
def api_student_profile():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    if request.method == "PUT":
        data = request.get_json() or {}
        if "username" in data:
            # R2-4/12: username is part of «تعديل البيانات الأساسية» —
            # validated + unique server-side, applied only on حفظ.
            new_username = str(data["username"] or "").strip()
            err = validate_username(new_username)
            if err:
                return jsonify({"error": err}), 400
            user = User.query.get(session["user_id"])
            if user and new_username != user.username:
                if User.query.filter_by(username=new_username).first():
                    return jsonify({"error": "اسم المستخدم موجود مسبقاً"}), 400
                user.username = new_username
                session["username"] = new_username
        if "full_name" in data:
            profile.full_name = str(data["full_name"]).strip()[:120]
        if "student_id" in data:
            profile.student_id = str(data["student_id"]).strip()[:50]
        if "faculty" in data:
            fac = str(data["faculty"]).strip()
            if fac and not faculties.get(fac):
                return jsonify({"error": "كلية غير معروفة"}), 400
            # Item 8 (2026-12-11): faculty is chosen at registration and
            # is not re-picked inside the system. It may only be set once
            # for a legacy account that has none.
            if profile.faculty and fac != profile.faculty:
                return jsonify({"error": "الكلية مرتبطة بحسابك منذ "
                                         "التسجيل ولا يمكن تغييرها من "
                                         "داخل النظام"}), 400
            profile.faculty = fac
            session.pop("pending_question", None)
        if "specialization" in data:
            spec = str(data["specialization"]).strip()
            if spec not in SPECIALIZATIONS:
                return jsonify({"error": "تخصص غير معروف"}), 400
            profile.specialization = spec
        if "attendance_rate" in data:
            # Item 9: the percentage is computed from absence entries
            # only — it is never typed by the student.
            return jsonify({"error": "نسبة الحضور تُحسب تلقائياً من "
                                     "مرات الغياب ولا تُدخل يدوياً"}), 400
        if "current_term" in data:
            ct = str(data["current_term"] or "").strip().lower()
            if ct and ct not in TERM_LABELS:
                return jsonify({"error": "الفصل الحالي غير صحيح"}), 400
            profile.current_term = ct
        if "current_year" in data:
            try:
                cy = int(data["current_year"])
            except (TypeError, ValueError):
                return jsonify({"error": "السنة الدراسية غير صحيحة"}), 400
            if cy < 0 or cy > 6:
                return jsonify({"error": "السنة الدراسية يجب أن تكون بين 1 و6"}), 400
            profile.current_year = cy
        if "semesters_completed" in data:
            # R2-9: derived from the term-split record, never typed.
            return jsonify({"error": "عدد الفصول الدراسية المكتملة يُحسب "
                                     "تلقائياً من سجلك ولا يُدخل يدوياً"}), 400
        if "training_done" in data:
            profile.training_done = bool(data["training_done"])
        db.session.commit()
    return jsonify({"success": True, "profile": profile.to_dict()})

@bp.route("/api/student/change-password", methods=["POST"])
def api_student_change_password():
    """v16 note 12: students change their own password from the settings
    panel (current password required; global validation rules apply)."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    body = request.get_json() or {}
    current = str(body.get("current_password") or "")
    new = str(body.get("new_password") or "")
    confirm = body.get("confirm_password")
    if confirm is not None and str(confirm) != new:
        return jsonify({"error": "تأكيد كلمة المرور الجديدة غير مطابق"}), 400
    user = User.query.get(session["user_id"])
    if not user or not check_password_hash(user.password_hash, current):
        return jsonify({"error": "كلمة المرور الحالية غير صحيحة"}), 400
    err = validate_password(new)
    if err:
        return jsonify({"error": err}), 400
    user.password_hash = generate_password_hash(new)
    user.session_version = (user.session_version or 1) + 1
    db.session.commit()
    session["user_sv"] = user.session_version
    return jsonify({"success": True,
                    "message": "تم تغيير كلمة المرور بنجاح"})

@bp.route("/api/student/delete-account", methods=["POST"])
def api_student_delete_account():
    """Item 11: delete my account — password-confirmed, rows actually
    removed, session cleared. Official platform accounts belong to the
    university's records and are not self-deletable."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    body = request.get_json() or {}
    password = str(body.get("password") or "")
    user = User.query.get(session["user_id"])
    if not user:
        session.clear()
        return jsonify({"error": "الحساب غير موجود"}), 401
    if not check_password_hash(user.password_hash, password):
        return jsonify({"error": "كلمة المرور غير صحيحة — لم يُحذف الحساب"}), 400
    profile = get_or_create_profile(user.id)
    if (profile.origin or "") == "platform":
        return jsonify({"error": "هذا حساب رسمي من منصة الجامعة — حذفه "
                                 "يتم عن طريق إدارة الجامعة"}), 403
    delete_student_account_rows(user)
    session.clear()
    return jsonify({"success": True,
                    "message": "تم حذف حسابك وبياناتك نهائياً"})

EMAIL_CHANGE_CODE_TTL_MINUTES = 10
EMAIL_CHANGE_CODE_MAX_ATTEMPTS = 5
EMAIL_CHANGE_CODE_COOLDOWN_SECONDS = 60


def _email_change_target(uid, body):
    """(profile, new_email, error_response) shared validation."""
    new_email = str(body.get("email") or "").strip().lower()
    if not new_email or validate_email(new_email):
        return None, "", (jsonify(
            {"error": validate_email(new_email)
             or "اكتب البريد الإلكتروني الجديد"}), 400)
    profile = get_or_create_profile(uid)
    if new_email == (profile.email or ""):
        return None, "", (jsonify(
            {"error": "هذا هو بريدك الحالي بالفعل"}), 400)
    other = StudentProfile.query.filter_by(email=new_email).first()
    if other and other.user_id != uid:
        return None, "", (jsonify(
            {"error": "هذا البريد مسجل بحساب آخر"}), 400)
    return profile, new_email, None


@bp.route("/api/student/change-email/send-code", methods=["POST"])
@bp.route("/api/student/change-email", methods=["POST"])
def api_student_change_email_send_code():
    """R2-4 (2026-12-12): email change is confirmed with a 6-digit code
    sent to the NEW address (replacing the old verification-link UI
    flow). The old email stays live until the code is confirmed."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    import secrets as _secrets
    from datetime import datetime, timedelta
    uid = session["user_id"]
    profile, new_email, err = _email_change_target(
        uid, request.get_json() or {})
    if err:
        return err
    last = EmailChangeCode.query.filter_by(user_id=uid).order_by(
        EmailChangeCode.id.desc()).first()
    if last and (datetime.utcnow() - last.created_at).total_seconds() \
            < EMAIL_CHANGE_CODE_COOLDOWN_SECONDS:
        return jsonify({"error": "انتظر دقيقة قبل طلب كود جديد"}), 429
    code = f"{_secrets.randbelow(1000000):06d}"
    EmailChangeCode.query.filter_by(user_id=uid, used_at=None).update(
        {"used_at": datetime.utcnow()})
    db.session.add(EmailChangeCode(
        user_id=uid, new_email=new_email, code_hash=_sha256_hex(code),
        expires_at=datetime.utcnow()
        + timedelta(minutes=EMAIL_CHANGE_CODE_TTL_MINUTES)))
    db.session.commit()
    text = (f"كود تأكيد تغيير بريدك الإلكتروني في المرشد الأكاديمي "
            f"الذكي هو:\n\n{code}\n\n"
            f"الكود صالح لمدة {EMAIL_CHANGE_CODE_TTL_MINUTES} دقائق. "
            "إن لم تطلب تغيير البريد، تجاهل هذه الرسالة.")
    if mail_configured():
        try:
            send_mail(new_email,
                      "كود تأكيد تغيير البريد — المرشد الأكاديمي الذكي",
                      text)
            return jsonify({"success": True, "message":
                            "أرسلنا كود التأكيد إلى البريد الجديد — "
                            "اكتبه في خانة الكود لإتمام التغيير."})
        except Exception as e:
            print(f"[email-change] SMTP send failed: {e}", flush=True)
            return jsonify({"error": "تعذّر إرسال الكود الآن — حاول "
                                     "مرة أخرى بعد قليل"}), 502
    if not IS_PRODUCTION:
        return jsonify({"success": True, "dev_code": code, "message":
                        "وضع التطوير: الكود ظاهر هنا للتجربة المحلية فقط."})
    return jsonify({"error": "إرسال بريد التأكيد غير مفعّل في هذا "
                             "التشغيل — لم يتغير بريدك."}), 503


@bp.route("/api/student/change-email/confirm", methods=["POST"])
def api_student_change_email_confirm():
    """Confirm the code: proves ownership of the new address, then the
    change applies (uniqueness re-checked at apply time)."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    from datetime import datetime
    uid = session["user_id"]
    body = request.get_json() or {}
    profile, new_email, err = _email_change_target(uid, body)
    if err:
        return err
    code = str(body.get("code") or "").strip()
    if not code:
        return jsonify({"error": "اكتب كود التأكيد الذي وصلك على "
                                 "البريد الجديد"}), 400
    row = EmailChangeCode.query.filter_by(
        user_id=uid, new_email=new_email, used_at=None).order_by(
        EmailChangeCode.id.desc()).first()
    if not row:
        return jsonify({"error": "اطلب كود التأكيد أولاً من زر "
                                 "إرسال الكود"}), 400
    if row.expires_at < datetime.utcnow():
        return jsonify({"error": "انتهت صلاحية الكود — اطلب كوداً "
                                 "جديداً"}), 400
    if row.attempts >= EMAIL_CHANGE_CODE_MAX_ATTEMPTS:
        return jsonify({"error": "محاولات كثيرة خاطئة — اطلب كوداً "
                                 "جديداً"}), 400
    if _sha256_hex(code) != row.code_hash:
        row.attempts += 1
        db.session.commit()
        return jsonify({"error": "الكود غير صحيح — تأكد منه وحاول "
                                 "مرة أخرى"}), 400
    row.used_at = datetime.utcnow()
    profile.email = new_email
    profile.email_verified = True
    db.session.commit()
    _audit("student.email_changed", target=new_email,
           details="email change confirmed by code sent to new address")
    return jsonify({"success": True, "email": new_email, "message":
                    "تم تغيير بريدك الإلكتروني وتأكيده بنجاح"})


@bp.route("/api/student/transcript")
def api_student_transcript():
    """v19 (comment 8): the student's record grouped BY TERM — each term
    with its courses and its term GPA; cumulative GPA and total passed
    hours at the top. The record page shows this behind a collapsed
    «عرض السجل بالترمات» toggle; the default view is unchanged."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    uid = session["user_id"]
    rows = (Enrollment.query.filter_by(user_id=uid)
            .order_by(Enrollment.created_at, Enrollment.id).all())
    groups = {}
    order = []
    for e in rows:
        term = (e.term or "").strip() or "ترم غير محدد"
        if term not in groups:
            groups[term] = []
            order.append(term)
        groups[term].append(e)
    terms = []
    tot_pts = tot_graded_hours = tot_passed_hours = 0.0
    for term in order:
        es = groups[term]
        pts = hrs = passed_hrs = 0.0
        for e in es:
            if e.status in ("passed", "failed") and e.course:
                pts += (e.points or 0.0) * e.course.credit_hours
                hrs += e.course.credit_hours
                if e.status == "passed":
                    passed_hrs += e.course.credit_hours
        tot_pts += pts
        tot_graded_hours += hrs
        tot_passed_hours += passed_hrs
        terms.append({
            "term": term,
            "courses": [e.to_dict() for e in es],
            "term_gpa": round(pts / hrs, 2) if hrs else None,
            "term_hours": int(hrs),
            "passed_hours": int(passed_hrs)})
    return jsonify({
        "success": True, "terms": terms,
        "cumulative_gpa": (round(tot_pts / tot_graded_hours, 2)
                           if tot_graded_hours else 0.0),
        "total_hours": int(tot_passed_hours),
        "official": _record_official_for(
            get_or_create_profile(uid))})

@bp.route("/api/student/plan/validate", methods=["POST"])
def api_student_plan_validate():
    """v16 note 7: server-side check for the student's EDITED next-term
    plan — every chosen course must be open for him (prerequisites passed,
    not already passed) and the totals must respect his hour/course caps.
    The plan tab uses this so the cap block is enforced by the server
    rules, not only by the page."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    body = request.get_json() or {}
    nt = next_term_for(profile, want_summer=bool(body.get("want_summer")))
    # item 13: derived from the current term; the legacy semester field is
    # only a fallback for accounts that never recorded a current term.
    semester_type = nt["next_term"] or str(body.get("semester") or "fall")
    if semester_type not in ("fall", "spring", "summer"):
        semester_type = "fall"
    codes = [str(c or "").strip().upper()
             for c in (body.get("course_codes") or [])]
    plan = agent_tools.plan_next_semester(db, Course, Enrollment, profile,
                                          semester_type)
    eligible = {c["code"]: c for c in plan["courses"]}
    eligible.update({c["code"]: c for c in plan["alternatives"]})
    blockers = []
    total_hours = 0
    seen = set()
    for code in codes:
        if code in seen:
            blockers.append(f"المقرر {code} مكرر في الخطة")
            continue
        seen.add(code)
        c = eligible.get(code)
        if not c:
            blockers.append(f"المقرر {code} غير متاح لك في الفصل القادم "
                            f"(متطلبات سابقة غير مستوفاة أو سبق اجتيازه)")
            continue
        total_hours += c["credit_hours"]
    if total_hours > plan["max_hours_allowed"]:
        blockers.append(f"إجمالي الساعات ({total_hours}) يتجاوز الحد الأقصى "
                        f"المسموح لك ({plan['max_hours_allowed']} ساعة)")
    if len(seen) > plan["max_courses_allowed"]:
        blockers.append(f"عدد المقررات ({len(seen)}) يتجاوز الحد الأقصى "
                        f"({plan['max_courses_allowed']} مقررات)")
    return jsonify({"success": True, "ok": not blockers,
                    "blockers": blockers, "total_hours": total_hours,
                    "max_hours_allowed": plan["max_hours_allowed"],
                    "max_courses_allowed": plan["max_courses_allowed"]})

@bp.route("/api/student/grades", methods=["GET", "POST"])
def api_student_grades():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    uid = session["user_id"]
    if request.method == "GET":
        rows = Enrollment.query.filter_by(user_id=uid).all()
        prof = get_or_create_profile(uid)
        return jsonify({"success": True,
                        "grades": [e.to_dict() for e in rows],
                        "official": _record_official_for(prof),
                        "profile": prof.to_dict()})

    if record_is_official() or _record_official_for(
            get_or_create_profile(session["user_id"])):
        return jsonify({"error": RECORD_OFFICIAL_MSG}), 403
    data        = request.get_json() or {}
    course_code = str(data.get("course_code", "")).strip().upper()
    grade       = str(data.get("grade", "")).strip().upper()
    term        = str(data.get("term", "")).strip()[:50]
    if grade not in ALL_GRADES:
        return jsonify({"error": f"تقدير غير معروف: {grade}. المسموح: {', '.join(sorted(ALL_GRADES))}"}), 400
    profile0 = get_or_create_profile(uid)
    course = Course.query.filter_by(code=course_code,
                                    faculty=profile0.faculty).first()
    if not _course_allowed_for_profile(profile0, course):
        return jsonify({"error": f"مقرر غير موجود: {course_code}"}), 404

    if grade in PASSING_GRADES:
        status = "passed"
    elif grade in ("W", "I"):
        status = "withdrawn" if grade == "W" else "in_progress"
    else:
        status = "failed"
    points = _grade_points(course.faculty).get(grade, 0.0)

    row = Enrollment.query.filter_by(user_id=uid, course_id=course.id).first()
    if row and grade in PASSING_GRADES:
        points = min(points, faculties.academic_rules(course.faculty)["retake_max_points"])  # retake cap of his faculty
    if row:
        row.grade, row.points, row.status = grade, points, status
        if term:
            row.term = term
    else:
        row = Enrollment(user_id=uid, course_id=course.id, grade=grade,
                         points=points, status=status, term=term)
        db.session.add(row)
    db.session.commit()
    profile = recalculate_progress(uid)
    return jsonify({"success": True, "grade": row.to_dict(), "profile": profile.to_dict()})

@bp.route("/api/student/grades/<int:grade_id>", methods=["DELETE"])
def api_delete_grade(grade_id):
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    if record_is_official() or _record_official_for(
            get_or_create_profile(session["user_id"])):
        return jsonify({"error": RECORD_OFFICIAL_MSG}), 403
    row = Enrollment.query.filter_by(id=grade_id, user_id=session["user_id"]).first_or_404()
    db.session.delete(row)
    db.session.commit()
    profile = recalculate_progress(session["user_id"])
    return jsonify({"success": True, "profile": profile.to_dict()})

@bp.route("/api/student/dashboard")
def api_student_dashboard():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    progress = agent_tools.get_student_progress(db, Enrollment, profile)
    eligibility = agent_tools.check_graduation_eligibility(db, Enrollment, profile)

    passed_codes = {c["code"] for c in progress["passed_courses"]}
    cats = {label: {"category": label, "total_hours": 0, "passed_hours": 0,
                    "total_courses": 0, "passed_courses": 0, "missing": []}
            for label in CATEGORY_ORDER}
    for c in _program_courses(profile):
        cat = cats[_course_category(c)]
        cat["total_hours"] += c.credit_hours
        cat["total_courses"] += 1
        if c.code in passed_codes:
            cat["passed_hours"] += c.credit_hours
            cat["passed_courses"] += 1
        else:
            missing_prereqs = _dedup([p.prereq.code for p in c.prerequisites
                               if p.prereq.code not in passed_codes])
            cat["missing"].append({
                "code": c.code, "name": c.name, "credit_hours": c.credit_hours,
                "level": c.level, "semester": c.semester,
                "is_elective": c.is_elective,
                "available": not missing_prereqs,
                "missing_prerequisites": missing_prereqs,
            })
    categories = [cats[label] for label in CATEGORY_ORDER if cats[label]["total_courses"]]
    categories += [v for k, v in cats.items() if k not in CATEGORY_ORDER and v["total_courses"]]

    hours = progress["credit_hours_completed"]
    return jsonify({"success": True,
                    "progress": progress,
                    "eligibility": eligibility,
                    "categories": categories,
                    "warnings": agent_tools.early_warnings(db, Course, Enrollment, profile),
                    "percent_complete": round(100.0 * hours / profile.total_hours, 1) if profile.total_hours else 0})

@bp.route("/api/student/graduation-plan")
def api_student_graduation_plan():
    """Full semester-by-semester plan until 138h (see agent_tools.plan_graduation)."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    start = request.args.get("start")
    if start not in ("fall", "spring"):
        nt = next_term_for(profile)
        start = nt["next_term"] if nt["next_term"] in ("fall", "spring") else "fall"
    include_summer = request.args.get("summer", "1") != "0"
    plan = agent_tools.plan_graduation(db, Course, Enrollment, profile,
                                       start_semester=start,
                                       include_summer=include_summer)
    return jsonify({"success": True, "plan": plan,
                    "student_name": profile.full_name or "",
                    "student_id": profile.student_id or "",
                    "specialization": SPECIALIZATIONS.get(profile.specialization, profile.specialization)})

@bp.route("/api/student/import-csv", methods=["POST"])
def api_student_import_csv():
    """Import a transcript CSV (course_code,grade[,term]) — the file-based
    version of the platform integration: same validation as manual entry."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    if record_is_official() or _record_official_for(
            get_or_create_profile(session["user_id"])):
        return jsonify({"error": RECORD_OFFICIAL_MSG}), 403
    uid = session["user_id"]
    raw = ""
    if request.files.get("file"):
        raw = request.files["file"].read().decode("utf-8-sig", errors="replace")
    elif request.get_data():
        raw = request.get_data().decode("utf-8-sig", errors="replace")
    if not raw.strip():
        return jsonify({"error": "ابعت ملف CSV فيه الأعمدة: course_code, grade"}), 400
    import csv, io
    profile0 = get_or_create_profile(uid)
    imported, errors = 0, []
    for i, row in enumerate(csv.DictReader(io.StringIO(raw)), start=2):
        code = str(row.get("course_code") or "").strip().upper()
        grade = str(row.get("grade") or "").strip().upper()
        term = str(row.get("term") or "").strip()[:50]
        if not code and not grade:
            continue
        if grade not in ALL_GRADES:
            errors.append(f"سطر {i}: تقدير غير معروف {grade}")
            continue
        course = Course.query.filter_by(code=code,
                                        faculty=profile0.faculty).first()
        if not _course_allowed_for_profile(profile0, course):
            errors.append(f"سطر {i}: مقرر غير موجود {code}")
            continue
        if grade in PASSING_GRADES:
            status = "passed"
        elif grade in ("W", "I"):
            status = "withdrawn" if grade == "W" else "in_progress"
        else:
            status = "failed"
        points = _grade_points(course.faculty).get(grade, 0.0)
        existing = Enrollment.query.filter_by(user_id=uid, course_id=course.id).first()
        if existing and grade in PASSING_GRADES:
            points = min(points, faculties.academic_rules(course.faculty)["retake_max_points"])
        if existing:
            existing.grade, existing.points, existing.status = grade, points, status
            if term:
                existing.term = term
        else:
            db.session.add(Enrollment(user_id=uid, course_id=course.id, grade=grade,
                                      points=points, status=status, term=term))
        imported += 1
    db.session.commit()
    profile = recalculate_progress(uid)
    return jsonify({"success": True, "imported": imported, "errors": errors,
                    "profile": profile.to_dict()})

@bp.route("/api/student/whatif")
def api_student_whatif_preload():
    """Item 12: the simulator preloads the student's current-term
    registered courses — he only chooses expected grades."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    rows = (Enrollment.query.filter_by(user_id=profile.user_id,
                                       status="in_progress").all())
    courses = [{"course_code": e.course.code, "course_name": e.course.name,
                "credit_hours": e.course.credit_hours}
               for e in rows if e.course]
    courses.sort(key=lambda c: c["course_code"])
    return jsonify({"success": True, "courses": courses,
                    "current_term": profile.current_term or "",
                    "current_term_label": TERM_LABELS.get(
                        profile.current_term or "", "")})

@bp.route("/api/student/whatif", methods=["POST"])
def api_student_whatif():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    data = request.get_json() or {}
    planned = data.get("planned_grades") or []
    if not isinstance(planned, list) or not planned:
        return jsonify({"error": "أضف مقرراً وتقديراً واحداً على الأقل"}), 400
    if len(planned) > 20:
        return jsonify({"error": "الحد الأقصى 20 مقرراً في المحاكاة"}), 400
    # v19 comment 7: every simulated course must be one of the student's
    # CURRENT-TERM registered courses — anything else is refused.
    current_codes = {e.course.code for e in Enrollment.query.filter_by(
        user_id=profile.user_id, status="in_progress").all() if e.course}
    if not current_codes:
        return jsonify({"error": "لا توجد مواد مسجلة في الترم الحالي — "
                                 "المحاكاة تعمل على مواد الترم الجاري "
                                 "فقط"}), 400
    for item in planned:
        code = str(item.get("course_code") or "").strip().upper()
        if code not in current_codes:
            return jsonify({"error": f"المادة {code} ليست من مواد ترمك "
                                     "الحالي المسجلة — المحاكاة على مواد "
                                     "الترم الجاري فقط"}), 400
    result = agent_tools.simulate_gpa(db, Course, Enrollment, profile, planned)
    if "error" in result:
        return jsonify(result), 400
    return jsonify({"success": True, **result})

@bp.route("/api/student/plan")
def api_student_plan():
    """Item 13: next-term plan — the term is derived from the student's
    recorded current term (summer offered only after spring); the student
    does not choose the term type."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    nt = next_term_for(profile,
                       want_summer=request.args.get("summer") == "1")
    semester_type = nt["next_term"]
    if not semester_type:
        legacy = request.args.get("semester", "")
        if legacy in ("fall", "spring", "summer") and \
                (profile.origin or "") == "platform":
            semester_type = legacy
        else:
            return jsonify({"success": True, "plan": None,
                            "needs_current_term": True, "next_term": nt,
                            "message": "حدد الفصل الدراسي الحالي أولاً "
                                       "من سجلك الأكاديمي ليحدد النظام "
                                       "فصل الخطة القادم."})
    plan = agent_tools.plan_next_semester(db, Course, Enrollment, profile, semester_type)
    plan["next_term_label"] = TERM_LABELS.get(semester_type, "")
    plan["current_term_label"] = nt["current_term_label"]
    return jsonify({"success": True, "plan": plan, "next_term": nt,
                    "needs_current_term": False,
                    "student_name": profile.full_name or "",
                    "student_id": profile.student_id or "",
                    "specialization": SPECIALIZATIONS.get(profile.specialization, profile.specialization)})

@bp.route("/api/student/report")
def api_student_report():
    """Registration-ready list + student report (JSON) — see _build_student_report."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    if not (profile.current_term or "") and (profile.origin or "") != "platform":
        return jsonify({"success": True, "report": None,
                        "needs_current_term": True,
                        "message": "حدد الفصل الدراسي الحالي أولاً من سجلك الأكاديمي ليُبنى التقرير على الفصل الصحيح."})
    report = _build_student_report(profile, _report_semester(profile))
    return jsonify({"success": True, "report": report,
                    "needs_current_term": False})

@bp.route("/student/report")
def student_report_page():
    """Printable report page (A4, RTL) — browser print saves it as PDF."""
    if "user_id" not in session:
        return redirect("/")
    profile = get_or_create_profile(session["user_id"])
    if not (profile.current_term or "") and (profile.origin or "") != "platform":
        return ("حدد الفصل الدراسي الحالي أولاً من سجلك الأكاديمي "
                "ليُبنى التقرير على الفصل الصحيح."), 400
    report = _build_student_report(profile, _report_semester(profile))
    from datetime import date
    return render_template("report.html", report=report, today=date.today().isoformat())

@bp.route("/api/student/specialization")
def api_student_specialization():
    """Specialization recommendation — deterministic scoring from the
    student's graded courses (see agent_tools.recommend_specialization)."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    result = agent_tools.recommend_specialization(db, Course, Enrollment, profile)
    return jsonify({"success": True, **result})

@bp.route("/api/student/review-request", methods=["GET", "POST"])
def api_student_review_request():
    """Student asks a human advisor to review their case. The request stores a
    snapshot (GPA, hours, current early warnings) so the advisor sees the
    case ready-made. One pending request per student: a second submit
    returns the existing pending one instead of duplicating it."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    uid = session["user_id"]
    if request.method == "GET":
        latest = (ReviewRequest.query.filter_by(user_id=uid)
                  .order_by(ReviewRequest.id.desc()).first())
        return jsonify({"success": True,
                        "request": latest.to_dict(_review_student_info(uid)) if latest else None})
    data = request.get_json() or {}
    note = str(data.get("note") or "").strip()[:1000]
    existing = (ReviewRequest.query.filter_by(user_id=uid, status="pending")
                .order_by(ReviewRequest.id.desc()).first())
    if existing:
        return jsonify({"success": True, "duplicate": True,
                        "message": "عندك طلب مراجعة لسه مفتوح — المرشد هيشوفه، وهنبعتلك لما يخلص",
                        "request": existing.to_dict(_review_student_info(uid))})
    profile = get_or_create_profile(uid)
    progress = agent_tools.get_student_progress(db, Enrollment, profile)
    warnings = agent_tools.early_warnings(db, Course, Enrollment, profile)
    rr = ReviewRequest(user_id=uid, note=note,
                       gpa=progress["gpa"],
                       hours=progress["credit_hours_completed"],
                       warnings_json=json.dumps(warnings, ensure_ascii=False),
                       status="pending")
    db.session.add(rr)
    db.session.commit()
    return jsonify({"success": True, "duplicate": False,
                    "message": "اتسجل طلبك — المرشد البشري هيشوف حالتك والتنبيهات بتاعتك",
                    "request": rr.to_dict(_review_student_info(uid))})

@bp.route("/api/student/prereq-map")
def api_student_prereq_map():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    enrollments = agent_tools._user_enrollments(db, Enrollment, profile.user_id)
    status_by_code = {}
    for e in enrollments:
        if e.course:
            status_by_code[e.course.code] = e.status
    passed_codes = {c for c, s in status_by_code.items() if s == "passed"}

    courses = _program_courses(profile)
    program_codes = {c.code for c in courses}
    nodes = []
    for c in courses:
        st = status_by_code.get(c.code)
        missing = _dedup([p.prereq.code for p in c.prerequisites
                   if p.prereq.code not in passed_codes])
        if st in ("passed", "failed", "in_progress"):
            status = st
        elif missing:
            status = "blocked"
        else:
            status = "available"
        unlocks = [o.code for o in courses
                   if any(p.prereq_id == c.id for p in o.prerequisites)]
        nodes.append({"code": c.code, "name": c.name,
                      "credit_hours": c.credit_hours, "level": c.level,
                      "semester": c.semester, "is_elective": c.is_elective,
                      "status": status, "grade": next(
                          (e.grade for e in enrollments if e.course_id == c.id), None),
                      "prerequisites": _dedup([p.prereq.code for p in c.prerequisites]),
                      "missing_prerequisites": missing,
                      "unlocks": sorted(unlocks)})
    edges = [[p, c["code"]] for c in nodes for p in c["prerequisites"]
             if p in program_codes]
    return jsonify({"success": True, "nodes": nodes, "edges": edges,
                    "specialization": SPECIALIZATIONS.get(profile.specialization, profile.specialization)})

@bp.route("/api/student/quiz-grades")
def api_student_quiz_grades():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    rows = (QuizGrade.query.filter_by(user_id=session["user_id"])
            .order_by(QuizGrade.id.desc()).all())
    return jsonify({"success": True, "quiz_grades": [r.to_dict() for r in rows]})

@bp.route("/api/student/warnings")
def api_student_warnings():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    rows = (WarningNotice.query.filter_by(user_id=session["user_id"])
            .order_by(WarningNotice.id.desc()).all())
    return jsonify({"success": True, "warnings": [r.to_dict() for r in rows]})

@bp.route("/api/student/warnings/<int:notice_id>/acknowledge", methods=["POST"])
def api_student_warning_ack(notice_id):
    """The student signs the notice (typed full name = signature) and
    submits it back — the print/sign/submit flow of note 35."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    from datetime import datetime
    row = WarningNotice.query.filter_by(
        id=notice_id, user_id=session["user_id"]).first_or_404()
    name = str((request.get_json() or {}).get("signature_name") or "").strip()
    if len(name) < 5:
        return jsonify({"error": "اكتب اسمك الكامل للتوقيع على الإنذار"}), 400
    row.status = "acknowledged"
    row.ack_name = name[:120]
    row.ack_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"success": True, "warning": row.to_dict()})

@bp.route("/student/warning/<int:notice_id>")
def student_warning_print(notice_id):
    """Printable warning notice (student prints, signs on paper too if the
    faculty asks, and acknowledges in his account)."""
    if "user_id" not in session:
        return redirect("/")
    row = WarningNotice.query.filter_by(
        id=notice_id, user_id=session["user_id"]).first_or_404()
    profile = get_or_create_profile(session["user_id"])
    return render_template("warning_print.html", notice=row.to_dict(),
                           student=profile.to_dict())

@bp.route("/api/student/attendance")
def api_student_attendance():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    return jsonify({"success": True,
                    "attendance": _attendance_rows(session["user_id"]),
                    "official": _record_official_for(profile),
                    "origin": profile.origin or ""})

@bp.route("/api/student/attendance", methods=["POST"])
def api_student_attendance_entry():
    """Trial-mode self-entry (note 34): allowed only while the record is
    NOT official, and stored labeled 'trial' (unverified) so nobody —
    including the advisor — mistakes it for platform data."""
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    if record_is_official() or _record_official_for(
            get_or_create_profile(session["user_id"])):
        return jsonify({"error": "بيانات الحضور في هذا التشغيل رسمية وتُستلم من منصة الجامعة — لا يمكن إدخالها يدوياً"}), 403
    body = request.get_json() or {}
    code = str(body.get("course_code") or "").strip().upper()
    stype = str(body.get("session_type") or "lecture").strip().lower()
    if stype not in SESSION_TYPE_LABELS:
        return jsonify({"error": "نوع الجلسة غير صحيح (محاضرات أو سكاشن)"}), 400
    try:
        held = int(body.get("sessions_held") or 0)
        att = int(body.get("sessions_attended") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "أرقام الجلسات غير صحيحة"}), 400
    profile = get_or_create_profile(session["user_id"])
    cur = route_lookup._load(profile.faculty or "")
    if not cur or code not in cur["by_code"]:
        return jsonify({"error": f"مقرر غير موجود: {code}"}), 400
    if held < 0 or att < 0 or att > held or held > 200:
        return jsonify({"error": "عدد الحضور لا يمكن أن يتجاوز عدد الجلسات المنعقدة"}), 400
    row = AttendanceRecord.query.filter_by(
        user_id=session["user_id"], course_code=code,
        session_type=stype).first()
    if not row:
        row = AttendanceRecord(user_id=session["user_id"], course_code=code,
                               session_type=stype)
        db.session.add(row)
    row.sessions_held, row.sessions_attended = held, att
    row.source = "trial"
    db.session.commit()
    return jsonify({"success": True, "attendance": _attendance_rows(session["user_id"])})

def _report_semester(profile):
    nt = next_term_for(profile)
    return nt["next_term"] or "fall"

def _is_trial_student(profile):
    return bool(profile) and (profile.origin or "") == "self"

def _record_official_for(profile):
    """Per-student officialness: the global contracted mode (v18) OR this
    student's own account came from the platform (v19 subscriptions)."""
    return record_is_official() or bool(
        profile and (profile.origin or "") == "platform")

def _journey_guard():
    """(profile, error) — the journey exists only for trial accounts."""
    if "user_id" not in session:
        return None, (jsonify({"error": "غير مصرح لك"}), 401)
    profile = get_or_create_profile(session["user_id"])
    if not _is_trial_student(profile):
        return None, (jsonify({
            "error": "رحلة إدخال السجل خاصة بالحسابات التجريبية — سجل "
                     "الحسابات الرسمية يصل من منصة الجامعة ولا يُدخل "
                     "يدوياً"}), 403)
    if not profile.faculty:
        return None, (jsonify({
            "error": "اختر كليتك أولاً من إعدادات الحساب"}), 400)
    return profile, None

def _journey_state(profile):
    uid = profile.user_id
    rows = Enrollment.query.filter_by(user_id=uid).all()
    by_status = {"passed": [], "failed": [], "in_progress": []}
    for e in rows:
        if e.status in by_status:
            by_status[e.status].append(e.to_dict())
    passed_codes = {e["course_code"] for e in by_status["passed"]}
    enrolled_codes = {e["course_code"] for e in
                      by_status["passed"] + by_status["failed"]
                      + by_status["in_progress"]}
    courses = Course.query.filter_by(faculty=profile.faculty).all()
    spec = profile.specialization or "undecided"
    if spec != "undecided":
        # item 18: once a specialization is chosen, other
        # specializations' courses disappear from record entry too.
        courses = [c for c in courses if spec in c.programs.split(",")]
    pick_completed, pick_current = [], []
    for c in courses:
        prereqs = _dedup([p.prereq.code for p in c.prerequisites if p.prereq])
        missing = [p for p in prereqs if p not in passed_codes]
        entry = {"code": c.code, "name": c.name,
                 "credit_hours": c.credit_hours, "level": c.level,
                 "semester": c.semester, "is_elective": bool(c.is_elective),
                 "prerequisites": prereqs, "missing_prerequisites": missing,
                 "eligible": not missing}
        if c.code not in enrolled_codes:
            pick_completed.append(entry)
            pick_current.append(entry)
        elif c.code in {e["course_code"] for e in by_status["failed"]}:
            # failed and not yet retaken: a retake is a current-term pick
            pick_current.append(entry)
    # item 6: completed history grouped by term (year + fall/spring/summer)
    term_groups = {}
    for e in by_status["passed"] + by_status["failed"]:
        key = (e.get("term_year") or 0, e.get("term_type") or "")
        term_groups.setdefault(key, []).append(e)
    _tord = {"fall": 0, "spring": 1, "summer": 2, "": 3}
    terms = [{"term_year": y, "term_type": t,
              "term_label": (f"السنة {y} — {TERM_LABELS[t]}" if y and t in TERM_LABELS
                             else (TERM_LABELS.get(t) or "فصول سابقة")),
              "courses": sorted(cs, key=lambda e: e["course_code"] or "")}
             for (y, t), cs in sorted(term_groups.items(),
                                      key=lambda kv: (kv[0][0], _tord.get(kv[0][1], 3)))]
    return {"profile": profile.to_dict(), "current_year": profile.current_year or 0,
            "profile_current_term": profile.current_term or "",
            "terms": terms,
            "completed": by_status["passed"],
            "failed_not_retaken": by_status["failed"],
            "current_term_courses": by_status["in_progress"],
            "current_term": by_status["in_progress"],
            "pickable_completed": pick_completed,
            "pickable_current": pick_current,
            "term_started_at": str(profile.term_started_at)
            if profile.term_started_at else ""}

@bp.route("/api/student/journey")
def api_journey_state():
    profile, err = _journey_guard()
    if err:
        return err
    return jsonify({"success": True, "journey": _journey_state(profile)})

@bp.route("/api/student/journey/basics", methods=["POST"])
def api_journey_basics():
    profile, err = _journey_guard()
    if err:
        return err
    body = request.get_json() or {}
    if "full_name" in body:
        name = str(body["full_name"] or "").strip()
        if name:
            profile.full_name = name[:120]
    if "current_year" in body:
        try:
            year = int(body["current_year"])
        except (TypeError, ValueError):
            return jsonify({"error": "السنة الدراسية غير صحيحة"}), 400
        if year < 1 or year > 6:
            return jsonify({"error": "السنة الدراسية يجب أن تكون بين 1 و6"}), 400
        profile.current_year = year
    if "current_term" in body:
        ct = str(body["current_term"] or "").strip().lower()
        if ct and ct not in TERM_LABELS:
            return jsonify({"error": "الفصل الحالي غير صحيح"}), 400
        profile.current_term = ct
    db.session.commit()
    return jsonify({"success": True, "journey": _journey_state(profile)})

@bp.route("/api/student/journey/completed", methods=["POST"])
def api_journey_completed():
    """Declare courses completed in previous terms, split BY TERM
    (item 6): each item carries term_year + term_type (fall/spring/
    summer); an empty term declaration is fine. A course already on the
    record (any earlier term) cannot be picked again, and prerequisites
    must be passed in an EARLIER term."""
    profile, err = _journey_guard()
    if err:
        return err
    uid = profile.user_id
    body = request.get_json() or {}
    items = body.get("items") or []
    if not items:
        # empty term (e.g. a skipped summer) is a valid declaration
        return jsonify({"success": True, "added": [],
                        "journey": _journey_state(profile)})
    _tord = {"fall": 0, "spring": 1, "summer": 2}
    def _order(year, ttype):
        return (int(year or 0) * 3 + _tord.get(ttype, 0)) if year else -1
    existing_rows = Enrollment.query.filter_by(user_id=uid).all()
    existing = {e.course_id for e in existing_rows}
    passed_at = {}   # code -> earliest term order it was passed in
    passed_term = {}  # code -> (term_year, term_type) it was passed in
    for e in existing_rows:
        if e.status == "passed" and e.course:
            passed_at[e.course.code] = _order(e.term_year, e.term_type)
            passed_term[e.course.code] = (e.term_year, e.term_type)
    parsed = []
    seen_codes = set()
    for i in items:
        code = str(i.get("course_code") or "").strip().upper()
        grade = str(i.get("grade") or "").strip().upper()
        try:
            tyear = int(i.get("term_year") or body.get("term_year") or 0)
        except (TypeError, ValueError):
            return jsonify({"error": "سنة الفصل غير صحيحة"}), 400
        ttype = str(i.get("term_type") or body.get("term_type") or "").strip().lower()
        if ttype and ttype not in TERM_LABELS:
            return jsonify({"error": "نوع الفصل غير صحيح (خريف/ربيع/صيف)"}), 400
        if tyear < 0 or tyear > 6:
            return jsonify({"error": "سنة الفصل يجب أن تكون بين 1 و6"}), 400
        if code in seen_codes:
            return jsonify({"error": f"المادة {code} مكررة في الإدخال"}), 400
        seen_codes.add(code)
        parsed.append((code, grade, tyear, ttype))
    batch_pass = {code: _order(y, t) for code, grade, y, t in parsed
                  if grade in PASSING_GRADES}
    # Validate EVERY item first and report all problems at once, named
    # per course (2026-12-12: a rejected last-term save looked like the
    # button did nothing because the single error landed off-screen).
    # Nothing is written unless the whole term is valid.
    errors = []
    courses_by_code = {}
    for code, grade, tyear, ttype in parsed:
        if grade not in ALL_GRADES or grade in ("W", "I"):
            errors.append({
                "course_code": code, "reason": "invalid_grade",
                "message": f"تقدير غير صالح للمادة {code} — "
                           "المواد المنتهية لها تقدير نهائي"})
            continue
        course = Course.query.filter_by(faculty=profile.faculty,
                                        code=code).first()
        if not course:
            errors.append({
                "course_code": code, "reason": "unknown_course",
                "message": f"مقرر غير موجود في كليتك: {code}"})
            continue
        courses_by_code[code] = course
        if course.id in existing:
            errors.append({
                "course_code": code, "reason": "duplicate",
                "message": f"المادة {code} موجودة في سجلك بالفعل — "
                           "لا يمكن إضافتها مرتين"})
            continue
        my_order = _order(tyear, ttype)
        missing, wrong_term = [], []
        for pr in course.prerequisites:
            if not pr.prereq:
                continue
            pc = pr.prereq.code
            at = passed_at.get(pc, batch_pass.get(pc))
            if at is None:
                if pc not in missing:
                    missing.append(pc)
            elif my_order >= 0 and at >= my_order and at != -1:
                # Passed, but in the SAME or a LATER term than this
                # course — say exactly that; the generic "not recorded"
                # wording confused Yossef when CSC222 was in his record
                # in the same spring term as CSC213 (2026-12-12).
                if pc not in [w[0] for w in wrong_term]:
                    wrong_term.append((pc, at))
        if missing or wrong_term:
            parts = []
            if missing:
                parts.append(
                    f"المادة {code} لها متطلبات سابقة غير مسجلة كمكتملة "
                    f"في فصل سابق: {'، '.join(missing)} — أضف "
                    f"{'، '.join(missing)} في فصل سابق أو ألغِ اختيار "
                    f"{code} من هذا الفصل")
            for pc, at in wrong_term:
                where = ("في نفس الفصل" if at == my_order
                         else "في فصل لاحق")
                py, pt = passed_term.get(pc, (None, None))
                term_txt = (f" (السنة {py} — {TERM_LABELS[pt]})"
                            if py and pt in TERM_LABELS else "")
                parts.append(
                    f"المادة {pc} مسجلة في سجلك {where}{term_txt}، "
                    f"والمتطلب السابق لازم يكون في فصل قبل فصل {code} "
                    f"— لو أخذت {pc} في فصل أسبق، عدّل فصلها من "
                    f"زر «تعديل الترم» في رأس مجموعة الفصل إلى ذلك "
                    f"الفصل (مثلاً خريف "
                    f"السنة {tyear} لو أخذتها في الفصل الأول) ثم احفظ، "
                    f"أو ألغِ اختيار {code} من هذا الفصل")
            errors.append({
                "course_code": code,
                "reason": ("prerequisite_wrong_term" if wrong_term
                           and not missing else "missing_prerequisites"),
                "missing_prerequisites":
                    missing + [w[0] for w in wrong_term],
                "message": "؛ ".join(parts)})
    if errors:
        db.session.rollback()
        return jsonify({
            "error": "لم يُحفظ الفصل: "
                     + "؛ ".join(e["message"] for e in errors),
            "errors": errors}), 400
    created = []
    for code, grade, tyear, ttype in parsed:
        course = courses_by_code[code]
        status = "passed" if grade in PASSING_GRADES else "failed"
        label = (f"السنة {tyear} — {TERM_LABELS[ttype]}"
                 if tyear and ttype in TERM_LABELS else "سنوات سابقة")
        db.session.add(Enrollment(
            user_id=uid, course_id=course.id, grade=grade,
            points=_grade_points(course.faculty).get(grade, 0.0), status=status,
            term=label, term_year=tyear, term_type=ttype))
        existing.add(course.id)
        created.append(code)
    db.session.commit()
    recalculate_progress(uid)
    return jsonify({"success": True, "added": created,
                    "message": f"تم حفظ {len(created)} مقرر في سجلك — "
                               "ويمكنك تعديل السجل في أي وقت",
                    "journey": _journey_state(profile)})

@bp.route("/api/student/journey/completed/<course_code>",
          methods=["PUT", "DELETE"])
def api_journey_completed_edit(course_code):
    """Item 7: the record stays editable after saving — fix a grade or
    its term, or remove a wrongly picked course."""
    profile, err = _journey_guard()
    if err:
        return err
    uid = profile.user_id
    code = str(course_code or "").strip().upper()
    row = (Enrollment.query.join(Course, Enrollment.course_id == Course.id)
           .filter(Enrollment.user_id == uid, Course.code == code,
                   Course.faculty == profile.faculty).first())
    if not row:
        return jsonify({"error": f"المادة {code} غير موجودة في سجلك"}), 404
    if request.method == "DELETE":
        db.session.delete(row)
        db.session.commit()
        recalculate_progress(uid)
        return jsonify({"success": True, "deleted": code,
                        "journey": _journey_state(profile)})
    body = request.get_json() or {}
    if "grade" in body and row.status != "in_progress":
        grade = str(body["grade"] or "").strip().upper()
        if grade not in ALL_GRADES or grade in ("W", "I"):
            return jsonify({"error": "تقدير غير صالح"}), 400
        row.grade = grade
        row.points = _grade_points(row.course.faculty).get(grade, 0.0)
        row.status = "passed" if grade in PASSING_GRADES else "failed"
    if "term_year" in body or "term_type" in body:
        try:
            tyear = int(body.get("term_year") or row.term_year or 0)
        except (TypeError, ValueError):
            return jsonify({"error": "سنة الفصل غير صحيحة"}), 400
        ttype = str(body.get("term_type") or row.term_type or "").strip().lower()
        if ttype and ttype not in TERM_LABELS:
            return jsonify({"error": "نوع الفصل غير صحيح"}), 400
        if tyear < 0 or tyear > 6:
            return jsonify({"error": "سنة الفصل يجب أن تكون بين 1 و6"}), 400
        row.term_year, row.term_type = tyear, ttype
        if tyear and ttype in TERM_LABELS:
            row.term = f"السنة {tyear} — {TERM_LABELS[ttype]}"
    db.session.commit()
    recalculate_progress(uid)
    return jsonify({"success": True, "edited": code,
                    "journey": _journey_state(profile)})

@bp.route("/api/student/journey/term/move", methods=["POST"])
def api_journey_term_move():
    """Move a WHOLE saved term group to another year/term at once
    (Yossef 2026-12-12: «المفروض يكون في خانة لتعديل الترم لو كتبته
    غلط» — one edit place per term group, not per course card).

    Re-validates prerequisite order against the rest of the record
    with the group at its new position; a move that would put a
    course in the same/later term than a course that depends on it
    (or than its own prerequisite) is rejected with named structured
    errors and NOTHING moves. Merging into a term that already has
    courses is allowed (that is the point of fixing a wrong term)."""
    profile, err = _journey_guard()
    if err:
        return err
    uid = profile.user_id
    body = request.get_json() or {}
    try:
        from_year = int(body.get("from_year") or 0)
        to_year = int(body.get("to_year") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "سنة الفصل غير صحيحة"}), 400
    from_type = str(body.get("from_type") or "").strip().lower()
    to_type = str(body.get("to_type") or "").strip().lower()
    if from_type and from_type not in TERM_LABELS:
        return jsonify({"error": "نوع الفصل الحالي غير صحيح"}), 400
    if to_type not in TERM_LABELS or to_year < 1 or to_year > 6:
        return jsonify({"error": "اختر سنة (1–6) ونوع فصل صحيحين "
                                 "(خريف/ربيع/صيفي)"}), 400
    rows = Enrollment.query.filter_by(user_id=uid).all()
    group = [e for e in rows
             if e.status in ("passed", "failed")
             and (e.term_year or 0) == from_year
             and (e.term_type or "") == from_type]
    if not group:
        return jsonify({"error": "لا توجد مقررات مسجلة في هذا الفصل "
                                 "لتعديله"}), 404
    from_label = (f"السنة {from_year} — {TERM_LABELS[from_type]}"
                  if from_year and from_type in TERM_LABELS
                  else "فصول سابقة")
    to_label = f"السنة {to_year} — {TERM_LABELS[to_type]}"
    if (from_year, from_type) == (to_year, to_type):
        return jsonify({"success": True, "moved": [],
                        "message": f"الفصل مسجل أصلاً في {to_label} — "
                                   "لا تغيير",
                        "journey": _journey_state(profile)})
    _tord = {"fall": 0, "spring": 1, "summer": 2}
    def _order(year, ttype):
        return (int(year or 0) * 3 + _tord.get(ttype, 0)) if year else -1
    group_ids = {e.id for e in group}
    group_codes = {e.course.code for e in group if e.course}
    # Simulated position of every passed course AFTER the move.
    passed_order = {}
    for e in rows:
        if e.status == "passed" and e.course:
            passed_order[e.course.code] = (
                _order(to_year, to_type) if e.id in group_ids
                else _order(e.term_year, e.term_type))
    errors = []
    for e in rows:
        if not e.course:
            continue
        code = e.course.code
        in_group = e.id in group_ids
        if e.status in ("passed", "failed"):
            my_order = (_order(to_year, to_type) if in_group
                        else _order(e.term_year, e.term_type))
        elif e.status == "in_progress":
            my_order = _order(e.term_year, e.term_type)
            if my_order < 0:
                continue
        else:
            continue
        for pr in e.course.prerequisites:
            if not pr.prereq:
                continue
            pc = pr.prereq.code
            # Only violations this move creates/touches: the course is
            # moving, or its prerequisite is moving.
            if not in_group and pc not in group_codes:
                continue
            at = passed_order.get(pc)
            if at is None or at < 0:
                continue  # pre-existing gap, not created by this move
            if at >= my_order:
                where = ("في نفس الفصل" if at == my_order
                         else "في فصل لاحق")
                errors.append({
                    "course_code": code,
                    "reason": "prerequisite_wrong_term",
                    "missing_prerequisites": [pc],
                    "message":
                        f"نقل {from_label} إلى {to_label} يجعل المادة "
                        f"{pc} {where} بالنسبة للمادة {code}، والمتطلب "
                        f"السابق لازم يكون في فصل قبل فصل {code} — "
                        f"اختر فصلاً أسبق لـ{pc} أو انقل مجموعة "
                        f"{code} أيضاً"})
    # de-duplicate identical course/prereq pairs
    seen, uniq = set(), []
    for e in errors:
        k = (e["course_code"], tuple(e["missing_prerequisites"]))
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    if uniq:
        db.session.rollback()
        return jsonify({
            "error": "لم يُعدَّل الترم: "
                     + "؛ ".join(e["message"] for e in uniq),
            "errors": uniq}), 400
    for e in group:
        e.term_year, e.term_type = to_year, to_type
        e.term = to_label
    db.session.commit()
    recalculate_progress(uid)
    return jsonify({
        "success": True,
        "moved": sorted(group_codes),
        "message": f"تم نقل {len(group)} مقرر من {from_label} إلى "
                   f"{to_label}",
        "journey": _journey_state(profile)})

@bp.route("/api/student/journey/current", methods=["POST"])
def api_journey_current():
    """Pick the courses registered in the CURRENT term. No grades exist
    for them while the term runs. Server rules (comment 6e): a course
    already passed (or already current) cannot be picked; a course whose
    prerequisite he failed or has not taken cannot be picked. A FAILED
    course may be picked again — that is a retake."""
    profile, err = _journey_guard()
    if err:
        return err
    if not profile.current_year:
        return jsonify({"error": "حدد سنتك الدراسية الحالية أولاً من "
                                 "خطوة البيانات الأساسية"}), 400
    uid = profile.user_id
    codes = (request.get_json() or {}).get("course_codes") or []
    codes = [str(c or "").strip().upper() for c in codes]
    if not codes:
        return jsonify({"error": "اختر مادة واحدة على الأقل للترم الحالي"}), 400
    # item 7: current-term picks stay editable — more courses can be
    # added to the running term (duplicates/passed still refused below).
    passed_codes = {e.course.code for e in Enrollment.query.filter_by(
        user_id=uid, status="passed").all() if e.course}
    added = []
    for code in codes:
        course = Course.query.filter_by(faculty=profile.faculty,
                                        code=code).first()
        if not course:
            return jsonify({"error": f"مقرر غير موجود في كليتك: {code}"}), 400
        row = Enrollment.query.filter_by(user_id=uid,
                                         course_id=course.id).first()
        if row and row.status == "passed":
            return jsonify({"error": f"المادة {code} سبق أن نجحت فيها — "
                                     "لا يمكن اختيارها مرة أخرى"}), 400
        if row and row.status == "in_progress":
            return jsonify({"error": f"المادة {code} مسجلة في ترمك "
                                     "الحالي بالفعل"}), 400
        missing = _dedup([p.prereq.code for p in course.prerequisites
                   if p.prereq and p.prereq.code not in passed_codes])
        if missing:
            return jsonify({"error": f"لا يمكنك اختيار {code} قبل النجاح "
                                     f"في متطلباتها: "
                                     f"{'، '.join(missing)}"}), 400
        _ct = profile.current_term or ""
        _label = (f"السنة {profile.current_year} — {TERM_LABELS[_ct]}"
                  if _ct in TERM_LABELS else "الترم الحالي")
        if row:  # a failed course being retaken
            row.status = "in_progress"
            row.grade = "I"
            row.points = 0.0
            row.term = _label
            row.term_year = profile.current_year or 0
            row.term_type = _ct
            row.archived = False
        else:
            db.session.add(Enrollment(
                user_id=uid, course_id=course.id, grade="I", points=0.0,
                status="in_progress", term=_label,
                term_year=profile.current_year or 0, term_type=_ct))
        added.append(code)
    from datetime import datetime as _dt
    if not profile.term_started_at:
        profile.term_started_at = _dt.utcnow()
    db.session.commit()
    return jsonify({"success": True, "added": added,
                    "journey": _journey_state(profile)})

@bp.route("/api/student/journey/end-term", methods=["POST"])
def api_journey_end_term():
    """«الترم خلص»: the system asks for the grades of the term's
    registered courses — ALL of them — then the term closes and picking
    the next term's courses opens."""
    profile, err = _journey_guard()
    if err:
        return err
    uid = profile.user_id
    grades = (request.get_json() or {}).get("grades") or {}
    grades = {str(k).strip().upper(): str(v).strip().upper()
              for k, v in grades.items()}
    current = Enrollment.query.filter_by(user_id=uid,
                                         status="in_progress").all()
    if not current:
        return jsonify({"error": "لا يوجد ترم جارٍ لإنهائه"}), 400
    missing = [e.course.code for e in current
               if e.course and e.course.code not in grades]
    if missing:
        return jsonify({"error": "أدخل تقديرات كل مواد الترم قبل إنهائه — "
                                 f"الناقص: {'، '.join(missing)}"}), 400
    for e in current:
        g = grades[e.course.code]
        if g not in ALL_GRADES or g in ("W", "I"):
            return jsonify({"error": f"تقدير غير صالح للمادة "
                                     f"{e.course.code}"}), 400
        e.grade = g
        e.points = _grade_points(e.course.faculty if e.course else None).get(g, 0.0)
        e.status = "passed" if g in PASSING_GRADES else "failed"
        if not e.term_year:
            e.term_year = profile.current_year or 0
        if not e.term_type:
            e.term_type = profile.current_term or ""
        if e.term_year and e.term_type in TERM_LABELS:
            e.term = f"السنة {e.term_year} — {TERM_LABELS[e.term_type]}"
    profile.term_started_at = None
    # R2-9: completed-semesters count is derived from the record;
    # recalculate_progress below syncs the stored column.
    _nt = next_term_for(profile)
    if _nt["next_term"]:
        profile.current_term = _nt["next_term"]
        if _nt["current_term"] in ("spring", "summer") and \
                _nt["next_term"] == "fall" and profile.current_year:
            profile.current_year = min(6, profile.current_year + 1)
    db.session.commit()
    recalculate_progress(uid)
    return jsonify({"success": True,
                    "message": "انتهى الترم وسُجلت تقديراته — يمكنك الآن "
                               "اختيار مواد الترم الجديد.",
                    "journey": _journey_state(profile)})

def _journey_sessions_held(profile):
    """Sessions-held denominator for trial attendance (comment 6f).
    Documented choice: the curriculum carries no per-course session
    calendar, so held sessions are derived from the term itself — one
    session per week per course for each week elapsed since the term
    started (profile.term_started_at), capped at the standard
    JOURNEY_TERM_WEEKS-week term. The student never types a percentage
    and never types the denominator — only his absences."""
    from datetime import datetime as _dt
    if not profile.term_started_at:
        return 0
    weeks = (_dt.utcnow() - profile.term_started_at).days // 7 + 1
    return max(1, min(weeks, JOURNEY_TERM_WEEKS))

@bp.route("/api/student/attendance/absences", methods=["POST"])
def api_student_attendance_absences():
    """Comment 6f: trial attendance by ABSENCES only. The course list is
    restricted to the student's CURRENT-TERM registered courses; the
    system computes held sessions and the percentage itself."""
    profile, err = _journey_guard()
    if err:
        return err
    body = request.get_json() or {}
    code = str(body.get("course_code") or "").strip().upper()
    stype = str(body.get("session_type") or "lecture").strip().lower()
    if stype not in SESSION_TYPE_LABELS:
        return jsonify({"error": "نوع الجلسة غير صحيح (محاضرات أو سكاشن)"}), 400
    try:
        absences = int(body.get("absences"))
    except (TypeError, ValueError):
        return jsonify({"error": "أدخل عدد مرات الغياب رقماً صحيحاً"}), 400
    current_codes = {e.course.code for e in Enrollment.query.filter_by(
        user_id=profile.user_id, status="in_progress").all() if e.course}
    if code not in current_codes:
        return jsonify({"error": "الحضور يُسجل فقط لمواد الترم الحالي "
                                 "المسجلة لك"}), 400
    held = _journey_sessions_held(profile)
    if held <= 0:
        return jsonify({"error": "اختر مواد الترم الحالي أولاً ليبدأ "
                                 "حساب الحضور"}), 400
    if absences < 0 or absences > held:
        return jsonify({"error": f"عدد مرات الغياب يجب أن يكون بين 0 "
                                 f"و{held} (عدد الجلسات المنعقدة حتى "
                                 "الآن)"}), 400
    row = AttendanceRecord.query.filter_by(
        user_id=profile.user_id, course_code=code,
        session_type=stype).first()
    if not row:
        row = AttendanceRecord(user_id=profile.user_id, course_code=code,
                               session_type=stype)
        db.session.add(row)
    row.sessions_held = held
    row.sessions_attended = held - absences
    row.source = "trial"
    db.session.commit()
    # item 9: overall percentage is computed from the absence entries
    # of current-term courses only — nothing else moves it.
    rows = [r for r in AttendanceRecord.query.filter_by(
        user_id=profile.user_id).all() if r.course_code in current_codes]
    tot_held = sum(r.sessions_held or 0 for r in rows)
    tot_att = sum(r.sessions_attended or 0 for r in rows)
    if tot_held:
        profile.attendance_rate = round(100.0 * tot_att / tot_held)
        db.session.commit()
    return jsonify({"success": True,
                    "attendance": _attendance_rows(profile.user_id),
                    "attendance_rate": profile.attendance_rate,
                    "sessions_held_basis": "weeks_elapsed_x1_capped_14"})

@bp.route("/api/student/notifications")
def api_student_notifications():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    rows = (Notification.query.filter_by(user_id=session["user_id"])
            .order_by(Notification.id.desc()).limit(50).all())
    return jsonify({"success": True,
                    "notifications": [r.to_dict() for r in rows],
                    "unread": sum(1 for r in rows if not r.is_read)})

@bp.route("/api/student/notifications/read", methods=["POST"])
def api_student_notifications_read():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    body = request.get_json() or {}
    q = Notification.query.filter_by(user_id=session["user_id"],
                                     is_read=False)
    if body.get("id"):
        q = q.filter_by(id=int(body["id"]))
    for r in q.all():
        r.is_read = True
    db.session.commit()
    return jsonify({"success": True})

@bp.route("/api/student/dates")
def api_student_dates():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    profile = get_or_create_profile(session["user_id"])
    return jsonify({"success": True, "dates": _student_dates(profile),
                    "next_steps": _next_steps(profile)})

def _next_steps(profile):
    """'What do I do now?' — a short personal action list (note 36) built
    only from the student's real recorded state."""
    from datetime import date
    steps = []
    uid = profile.user_id
    pend_req = (ReviewRequest.query
                .filter_by(user_id=uid, status="pending").first())
    if pend_req:
        steps.append("طلب المراجعة الخاص بك قيد الانتظار لدى مرشدك الأكاديمي.")
    for w in WarningNotice.query.filter_by(user_id=uid,
                                           status="pending").all():
        steps.append(f"لديك إنذار رسمي بانتظار التوقيع والتسليم: {w.title}.")
    for a in _attendance_rows(uid):
        if a["at_risk"]:
            steps.append(f"نسبة حضورك في {a['course_code']} أقل من 75% "
                         f"({a['rate']}%) — راجع مرشدك فوراً.")
        elif a["near_limit"]:
            steps.append(f"حضورك في {a['course_code']} قريب من حد الـ 75% — "
                         "لم يتبقَّ لك غياب متاح تقريباً.")
    upcoming = [d for d in _student_dates(profile, days_ahead=7)
                if d["kind"] in ("exam", "committee")]
    for d in upcoming[:2]:
        steps.append(f"{d['title']} — {d['occurs_on']}"
                     + (f" — {d['location']}" if d["location"] else ""))
    progress = agent_tools.get_student_progress(db, Enrollment, profile)
    if 0 < progress["gpa"] < 2.0:
        steps.append("معدلك التراكمي أقل من 2.0 (إنذار أكاديمي) — خطط مع "
                     "مرشدك لرفع المعدل هذا الفصل.")
    if not steps:
        steps.append("لا توجد إجراءات مطلوبة منك حالياً — وضعك الأكاديمي "
                     "مستقر. راجع خطتك للفصل القادم.")
    return steps
