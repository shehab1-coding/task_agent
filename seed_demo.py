# -*- coding: utf-8 -*-
"""
Demo seed — طلاب وهميين متوافقين مع اللائحة (بيانات تجريبية للمسابقة فقط)
=========================================================================
Creates 3 fictional students so every competition feature shows something
meaningful immediately:

  demo_ontrack   / demo123  طالبة ماشية كويس (52 ساعة، GPA عالي)
  demo_probation / demo123  طالب تحت الإنذار الأكاديمي، ساقط في مادتين
                            قافلين مواد بعدهم (CSC125 + BAS221)
  demo_senior    / demo123  طالب قرب التخرج (111 ساعة، التدريب ومشروع
                            التخرج (I) مخلصين)

Also seeds sample chat history so the admin analytics has data.
Idempotent: re-running deletes and recreates these demo accounts only.

Run:  python seed_demo.py
"""
import json

from werkzeug.security import generate_password_hash

import agent_tools
from app import (app, db, User, Chat, StudentProfile, Course, Enrollment,
                 AdminAccount, ReviewRequest, UnmatchedQuestion, AdminData,
                 recalculate_progress)
from curriculum import GRADE_POINTS, PASSING_GRADES

PASSWORD = "demo123"
FACULTY = "cs_ai"

# Faculty admin for the demo: signs in at /admin/login and sees ONLY cs_ai
# data (the env super admin admin/admin12345 sees every faculty).
FACULTY_ADMIN = {"username": "csai_admin", "password": "demo123",
                 "faculty": "cs_ai"}

# Human academic advisor for the demo: his page shows ONLY his assigned
# students (demo_probation + demo_ontrack). demo_senior is deliberately NOT
# assigned to him so the isolation is demonstrable.
ADVISOR = {"username": "advisor1", "password": "demo123",
           "display_name": "د. أحمد سامي (مرشد تجريبي)", "faculty": "cs_ai"}
ADVISOR_STUDENTS = ["demo_probation", "demo_ontrack"]

# (course_code, grade) — in curriculum order, prerequisites passed first
ONTRACK = [
    # Level 1 / Sem 1 (18h)
    ("GEN002", "A"), ("BAS112", "B+"), ("BAS113", "A-"), ("BAS114", "B"),
    ("GEN001", "A"), ("CSC115", "A-"), ("BAS116", "B+"),
    # Level 1 / Sem 2 (17h)
    ("GEN101", "A"), ("BAS123", "B"), ("CSC124", "A-"), ("CSC125", "B+"),
    ("BAS126", "A"), ("AI127", "A-"),
    # Level 2 / Sem 1 (17h)
    ("CSC222", "B+"), ("BAS221", "B"), ("CSC214", "A-"), ("CSC223", "B+"),
    ("AI216", "A"), ("AI215", "B"),
]

PROBATION = [
    # Level 1 / Sem 1 (18h) — weak but passing
    ("GEN002", "C"), ("BAS112", "D"), ("BAS113", "C-"), ("BAS114", "D+"),
    ("GEN001", "B-"), ("CSC115", "D"), ("BAS116", "C"),
    # Level 1 / Sem 2 — CSC125 FAILED (blocks CSC227, CSC311, BIO312)
    ("GEN101", "C-"), ("BAS123", "D"), ("CSC124", "D+"), ("CSC125", "F"),
    ("BAS126", "D"), ("AI127", "C-"),
    # Level 2 / Sem 1 (partial) — BAS221 FAILED (blocks AI314, AI315)
    ("CSC222", "D"), ("BAS221", "F"), ("CSC223", "C-"),
]

SENIOR = [
    # Levels 1-2 complete (69h)
    ("GEN002", "B+"), ("BAS112", "B"), ("BAS113", "B+"), ("BAS114", "B"),
    ("GEN001", "A"), ("CSC115", "B+"), ("BAS116", "B"),
    ("GEN101", "B+"), ("BAS123", "B"), ("CSC124", "A-"), ("CSC125", "B+"),
    ("BAS126", "B"), ("AI127", "A-"),
    ("CSC222", "B"), ("BAS221", "B+"), ("CSC214", "B"), ("CSC223", "B+"),
    ("AI216", "A-"), ("AI215", "B"),
    ("CSC213", "B+"), ("GENU01", "A"), ("AI224", "B"), ("AI225", "B+"),
    ("CSC227", "B"),
    # Level 3 (30h)
    ("CSC313", "B"), ("BAS212", "B+"), ("CSC322", "A-"), ("AI314", "B"),
    ("AI315", "B+"),
    ("AI324", "B"), ("AI325", "A-"), ("AI326", "B+"), ("AI323", "B"),
    ("CSC311", "B"), ("GENU02A", "A"),
    # Level 4 / Sem 1 (partial, 12h) — Graduation Project (I) passed
    ("AI411", "B+"), ("AI412", "B"), ("AI413", "A-"), ("AI415", "B+"),
]

STUDENTS = [
    {"username": "demo_ontrack", "full_name": "سارة أحمد حسن (طالبة تجريبية)",
     "student_id": "202600101", "specialization": "ai", "attendance_rate": 96,
     "semesters_completed": 3, "current_year": 2, "current_term": "fall", "training_done": False, "grades": ONTRACK},
    {"username": "demo_probation", "full_name": "كريم محمود علي (طالب تجريبي)",
     "student_id": "202600102", "specialization": "ai", "attendance_rate": 88,
     "semesters_completed": 3, "current_year": 2, "current_term": "fall", "training_done": False, "grades": PROBATION},
    {"username": "demo_senior", "full_name": "عمر خالد سمير (طالب تجريبي)",
     "student_id": "202600103", "specialization": "ai", "attendance_rate": 92,
     "semesters_completed": 7, "current_year": 4, "current_term": "fall", "training_done": True, "grades": SENIOR},
]

# (username, user_message, route) — sample history for admin analytics
CHATS = [
    ("demo_ontrack", "ينفع اخد 21 ساعة الترم الجاي؟", "registration"),
    ("demo_ontrack", "ايه متطلبات مادة Machine Learning؟", "lookup"),
    ("demo_probation", "ينفع اخد 24 ساعة؟", "registration"),
    ("demo_probation", "ينفع اخد 24 ساعة؟", "registration"),
    ("demo_probation", "ايه شروط التخرج؟", "semantic"),
    ("demo_probation", "لو سقطت في مادة ينفع اعيدها في الصيفي؟", "semantic"),
    ("demo_senior", "ينفع اخد 24 ساعة؟", "registration"),
    ("demo_senior", "مشروع التخرج اقدر اسجله امتى؟", "semantic"),
    ("demo_senior", "ايه متطلبات Deep Learning؟", "lookup"),
    ("demo_ontrack", "كام ساعة الصيفي؟", "registration"),
]
BOT_REPLY = "إجابة تجريبية من بيانات الـ Demo."


def seed_student(spec):
    user = User.query.filter_by(username=spec["username"]).first()
    if user:
        Enrollment.query.filter_by(user_id=user.id).delete()
        Chat.query.filter_by(user_id=user.id).delete()
        StudentProfile.query.filter_by(user_id=user.id).delete()
        db.session.delete(user)
        db.session.commit()
    user = User(username=spec["username"],
                password_hash=generate_password_hash(PASSWORD))
    db.session.add(user)
    db.session.commit()

    profile = StudentProfile(
        user_id=user.id, full_name=spec["full_name"], faculty=FACULTY,
        student_id=spec["student_id"], specialization=spec["specialization"],
        attendance_rate=spec["attendance_rate"],
        semesters_completed=spec["semesters_completed"],
        current_year=spec.get("current_year"),
        current_term=spec.get("current_term", ""),
        training_done=spec["training_done"])
    db.session.add(profile)
    db.session.commit()

    for code, grade in spec["grades"]:
        course = Course.query.filter_by(code=code).first()
        if not course:
            print(f"  ! course not found: {code}")
            continue
        status = "passed" if grade in PASSING_GRADES else "failed"
        db.session.add(Enrollment(
            user_id=user.id, course_id=course.id, grade=grade,
            points=GRADE_POINTS.get(grade, 0.0), status=status,
            term="Demo"))
    db.session.commit()
    profile = recalculate_progress(user.id)
    print(f"  {spec['username']}: {profile.credit_hours_completed}h, "
          f"GPA {profile.gpa}")
    return user



# ─── Demo university (fictional) ─────────────────────────────────────────────
# A second, clearly fictional university with ONE faculty whose rules differ
# from Sphinx (132h total, regular cap 16h) — proves the owner -> university
# -> faculty hierarchy and that two "Computers & AI" faculties never mix.
DEMO_UNI_FACULTY = "demo_cs_ai"
DEMO_UNI_ADMIN = {"username": "demo_uni_admin", "password": "demo123",
                  "university": "demo_university"}
DEMO_UNI_STUDENT = {"username": "demo_uni_student",
                    "full_name": "طالب تجريبي (الجامعة التجريبية)",
                    "student_id": "209900101", "gpa": 2.5, "hours": 40}


def seed_demo_university():
    spec = DEMO_UNI_STUDENT
    user = User.query.filter_by(username=spec["username"]).first()
    if user:
        Enrollment.query.filter_by(user_id=user.id).delete()
        Chat.query.filter_by(user_id=user.id).delete()
        ReviewRequest.query.filter_by(user_id=user.id).delete()
        StudentProfile.query.filter_by(user_id=user.id).delete()
        db.session.delete(user)
        db.session.commit()
    user = User(username=spec["username"],
                password_hash=generate_password_hash(PASSWORD))
    db.session.add(user)
    db.session.commit()
    profile = StudentProfile(
        user_id=user.id, full_name=spec["full_name"], faculty=DEMO_UNI_FACULTY,
        student_id=spec["student_id"], specialization="ai",
        attendance_rate=95, semesters_completed=3, current_year=2,
        current_term="fall", training_done=False,
        gpa=spec["gpa"], credit_hours_completed=spec["hours"])
    db.session.add(profile)
    db.session.add(Chat(user_id=user.id, session_id="demo",
                        user_message="ينفع اخد 17 ساعة؟",
                        bot_reply=BOT_REPLY, route="registration"))
    db.session.add(ReviewRequest(
        user_id=user.id, note="طلب مراجعة تجريبي (الجامعة التجريبية)",
        gpa=spec["gpa"], hours=spec["hours"], warnings_json="[]",
        status="pending"))
    db.session.commit()
    # one unmatched question + one admin-data row for the demo faculty
    if not UnmatchedQuestion.query.filter_by(faculty=DEMO_UNI_FACULTY).first():
        db.session.add(UnmatchedQuestion(
            user_id=user.id, faculty=DEMO_UNI_FACULTY,
            message="سؤال تجريبي لم يتم الرد عليه (الجامعة التجريبية)",
            route="gemini", status="pending"))
    if not AdminData.query.filter_by(faculty=DEMO_UNI_FACULTY).first():
        db.session.add(AdminData(key="demo_note", value="بيانات تجريبية",
                                  faculty=DEMO_UNI_FACULTY))
    db.session.commit()
    # university admin account (scope: demo_university)
    acct = AdminAccount.query.filter_by(
        username=DEMO_UNI_ADMIN["username"]).first()
    if not acct:
        acct = AdminAccount(username=DEMO_UNI_ADMIN["username"], faculty="")
        db.session.add(acct)
    acct.password_hash = generate_password_hash(DEMO_UNI_ADMIN["password"])
    acct.scope_type = "university"
    acct.scope_id = DEMO_UNI_ADMIN["university"]
    acct.faculty = ""
    acct.is_active = True
    db.session.commit()
    print(f"Demo university student: {spec['username']} / {PASSWORD} "
          f"({DEMO_UNI_FACULTY}, GPA {spec['gpa']}, {spec['hours']}h)")
    print(f"University admin: {DEMO_UNI_ADMIN['username']} / "
          f"{DEMO_UNI_ADMIN['password']} (scope: {DEMO_UNI_ADMIN['university']})")
    return user

def main():
    with app.app_context():
        print("Seeding demo students...")
        users = {s["username"]: seed_student(s) for s in STUDENTS}
        for username, msg, route in CHATS:
            db.session.add(Chat(user_id=users[username].id,
                                session_id="demo", user_message=msg,
                                bot_reply=BOT_REPLY, route=route))
        db.session.commit()
        print(f"Seeded {len(CHATS)} demo chats.")
        acct = AdminAccount.query.filter_by(
            username=FACULTY_ADMIN["username"]).first()
        if not acct:
            acct = AdminAccount(username=FACULTY_ADMIN["username"],
                                faculty=FACULTY_ADMIN["faculty"])
            db.session.add(acct)
        acct.password_hash = generate_password_hash(FACULTY_ADMIN["password"])
        acct.faculty = FACULTY_ADMIN["faculty"]
        acct.scope_type = "faculty"
        acct.scope_id = ""
        acct.is_active = True
        db.session.commit()
        print(f"Faculty admin: {FACULTY_ADMIN['username']} / "
              f"{FACULTY_ADMIN['password']} (scope: {FACULTY_ADMIN['faculty']})")
        # ── Human advisor account + assignments + a pending request ──
        adv = AdminAccount.query.filter_by(username=ADVISOR["username"]).first()
        if not adv:
            adv = AdminAccount(username=ADVISOR["username"],
                               faculty=ADVISOR["faculty"])
            db.session.add(adv)
        adv.password_hash = generate_password_hash(ADVISOR["password"])
        adv.faculty = ADVISOR["faculty"]
        adv.scope_type = "advisor"
        adv.scope_id = ""
        adv.display_name = ADVISOR["display_name"]
        adv.is_active = True
        db.session.commit()
        for uname in ADVISOR_STUDENTS:
            p = StudentProfile.query.filter_by(
                user_id=users[uname].id).first()
            if p:
                p.advisor_id = adv.id
        senior = StudentProfile.query.filter_by(
            user_id=users["demo_senior"].id).first()
        if senior:
            senior.advisor_id = None
        db.session.commit()
        # one pending review request from the probation student, with his
        # REAL snapshot (recomputed GPA/hours/warnings), so the advisor's
        # page shows it immediately
        prob = users["demo_probation"]
        ReviewRequest.query.filter_by(user_id=prob.id).delete()
        profile = recalculate_progress(prob.id)
        progress = agent_tools.get_student_progress(db, Enrollment, profile)
        warnings = agent_tools.early_warnings(db, Course, Enrollment, profile)
        db.session.add(ReviewRequest(
            user_id=prob.id,
            note="أنا قلقان من الإنذار الأكاديمي وعايز أعرف أعمل إيه الترم "
                 "الجاي (طلب تجريبي)",
            gpa=progress["gpa"], hours=progress["credit_hours_completed"],
            warnings_json=json.dumps(warnings, ensure_ascii=False),
            status="pending"))
        db.session.commit()
        print(f"Human advisor: {ADVISOR['username']} / {ADVISOR['password']} "
              f"({ADVISOR['display_name']}) — students: "
              f"{', '.join(ADVISOR_STUDENTS)}; pending request seeded for "
              f"demo_probation ({progress['gpa']} GPA, "
              f"{progress['credit_hours_completed']}h, {len(warnings)} warnings)")
        seed_demo_university()
        print("Done. Logins: demo_ontrack / demo_probation / demo_senior "
              f"— password: {PASSWORD}")


if __name__ == "__main__":
    main()
