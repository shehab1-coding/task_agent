# -*- coding: utf-8 -*-
"""
Phase 2 - Agent Tools (Python)
==============================
Pure calculation / validation / planning / simulation functions over the
academic data layer (Phase 1). Phase 3 wires these to Gemini function calling.

Every function returns a JSON-serializable dict so the agent (and the API)
can use the results directly. No Gemini calls here - deterministic logic only.

Academic rules applied (official Student Guide, Sphinx University FCAI):
- Graduation: 138 hours, CGPA >= 2.0, attendance >= 75% per course, max 16
  semesters, mandatory training (6 weeks, after 47% of hours / level 2),
  graduation project (registerable after 70% of hours, pass >= 50%).
- Registration load (pp. 39-40): CGPA >= 3.0 -> up to 21h; 2.0-3.0 -> up to 18h;
  probation 1.0-2.0 -> up to 15h; CGPA < 1.0 -> up to 12h; summer -> max 9h;
  max 7 courses per semester.
- Retake (pp. 37/44): latest grade counts in CGPA, capped at highest B (3.0).
"""

from curriculum import SPECIALIZATIONS, ALL_PROGRAMS

import faculties
import route_common


def _rules(profile):
    """Academic rules of the STUDENT'S OWN faculty (config.json over
    documented defaults). Calculations must never borrow another
    faculty's numbers (post-judging review 2026-12-10)."""
    return faculties.academic_rules(_fac(profile))


# Every public function binds the rule names locally from _rules(profile)
# at its top: bodies keep reading TOTAL_GRADUATION_HOURS etc., but the
# values come from the student's faculty config, not CS constants.



# ─── helpers ──────────────────────────────────────────────────────────────────

def _dedup(seq):
    """Order-preserving dedupe (duplicate prereq rows must not surface
    the same prerequisite twice in a missing-prerequisites list)."""
    return list(dict.fromkeys(seq))


def _fac(profile):
    """The student's faculty slug (courses are always scoped to it)."""
    return getattr(profile, "faculty", None) or "cs_ai"


def _user_enrollments(db, Enrollment, user_id):
    rows = Enrollment.query.filter_by(user_id=user_id).all()
    # latest grade per course wins (retake replaces old grade)
    by_course = {}
    for e in rows:
        by_course[e.course_id] = e
    return list(by_course.values())


def _passed_map(enrollments):
    return {e.course_id: e for e in enrollments if e.status == "passed"}


def _compute(enrollments, grade_points):
    # Official rule (Guide pp. 36-37): F/ABS/FF count as 0.0 in the GPA until the
    # course is retaken (then only the latest grade counts, capped at B=3.0).
    # P / W / I are excluded from the GPA entirely; passed courses count hours.
    gpa_rows = [e for e in enrollments if e.grade in grade_points]
    passed = _passed_map(enrollments)
    hours = sum(e.course.credit_hours for e in passed.values() if e.course)
    gpa_hours = sum(e.course.credit_hours for e in gpa_rows if e.course)
    points = sum((e.points or 0.0) * e.course.credit_hours for e in gpa_rows if e.course)
    gpa = round(points / gpa_hours, 2) if gpa_hours else 0.0
    return hours, gpa, passed


def _course_brief(c):
    return {"code": c.code, "name": c.name, "credit_hours": c.credit_hours,
            "level": c.level, "semester": c.semester, "programs": c.programs}


# ─── 1) calculation ───────────────────────────────────────────────────────────


def _derived_semesters(enrollments, profile):
    """R2-9: completed semesters derived from the term-split record
    (distinct completed year+type terms with entered courses); legacy
    records fall back to distinct graded term labels, then the stored
    value. Mirrors StudentProfile.derived_semesters_completed."""
    structured = {(e.term_year, e.term_type) for e in enrollments
                  if e.status != "in_progress" and (e.term_year or 0) > 0
                  and e.term_type in ("fall", "spring", "summer")}
    if structured:
        return len(structured)
    labelled = {(e.term or "").strip() for e in enrollments
                if (e.status in ("passed", "failed") or e.archived)
                and (e.term or "").strip()}
    return max(len(labelled), profile.semesters_completed or 0)

def get_student_progress(db, Enrollment, profile):
    """Full academic snapshot for a student."""
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    enrollments = _user_enrollments(db, Enrollment, profile.user_id)
    hours, gpa, passed = _compute(enrollments, GRADE_POINTS)
    failed = [e for e in enrollments if e.status == "failed"]
    in_progress = [e for e in enrollments if e.status == "in_progress"]
    level = profile.level
    return {
        "name": getattr(profile, "full_name", "") or "",
        "faculty": profile.faculty or "",
        "student_id": getattr(profile, "student_id", "") or "",
        "group": getattr(profile, "group_name", "") or "",
        "record_empty": not enrollments,
        "specialization": profile.specialization,
        "specialization_name": SPECIALIZATIONS.get(profile.specialization, profile.specialization),
        "credit_hours_completed": hours,
        "credit_hours_remaining": max(0, TOTAL_GRADUATION_HOURS - hours),
        "total_hours_required": TOTAL_GRADUATION_HOURS,
        "gpa": gpa,
        "level": level,
        "current_year": getattr(profile, "current_year", 0) or 0,
        "current_term": getattr(profile, "current_term", "") or "",
        "attendance_rate": profile.attendance_rate,
        "semesters_completed": _derived_semesters(enrollments, profile),
        "training_done": profile.training_done,
        "training_unlocked": hours >= TRAINING_UNLOCK_HOURS,
        "passed_courses": [_course_brief(e.course) | {"grade": e.grade} for e in passed.values()],
        "failed_courses": [_course_brief(e.course) | {"grade": e.grade} for e in failed],
        "in_progress_courses": [_course_brief(e.course) for e in in_progress],
    }


def check_graduation_eligibility(db, Enrollment, profile):
    """Deterministic graduation check against the regulations."""
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    progress = get_student_progress(db, Enrollment, profile)
    hours = progress["credit_hours_completed"]
    gpa = progress["gpa"]

    spec = getattr(profile, "specialization", "undecided") or "undecided"
    grad_project_codes = [c["code"] for c in progress["passed_courses"]
                          if "Graduation Project" in c["name"]
                          and ("(II)" in c["name"] or "Part II" in c["name"])
                          and (spec == "undecided"
                               or spec in (c.get("programs") or ""))]
    checks = [
        {"requirement": "credit_hours", "ok": hours >= TOTAL_GRADUATION_HOURS,
         "detail": f"{hours}/{TOTAL_GRADUATION_HOURS} hours"},
        {"requirement": "gpa", "ok": gpa >= MIN_GRAD_GPA,
         "detail": f"GPA {gpa} (minimum {MIN_GRAD_GPA})"},
        {"requirement": "attendance", "ok": (profile.attendance_rate or 0) >= MIN_ATTENDANCE,
         "detail": f"{profile.attendance_rate}% (minimum {MIN_ATTENDANCE}%)"},
        {"requirement": "duration", "ok": progress["semesters_completed"] <= MAX_SEMESTERS,
         "detail": f"{progress['semesters_completed']}/{MAX_SEMESTERS} semesters"},
        {"requirement": "training", "ok": bool(profile.training_done),
         "detail": "mandatory training completed" if profile.training_done else "training not completed"},
        {"requirement": "graduation_project", "ok": bool(grad_project_codes),
         "detail": "graduation project passed" if grad_project_codes else "graduation project not passed"},
    ]
    can = all(c["ok"] for c in checks)
    return {
        "can_graduate": can,
        "verdict": "CAN GRADUATE" if can else "CANNOT GRADUATE YET",
        "checks": checks,
        "progress": progress,
    }


# ─── 2) validation ────────────────────────────────────────────────────────────

def check_course_eligibility(db, Course, Enrollment, profile, course_code):
    """Can the student register this course now? Checks existence, duplicates, prerequisites."""
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    course = Course.query.filter_by(code=course_code.strip().upper(), faculty=_fac(profile)).first()
    if not course:
        return {"eligible": False, "error": f"course not found: {course_code}"}

    enrollments = _user_enrollments(db, Enrollment, profile.user_id)
    hours_done, _, passed = _compute(enrollments, GRADE_POINTS)
    if course.id in passed:
        return {"eligible": False, "reason": "already_passed",
                "course": _course_brief(course),
                "grade": passed[course.id].grade}

    missing = [_course_brief(p.prereq) for p in course.prerequisites
               if p.prereq_id not in passed]
    # Graduation project (Part I) also requires 70% of hours (Student Guide p. 38)
    if "Graduation Project" in course.name and "(I)" in course.name \
            and hours_done < GRAD_PROJECT_UNLOCK_HOURS:
        missing.append({"code": "-",
                        "name": f"at least {GRAD_PROJECT_UNLOCK_HOURS} credit hours passed (70% rule)",
                        "credit_hours": 0, "level": 0, "semester": 0})
    return {
        "eligible": not missing,
        "course": _course_brief(course),
        "missing_prerequisites": missing,
        "reason": "ok" if not missing else "missing_prerequisites",
    }


def max_allowed_hours(profile, gpa, semester_type="fall"):
    """Registration load cap by CGPA and semester type (Student Guide pp. 39-40)."""
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    if semester_type == "summer":
        return SUMMER_MAX_HOURS
    if (profile.credit_hours_completed or 0) == 0:
        return REGULAR_MAX_HOURS  # new student, no CGPA yet
    if gpa > _reg.get("high_gpa_threshold", 3.0):
        return HIGH_GPA_MAX_HOURS
    if gpa >= MIN_GRAD_GPA:
        return REGULAR_MAX_HOURS
    if gpa >= 1.0:
        return PROBATION_MAX_HOURS
    return SEVERE_PROBATION_MAX_HOURS


# ─── 3) planning ──────────────────────────────────────────────────────────────

def plan_next_semester(db, Course, Enrollment, profile, semester_type="fall"):
    """
    Suggest a course load for the next semester:
    specialization track + common courses, curriculum order, prerequisites passed,
    within the GPA-based hour cap. Failed courses are suggested first (retakes).
    """
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    enrollments = _user_enrollments(db, Enrollment, profile.user_id)
    hours_done, gpa, passed = _compute(enrollments, GRADE_POINTS)
    failed = {e.course_id: e for e in enrollments if e.status == "failed"}

    cap = max_allowed_hours(profile, gpa, semester_type)
    spec = profile.specialization

    candidates = []
    q = Course.query.filter_by(faculty=_fac(profile)).order_by(Course.level, Course.semester, Course.code)
    for c in q.all():
        if spec != "undecided" and spec not in c.programs.split(","):
            continue
        if c.id in passed:
            continue
        if any(p.prereq_id not in passed for p in c.prerequisites):
            continue
        # graduation project (Part I) needs 70% of hours first
        if "Graduation Project" in c.name and "(I)" in c.name \
                and hours_done < GRAD_PROJECT_UNLOCK_HOURS:
            continue
        candidates.append(c)

    # v16: courses the student has NOT passed but cannot take yet because a
    # prerequisite is still unpassed — returned separately as "locked" so
    # the plan page can distinguish them from the open courses (the 2026-12-08
    # plan decision: open vs prerequisite-locked, clearly separated).
    locked = []
    for c in q.all():
        if spec != "undecided" and spec not in c.programs.split(","):
            continue
        if c.id in passed:
            continue
        missing = _dedup([p.prereq.code for p in c.prerequisites
                   if p.prereq_id not in passed and p.prereq])
        if missing:
            locked.append(_course_brief(c) | {
                "retake": c.id in failed, "elective": c.is_elective,
                "missing_prerequisites": missing})

    # failed (retake) courses first, then curriculum order
    candidates.sort(key=lambda c: (c.id not in failed, c.level, c.semester, c.code))

    plan, total = [], 0
    planned_ids = set()
    for c in candidates:
        if total + c.credit_hours > cap or len(plan) >= MAX_COURSES_PER_SEMESTER:
            continue
        # 0-hour remedial courses (BAS00E/BAS00M) are not part of the hour
        # plan: they are only listed when they are failed retakes.
        if c.credit_hours == 0 and c.id not in failed:
            continue
        plan.append(_course_brief(c) | {"retake": c.id in failed,
                                        "elective": c.is_elective})
        planned_ids.add(c.id)
        total += c.credit_hours

    # Review note 11: open courses that did NOT fit inside the hour cap are
    # returned separately as substitution alternatives — the student may swap
    # any planned course for one of them within the permitted hours.
    alternatives = [_course_brief(c) | {"retake": c.id in failed,
                                        "elective": c.is_elective}
                    for c in candidates
                    if c.id not in planned_ids and c.credit_hours > 0]

    return {
        "semester_type": semester_type,
        "gpa": gpa,
        "max_hours_allowed": cap,
        "max_courses_allowed": MAX_COURSES_PER_SEMESTER,
        "planned_hours": total,
        "on_probation": 0 < hours_done and gpa < MIN_GRAD_GPA,
        "courses": plan,
        "alternatives": alternatives,
        "locked": locked,
        "hours_completed_so_far": hours_done,
        "hours_remaining_after_plan": max(0, TOTAL_GRADUATION_HOURS - hours_done - total),
    }


# ─── 4) simulation ────────────────────────────────────────────────────────────

def simulate_gpa(db, Course, Enrollment, profile, planned_grades):
    """
    What-if: given planned grades [{course_code, grade}], compute the projected
    GPA / hours / level. A planned grade replaces any existing grade for that
    course (retake semantics); a planned F removes the previous pass.
    """
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    valid = set(GRADE_POINTS) | {"P"}
    for item in planned_grades:
        if item.get("grade", "").upper() not in valid:
            return {"error": f"unknown grade: {item.get('grade')}"}

    enrollments = _user_enrollments(db, Enrollment, profile.user_id)
    current_hours, current_gpa, passed = _compute(enrollments, GRADE_POINTS)

    # virtual transcript: course_id -> (points, credit_hours) for passed courses
    virtual = {cid: (e.points, e.course.credit_hours)
               for cid, e in passed.items()}
    existing_ids = {e.course_id for e in enrollments}
    # v19 comment 7: a course the student is taking THIS term
    # (status in_progress) is a first attempt of the running term — its
    # expected grade is NOT capped as a retake. The B cap still applies
    # to genuine retakes of already-graded courses.
    in_progress_ids = {e.course_id for e in enrollments
                       if e.status == "in_progress"}
    for item in planned_grades:
        c = Course.query.filter_by(code=item["course_code"].strip().upper(), faculty=_fac(profile)).first()
        if not c:
            return {"error": f"course not found: {item['course_code']}"}
        g = item["grade"].upper()
        if g in PASSING_GRADES:
            pts = GRADE_POINTS.get(g, 0.0)
            if c.id in existing_ids and c.id not in in_progress_ids:
                # any retake (after F or to improve): capped at B (3.0)
                pts = min(pts, RETAKE_MAX_POINTS)
            virtual[c.id] = (pts, c.credit_hours)
        else:
            virtual.pop(c.id, None)  # failed retake loses the previous pass

    hours = sum(h for _, h in virtual.values())
    points = sum(p * h for p, h in virtual.values())
    new_gpa = round(points / hours, 2) if hours else 0.0

    level = "freshman"
    for threshold, name in LEVEL_THRESHOLDS:
        if hours >= threshold:
            level = name
            break

    return {
        "current": {"gpa": current_gpa, "hours": current_hours},
        "projected": {"gpa": new_gpa, "hours": hours, "level": level,
                      "hours_remaining": max(0, TOTAL_GRADUATION_HOURS - hours)},
        "delta_gpa": round(new_gpa - current_gpa, 2),
        "planned_grades": planned_grades,
    }


def _is_pool_elective(course):
    """True for specialization-pool electives (choices), False for required
    courses — including university electives (GEN codes) which every student
    must take even though the catalog flags them is_elective."""
    return bool(course.is_elective) and not course.code.startswith("GEN")


def plan_graduation(db, Course, Enrollment, profile, start_semester="fall",
                    include_summer=True):
    """
    Full semester-by-semester plan until the student reaches
    TOTAL_GRADUATION_HOURS (138), built by simulating future semesters:
      * prerequisites must be passed (or planned in an earlier semester)
      * the per-semester hour cap follows the student's CURRENT CGPA
        (21/18/15/12 by the registration rules; summer is capped at 9h and
        is used for retakes / getting ahead only when include_summer)
      * failed courses are scheduled first (retakes)
      * mandatory courses come before specialization-pool electives;
        electives are only added while the 138h total is not yet reached
      * fall courses are planned in fall semesters, spring in spring
        (summer may take any retake)
      * graduation project (I) is only planned once 70% of hours (97h)
        are (virtually) passed; a training milestone is noted once the
        student passes the training unlock (63h)
    The GPA is assumed unchanged, so caps stay as they are today — the plan
    says so in `assumptions`.
    """
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    if start_semester not in ("fall", "spring"):
        start_semester = "fall"
    enrollments = _user_enrollments(db, Enrollment, profile.user_id)
    hours_done, gpa, passed = _compute(enrollments, GRADE_POINTS)
    failed_ids = {e.course_id for e in enrollments if e.status == "failed"}
    passed_ids = set(passed)
    spec = profile.specialization

    q = Course.query.filter_by(faculty=_fac(profile)).order_by(
        Course.level, Course.semester, Course.code)
    catalog = [c for c in q.all()
               if spec == "undecided" or spec in c.programs.split(",")]

    cap_regular = max_allowed_hours(profile, gpa, "fall")
    total_target = TOTAL_GRADUATION_HOURS
    semesters_done = _derived_semesters(enrollments, profile)

    virtual_passed = set(passed_ids)
    virtual_hours = hours_done
    semesters = []
    milestones = []
    training_noted = hours_done >= TRAINING_UNLOCK_HOURS
    if training_noted and not profile.training_done:
        milestones.append({"type": "training_pending",
                           "text": "التدريب الميداني متاح ليك دلوقتي (عديت 63 ساعة) ولسه مخلصتوش"})

    term_cycle = ["fall", "spring"] + (["summer"] if include_summer else [])
    # index of the starting term inside an academic year cycle fall->spring->summer
    start_idx = term_cycle.index(start_semester)
    term_no = 0
    guard = 0
    while virtual_hours < total_target and guard < MAX_SEMESTERS * 2:
        guard += 1
        term_type = term_cycle[(start_idx + term_no) % len(term_cycle)]
        term_no += 1
        if semesters_done + len(semesters) >= MAX_SEMESTERS and term_type != "summer":
            break
        cap = SUMMER_MAX_HOURS if term_type == "summer" else cap_regular
        max_courses = 3 if term_type == "summer" else MAX_COURSES_PER_SEMESTER

        candidates = []
        for c in catalog:
            if c.id in virtual_passed or c.credit_hours <= 0:
                continue  # skip 0h remedial courses — they are not part of the 138h
            if any(p.prereq_id not in virtual_passed for p in c.prerequisites):
                continue
            if "Graduation Project" in c.name and "(I)" in c.name \
                    and virtual_hours < GRAD_PROJECT_UNLOCK_HOURS:
                continue
            if term_type == "fall" and c.semester != 1:
                continue
            if term_type == "spring" and c.semester != 2:
                continue
            if term_type == "summer" and c.id not in failed_ids \
                    and virtual_hours < total_target - 18:
                # summer is mainly for retakes; allow getting ahead only
                # near the end so the plan stays realistic
                continue
            candidates.append(c)
        # failed first, then mandatory before pool electives, curriculum order
        candidates.sort(key=lambda c: (c.id not in failed_ids,
                                       _is_pool_elective(c),
                                       c.level, c.semester, c.code))
        plan, total = [], 0
        for c in candidates:
            if total + c.credit_hours > cap or len(plan) >= max_courses:
                continue
            if _is_pool_elective(c) and virtual_hours + total >= total_target:
                continue  # no elective once the 138h are covered
            if virtual_hours + total + c.credit_hours > total_target \
                    and not _is_pool_elective(c):
                # a mandatory course that overshoots the total still counts
                # (catalog totals can exceed 138 with pool choices) — skip
                # pool duplicates only; keep mandatory if nothing else fits
                pass
            plan.append(c)
            total += c.credit_hours
        if not plan:
            continue  # e.g. a summer with nothing to retake
        for c in plan:
            virtual_passed.add(c.id)
        virtual_hours += total
        semesters.append({
            "index": len(semesters) + 1,
            "term_type": term_type,
            "cap_hours": cap,
            "planned_hours": total,
            "cumulative_hours": min(virtual_hours, total_target),
            "courses": [_course_brief(c) | {"retake": c.id in failed_ids,
                                            "elective": _is_pool_elective(c)}
                        for c in plan],
        })
        if not training_noted and virtual_hours >= TRAINING_UNLOCK_HOURS:
            training_noted = True
            milestones.append({"type": "training_unlocked",
                               "after_semester": len(semesters),
                               "text": "بعد الترم ده التدريب الميداني هيبقى متاح (عديت 63 ساعة) — الأفضل يتعمل في الصيف اللي بعده"})
        if virtual_hours >= GRAD_PROJECT_UNLOCK_HOURS and not any(
                m["type"] == "grad_project_unlocked" for m in milestones):
            milestones.append({"type": "grad_project_unlocked",
                               "after_semester": len(semesters),
                               "text": "وصلت 97 ساعة (70%) — مشروع التخرج بقى متاح للتسجيل من الترم اللي بعده"})

    remaining = max(0, total_target - hours_done)
    return {
        "gpa": gpa,
        "on_probation": 0 < hours_done and gpa < MIN_GRAD_GPA,
        "cap_hours_regular": cap_regular,
        "cap_hours_summer": SUMMER_MAX_HOURS,
        "hours_completed_so_far": hours_done,
        "hours_remaining": remaining,
        "total_hours_required": total_target,
        "semesters": semesters,
        "semesters_count": len([s for s in semesters if s["term_type"] != "summer"]),
        "summers_count": len([s for s in semesters if s["term_type"] == "summer"]),
        "projected_total_hours": virtual_hours,
        "reaches_graduation": virtual_hours >= total_target,
        "training_done": bool(profile.training_done),
        "milestones": milestones,
        "assumptions": [
            "الخطة مبنية على الـ GPA الحالي — لو اتغير، سقف الساعات بيتغير",
            "المقررات الاختيارية من التخصص بتتضاف بس لحد ما توصل 138 ساعة",
        ],
    }


def early_warnings(db, Course, Enrollment, profile):
    """
    Deterministic early-warning list for the student dashboard.
    Each warning: {type, severity: high|medium|info, text (Arabic)}.
    """
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    warnings = []
    enrollments = _user_enrollments(db, Enrollment, profile.user_id)
    hours, gpa, passed = _compute(enrollments, GRADE_POINTS)
    failed = [e for e in enrollments if e.status == "failed"]
    in_progress = [e for e in enrollments if e.status == "in_progress"]

    # 1) GPA / probation risk
    if hours > 0:
        if gpa < 1.0:
            warnings.append({"type": "gpa_severe", "severity": "high",
                             "text": f"الـ GPA بتاعك {gpa} — تحت 1.0: إنذار أكاديمي شديد، وسقف تسجيلك 12 ساعة بس. لازم تراجع المرشد الأكاديمي فوراً"})
        elif gpa < MIN_GRAD_GPA:
            warnings.append({"type": "gpa_probation", "severity": "high",
                             "text": f"الـ GPA بتاعك {gpa} — تحت الحد الأدنى 2.0: انت تحت الإنذار الأكاديمي وسقف تسجيلك 15 ساعة لحد ما ترفعه"})
        elif gpa < 2.3:
            warnings.append({"type": "gpa_close", "severity": "medium",
                             "text": f"الـ GPA بتاعك {gpa} — قريب من حد الإنذار (2.0). أي ترم ضعيف هيدخلك تحت الإنذار"})

    # 2) failed courses that block other courses -> graduation delay risk
    if failed:
        all_courses = Course.query.filter_by(faculty=_fac(profile)).all()
        blockers = {}
        for c in all_courses:
            for p in c.prerequisites:
                blockers.setdefault(p.prereq_id, []).append(c)
        for e in failed:
            if not e.course:
                continue
            blocked = [c for c in blockers.get(e.course_id, [])
                       if c.id not in passed]
            if blocked:
                names = "، ".join(route_common.bidi(c.code)
                                   for c in blocked[:4])
                warnings.append({"type": "blocked_course", "severity": "high",
                                 "text": f"مقرر راسب: {route_common.bidi(f'{e.course.name} ({e.course.code})')} — مقفول عليه {len(blocked)} مقررات ({names})، وتأجيل إعادته ممكن يأخر تخرجك ترم كامل"})
            else:
                warnings.append({"type": "failed_course", "severity": "medium",
                                 "text": f"مقرر راسب: {route_common.bidi(f'{e.course.name} ({e.course.code})')} — لازم تعيده في أقرب ترم متاح فيه"})

    # 3) overload: in-progress load above the GPA cap
    if in_progress:
        load = sum(e.course.credit_hours for e in in_progress if e.course)
        cap = max_allowed_hours(profile, gpa, "fall")
        if load > cap:
            warnings.append({"type": "overload", "severity": "medium",
                             "text": f"حملك الحالي {load} ساعة وهو فوق السقف المسموح ليك ({cap} ساعة) حسب الـ GPA بتاعك"})

    # 4) attendance risk
    att = profile.attendance_rate or 0
    if att and att < MIN_ATTENDANCE:
        warnings.append({"type": "attendance", "severity": "high",
                         "text": f"نسبة حضورك {att}% — تحت الحد الأدنى {MIN_ATTENDANCE}%، وده ممكن يحرّمك من دخول الامتحان"})
    elif att and att < 85:
        warnings.append({"type": "attendance_close", "severity": "medium",
                         "text": f"نسبة حضورك {att}% — قريبة من الحد الأدنى {MIN_ATTENDANCE}%، خد بالك"})

    # 5) graduation-delay risk vs the 16-semester limit
    semesters_done = _derived_semesters(enrollments, profile)
    remaining_hours = max(0, TOTAL_GRADUATION_HOURS - hours)
    if remaining_hours > 0 and hours > 0:
        cap = max_allowed_hours(profile, gpa, "fall")
        semesters_needed = -(-remaining_hours // max(cap, 1))  # ceil
        if semesters_done + semesters_needed > MAX_SEMESTERS:
            warnings.append({"type": "delay_risk", "severity": "high",
                             "text": f"بالحمل الحالي هتحتاج حوالي {semesters_needed} ترم للي باقي، وده هيعدي الحد الأقصى {MAX_SEMESTERS} ترم — محتاج صيفي أو رفع الـ GPA عشان تزود سقف ساعاتك"})

    # 6) milestones pending
    if hours >= TRAINING_UNLOCK_HOURS and not profile.training_done:
        warnings.append({"type": "training_pending", "severity": "info",
                         "text": "التدريب الميداني متاح ليك (عديت 63 ساعة) ولسه مخلصتوش — وهو شرط للتخرج"})
    if hours >= GRAD_PROJECT_UNLOCK_HOURS:
        gp_passed = any("Graduation Project" in (e.course.name or "")
                        for e in passed.values())
        if not gp_passed:
            warnings.append({"type": "grad_project_pending", "severity": "info",
                             "text": "وصلت 97 ساعة (70%) — مشروع التخرج متاح للتسجيل، ولسه مخلصتوش"})
    return warnings


# ─── 5) specialization recommendation ────────────────────────────────────────

SPEC_AR = {"ai": "الذكاء الاصطناعي",
           "bioinformatics": "المعلوماتية الحيوية",
           "cyber_security": "الأمن السيبراني"}


def recommend_specialization(db, Course, Enrollment, profile):
    """
    Rank the real specializations (curriculum.ALL_PROGRAMS) for this student
    from their GRADED courses only — deterministic, no guessing:

      * "specific" courses: the course's programs list contains the
        specialization but is not common to all three programs
        (e.g. AI314 is ai+cyber, BIO312 is bioinformatics only).
      * "related core" courses: common courses (all three programs) that are
        DIRECT prerequisites of that specialization's specific courses
        (e.g. CSC125 -> BIO312, CSC214 -> CSC312) — derived from the catalog.
      * score = credit-hour-weighted average grade points; when both groups
        exist, specific counts 70% and related core 30%.
      * strongest relevant courses (by grade points) are returned as the
        human-readable reason. With too few graded relevant courses the
        result says so (enough_data=False, recommendation=None) instead of
        faking confidence.
    """
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    enrollments = _user_enrollments(db, Enrollment, profile.user_id)

    # Review note 9: the recommendation is offered only AFTER the student
    # finishes the second year (every level-2 course attempted, or four
    # semesters completed) — the choice is made before the third year.
    level2 = Course.query.filter_by(faculty=_fac(profile), level=2).all()
    attempted_ids = {e.course_id for e in enrollments}
    finished_level2 = bool(level2) and all(c.id in attempted_ids
                                           for c in level2)
    spec_unlock = _R.get("specialization_unlock_hours") or 0
    hours_ok = (profile.credit_hours_completed or 0) >= spec_unlock
    eligible = bool((finished_level2
                     or _derived_semesters(enrollments, profile) >= 4) and hours_ok)

    graded = [e for e in enrollments
              if e.course and e.grade in GRADE_POINTS and e.course.credit_hours > 0]

    # GEN* = university requirements (English, electives...) — they say
    # nothing about specialization aptitude, so they never count here.
    catalog = [c for c in Course.query.filter_by(faculty=_fac(profile)).all()
               if not c.code.startswith("GEN")]

    def _progs(c):
        return [p.strip() for p in (c.programs or "").split(",") if p.strip()]

    ranking = []
    for spec in ALL_PROGRAMS:
        specific = [c for c in catalog
                    if spec in _progs(c) and len(_progs(c)) < len(ALL_PROGRAMS)]
        specific_ids = {c.id for c in specific}
        catalog_ids = {c.id for c in catalog}
        related_ids = set()
        for c in specific:
            for p in c.prerequisites:
                if p.prereq_id not in specific_ids and p.prereq_id in catalog_ids:
                    related_ids.add(p.prereq_id)

        def _avg(rows):
            h = sum(e.course.credit_hours for e in rows)
            if not h:
                return None
            return sum((e.points or 0.0) * e.course.credit_hours for e in rows) / h

        spec_rows = [e for e in graded if e.course_id in specific_ids]
        rel_rows = [e for e in graded
                    if e.course_id in related_ids and e.course_id not in specific_ids]
        spec_avg, rel_avg = _avg(spec_rows), _avg(rel_rows)
        if spec_avg is not None and rel_avg is not None:
            score = round(0.7 * spec_avg + 0.3 * rel_avg, 2)
        elif spec_avg is not None:
            score = round(spec_avg, 2)
        elif rel_avg is not None:
            score = round(rel_avg, 2)
        else:
            score = None

        relevant = spec_rows + rel_rows
        if len(spec_rows) >= 2 and len(relevant) >= 3:
            confidence = "high"
        elif len(spec_rows) >= 1 or len(relevant) >= 3:
            confidence = "medium"
        elif relevant:
            confidence = "low"
        else:
            confidence = "none"

        strongest = sorted(relevant,
                           key=lambda e: ((e.points or 0.0), e.course.credit_hours),
                           reverse=True)[:3]
        strongest_out = [{"code": e.course.code, "name": e.course.name,
                          "grade": e.grade, "points": e.points,
                          "kind": "specific" if e.course_id in specific_ids else "related"}
                         for e in strongest]

        name_ar = SPEC_AR.get(spec, spec)
        if score is None:
            reason = (f"لسه مخدتش أي مواد مرتبطة بتخصص {name_ar} — "
                      f"مش هقدر أرشحه أو أبعده دلوقتي")
        else:
            strong_txt = "، ".join(
                route_common.bidi(f"{s['code']} ({s['grade']})")
                for s in strongest_out)
            reason = (f"متوسطك المرجح في مواد {name_ar}: {score} من 4.0 "
                      f"(من {len(relevant)} مواد / "
                      f"{sum(e.course.credit_hours for e in relevant)} ساعة)"
                      + (f"، وأقوى موادك فيها: {strong_txt}" if strong_txt else ""))
            if not spec_rows:
                reason += " — لاحظ إن التقدير ده مبني على مواد أساسية مرتبطة بالتخصص، لسه مخدتش مواد تخصصية نفسها"

        ranking.append({
            "specialization": spec,
            "name": SPECIALIZATIONS.get(spec, spec),
            "name_ar": name_ar,
            "score": score,
            "graded_courses": len(relevant),
            "specific_courses": len(spec_rows),
            "related_courses": len(rel_rows),
            "graded_hours": sum(e.course.credit_hours for e in relevant),
            "strongest": strongest_out,
            "confidence": confidence,
            "is_current": (profile.specialization == spec),
            "reason": reason,
        })

    ranking.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0.0)))
    top = ranking[0] if ranking else None
    enough = bool(top and top["graded_courses"] >= 3
                  and top["confidence"] in ("high", "medium"))
    if not eligible:
        # locked until the second year is finished (review note 9)
        return {
            "current_specialization": profile.specialization,
            "current_specialization_name": SPECIALIZATIONS.get(
                profile.specialization, profile.specialization),
            "ranking": ranking,
            "eligible": False,
            "enough_data": False,
            "recommendation": None,
            "note": ("يظهر ترشيح التخصص بعد إنهاء المستوى الثاني بالكامل وإتمام ساعات التخصص المطلوبة، "
                     "ليختار الطالب تخصصه قبل بدء المستوى الثالث."),
        }
    return {
        "current_specialization": profile.specialization,
        "current_specialization_name": SPECIALIZATIONS.get(
            profile.specialization, profile.specialization),
        "ranking": ranking,
        "eligible": True,
        "enough_data": enough,
        "recommendation": top["specialization"] if enough else None,
        "note": ("" if enough else
                 "البيانات لسه قليلة: درجاتك في المواد المرتبطة بالتخصصات مش كفاية "
                 "لترشيح واثق — الترتيب ده مؤشر مبدئي بس، وكمل مواد المستوى التاني "
                 "والتالت وهيبقى أوضح"),
    }


def grades_needed_for_target_gpa(db, Enrollment, profile, target_gpa, planned_hours):
    """
    What average grade points does the student need over the next `planned_hours`
    credit hours to reach `target_gpa`? Returns feasibility + required average.
    """
    _R = _rules(profile)
    TOTAL_GRADUATION_HOURS = _R["total_hours"]; MIN_GRAD_GPA = _R["min_gpa"]
    MIN_ATTENDANCE = _R["min_attendance"]; MAX_SEMESTERS = _R["max_semesters"]
    GRADE_POINTS = _R["grade_points"]; LEVEL_THRESHOLDS = _R["level_thresholds"]
    TRAINING_UNLOCK_HOURS = _R["training_unlock_hours"]
    GRAD_PROJECT_UNLOCK_HOURS = _R["grad_project_unlock_hours"]
    RETAKE_MAX_POINTS = _R["retake_max_points"]
    _reg = _R["registration"]
    REGULAR_MAX_HOURS = _reg["regular_max_hours"]
    HIGH_GPA_MAX_HOURS = _reg["high_gpa_max_hours"]
    PROBATION_MAX_HOURS = _reg["probation_max_hours"]
    SEVERE_PROBATION_MAX_HOURS = _reg["severe_probation_max_hours"]
    SUMMER_MAX_HOURS = _reg["summer_max_hours"]
    MAX_COURSES_PER_SEMESTER = _reg["max_courses"]
    PASSING_GRADES = (set(GRADE_POINTS) - {"F", "ABS", "FF"}) | {"P"}
    enrollments = _user_enrollments(db, Enrollment, profile.user_id)
    hours, gpa, _ = _compute(enrollments, GRADE_POINTS)
    needed_points = target_gpa * (hours + planned_hours) - gpa * hours
    required_avg = round(needed_points / planned_hours, 2) if planned_hours else None
    return {
        "current_gpa": gpa,
        "current_hours": hours,
        "target_gpa": target_gpa,
        "planned_hours": planned_hours,
        "required_average_points": required_avg,
        "feasible": required_avg is not None and 0 <= required_avg <= 4.0,
        "note": ("impossible even with straight A+ (4.0)" if required_avg and required_avg > 4.0
                 else "already above target" if required_avg is not None and required_avg <= 0
                 else "achievable"),
    }
