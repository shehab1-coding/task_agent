# -*- coding: utf-8 -*-
"""Data-receiving pipeline: per-dataset validators + appliers shared by
file import (admin) and platform sync — extracted from app.py
(2026-12-11, split stage 4). Same validation/routing either way.
"""
from werkzeug.security import generate_password_hash

import faculties
import route_lookup
from curriculum import ALL_GRADES, PASSING_GRADES, SPECIALIZATIONS
from helpers import (SESSION_TYPE_LABELS, _ensure_course, _grade_points,
                     _profiles_by_student_id, _scoped_profile,
                     recalculate_progress)
from models import (AdminAccount, AttendanceRecord, Enrollment,
                    StudentProfile, User, db)

def _validate_students(rows, uni, allowed):
    actions, errors, skipped = [], [], 0
    seen_ids = set()
    for n, row in rows:
        sid = row.get("student_id", "")
        if sid.startswith("EXAMPLE"):
            skipped += 1
            continue
        if not sid:
            errors.append({"row": n, "error": "الرقم الجامعي فارغ"})
            continue
        if sid in seen_ids:
            errors.append({"row": n, "error": f"الرقم الجامعي {sid} مكرر داخل الملف نفسه"})
            continue
        seen_ids.add(sid)
        fac = row.get("faculty", "")
        if fac not in allowed:
            errors.append({"row": n, "error": f"الكلية «{fac}» ليست ضمن كليات جامعتك في نطاق حسابك"})
            continue
        name = row.get("full_name", "")
        if not name:
            errors.append({"row": n, "error": "اسم الطالب فارغ"})
            continue
        spec = row.get("specialization", "") or "undecided"
        if spec not in SPECIALIZATIONS:
            errors.append({"row": n, "error": f"تخصص غير معروف: {spec}"})
            continue
        try:
            sems = int(row.get("semesters_completed") or 0)
            att = int(row.get("attendance_rate") or 100)
        except (TypeError, ValueError):
            errors.append({"row": n, "error": "قيم رقمية غير صحيحة (الفصول المكتملة / نسبة الحضور)"})
            continue
        fields = {"full_name": name[:120], "faculty": fac,
                  "specialization": spec,
                  "group_name": (row.get("group") or "")[:40],
                  "semesters_completed": max(0, min(16, sems)),
                  "attendance_rate": max(0, min(100, att)),
                  "training_done": str(row.get("training_done") or "").lower()
                                   in ("1", "true", "yes", "نعم")}
        existing = _profiles_by_student_id(sid)
        others = [p for p in existing
                  if faculties.university_of_faculty(p.faculty or "") != uni]
        if others:
            errors.append({"row": n, "error": f"الرقم الجامعي {sid} مسجل في جامعة أخرى — لا يمكن الخلط بين بيانات الجامعات"})
            continue
        mine = [p for p in existing
                if faculties.university_of_faculty(p.faculty or "") == uni]
        if mine:
            p = mine[0]
            if (p.faculty or "") != fac:
                errors.append({"row": n, "error": f"الطالب {sid} مسجل في كلية {p.faculty} ولا يمكن نقله إلى كلية {fac} عبر ملف الاستقبال"})
                continue
            actions.append({"op": "update", "user_id": p.user_id,
                            "fields": fields})
        else:
            actions.append({"op": "create", "student_id": sid,
                            "fields": fields})
    return actions, errors, skipped

def _apply_students(actions, uni, origin="platform"):
    import secrets
    created = updated = 0
    for a in actions:
        f = a["fields"]
        if a["op"] == "update":
            p = StudentProfile.query.filter_by(user_id=a["user_id"]).first()
            if p:
                for k, v in f.items():
                    setattr(p, k, v)
                updated += 1
            continue
        sid = a["student_id"]
        username = sid
        if User.query.filter_by(username=username).first():
            username = f"{sid}@{uni}"[:120]
        user = User(username=username,
                    password_hash=generate_password_hash(
                        secrets.token_urlsafe(24),
                        method="pbkdf2:sha256:260000"))
        db.session.add(user)
        db.session.flush()
        # v19: accounts born from platform data are marked 'platform' so
        # the subscription-activation protocol can tell them apart from
        # self-registered trial accounts (origin='self') with certainty.
        db.session.add(StudentProfile(user_id=user.id, student_id=sid,
                                      origin=origin, **f))
        created += 1
    return {"created": created, "updated": updated}

def _apply_grade(user_id, course, grade, term):
    """Same enrollment semantics as manual grade entry (incl. retake cap)."""
    if grade in PASSING_GRADES:
        status = "passed"
    elif grade in ("W", "I"):
        status = "withdrawn" if grade == "W" else "in_progress"
    else:
        status = "failed"
    points = _grade_points(course.faculty).get(grade, 0.0)
    row = Enrollment.query.filter_by(user_id=user_id,
                                     course_id=course.id).first()
    if row and grade in PASSING_GRADES:
        points = min(points, faculties.academic_rules(course.faculty)["retake_max_points"])
    if row:
        row.grade, row.points, row.status = grade, points, status
        if term:
            row.term = term
    else:
        db.session.add(Enrollment(user_id=user_id, course_id=course.id,
                                  grade=grade, points=points, status=status,
                                  term=term))

def _validate_grades(rows, uni, allowed):
    actions, errors, skipped = [], [], 0
    for n, row in rows:
        sid = row.get("student_id", "")
        if sid.startswith("EXAMPLE"):
            skipped += 1
            continue
        code = (row.get("course_code") or "").upper()
        grade = (row.get("grade") or "").upper()
        term = (row.get("term") or "")[:50]
        if not sid or not code or not grade:
            errors.append({"row": n, "error": "بيانات ناقصة (الرقم الجامعي / كود المقرر / التقدير)"})
            continue
        p, err = _scoped_profile(sid, allowed)
        if err:
            errors.append({"row": n, "error": err})
            continue
        if grade not in ALL_GRADES:
            errors.append({"row": n, "error": f"تقدير غير معروف: {grade}"})
            continue
        cur = route_lookup._load(p.faculty or "")
        if not cur or code not in cur["by_code"]:
            errors.append({"row": n, "error": f"المقرر {code} غير موجود في منهج كلية الطالب ({p.faculty})"})
            continue
        actions.append({"user_id": p.user_id, "faculty": p.faculty,
                        "course_code": code, "grade": grade, "term": term})
    return actions, errors, skipped

def _apply_grades(actions):
    applied, touched = 0, set()
    for a in actions:
        course = _ensure_course(a["faculty"], a["course_code"])
        if not course:
            continue
        _apply_grade(a["user_id"], course, a["grade"], a["term"])
        applied += 1
        touched.add(a["user_id"])
    db.session.flush()
    for uid in touched:
        recalculate_progress(uid)
    return {"grades_applied": applied, "students_updated": len(touched)}

def _validate_assignments(rows, uni, allowed):
    actions, errors, skipped = [], [], 0
    for n, row in rows:
        sid = row.get("student_id", "")
        if sid.startswith("EXAMPLE"):
            skipped += 1
            continue
        adv_name = row.get("advisor_username", "")
        if not sid or not adv_name:
            errors.append({"row": n, "error": "بيانات ناقصة (اسم المرشد / الرقم الجامعي)"})
            continue
        p, err = _scoped_profile(sid, allowed)
        if err:
            errors.append({"row": n, "error": err})
            continue
        acct = AdminAccount.query.filter_by(
            username=adv_name, scope_type="advisor").first()
        if not acct or not acct.is_active:
            errors.append({"row": n, "error": f"حساب المرشد «{adv_name}» غير موجود أو موقوف"})
            continue
        if (acct.faculty or "") != (p.faculty or ""):
            errors.append({"row": n, "error": f"المرشد «{adv_name}» ليس من كلية الطالب ({p.faculty})"})
            continue
        actions.append({"user_id": p.user_id, "advisor_id": acct.id})
    return actions, errors, skipped

def _apply_assignments(actions):
    applied = 0
    for a in actions:
        p = StudentProfile.query.filter_by(user_id=a["user_id"]).first()
        if p:
            p.advisor_id = a["advisor_id"]   # one advisor per student, always
            applied += 1
    return {"assignments_applied": applied}

def _validate_attendance(rows, uni, allowed):
    """Note 34 (platform source): per-course attendance from the
    university's own export — same scope rules as every other kind."""
    actions, errors, skipped = [], [], 0
    for n, row in rows:
        sid = row.get("student_id", "")
        if sid.startswith("EXAMPLE"):
            skipped += 1
            continue
        p, err = _scoped_profile(sid, allowed)
        if err:
            errors.append({"row": n, "error": err})
            continue
        code = (row.get("course_code") or "").strip().upper()
        cur = route_lookup._load(p.faculty or "")
        if not cur or code not in cur["by_code"]:
            errors.append({"row": n, "error": f"مقرر غير موجود في كلية الطالب: {code}"})
            continue
        stype = (row.get("session_type") or "lecture").strip().lower()
        if stype not in SESSION_TYPE_LABELS:
            errors.append({"row": n, "error": "نوع الجلسة غير صحيح (lecture أو section)"})
            continue
        try:
            held = int(float(row.get("sessions_held") or ""))
            att = int(float(row.get("sessions_attended") or ""))
        except (TypeError, ValueError):
            errors.append({"row": n, "error": "أرقام الجلسات غير صحيحة"})
            continue
        if held < 0 or att < 0 or att > held or held > 500:
            errors.append({"row": n, "error": "عدد الحضور يتجاوز الجلسات المنعقدة"})
            continue
        actions.append({"user_id": p.user_id, "course_code": code,
                        "session_type": stype,
                        "sessions_held": held, "sessions_attended": att})
    return actions, errors, skipped

def _apply_attendance(actions):
    applied = 0
    for a in actions:
        row = AttendanceRecord.query.filter_by(
            user_id=a["user_id"], course_code=a["course_code"],
            session_type=a.get("session_type") or "lecture").first()
        if not row:
            row = AttendanceRecord(user_id=a["user_id"],
                                   course_code=a["course_code"],
                                   session_type=a.get("session_type")
                                   or "lecture")
            db.session.add(row)
        row.sessions_held = a["sessions_held"]
        row.sessions_attended = a["sessions_attended"]
        row.source = "platform"
        applied += 1
    return {"attendance_applied": applied}

_IMPORT_VALIDATORS = {"students": _validate_students,
                      "grades": _validate_grades,
                      "assignments": _validate_assignments,
                      "attendance": _validate_attendance}

_IMPORT_APPLIERS = {"students": lambda a, uni: _apply_students(a, uni),
                    "grades": lambda a, uni: _apply_grades(a),
                    "assignments": lambda a, uni: _apply_assignments(a),
                    "attendance": lambda a, uni: _apply_attendance(a)}
