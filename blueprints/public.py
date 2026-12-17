# -*- coding: utf-8 -*-
"""Public pages + read-only public APIs — Blueprint extracted from
app.py (2026-12-11, split stage 1).
"""
import os

from flask import (Blueprint, current_app, jsonify, render_template,
                   request, send_from_directory, session)

import faculties
from helpers import (DEMO_UNIVERSITY_SLUG, _demo_content_visible,
                     _faculty_registration_closed, _student_branding,
                     connected_platforms, get_or_create_profile,
                     self_registration_open)
from models import Course, Enrollment, PlatformConnection, db

bp = Blueprint("public", __name__)

@bp.route("/health")
def health():
    """Liveness + DB connectivity for load balancers / deploy platforms.
    Returns no application data."""
    try:
        from sqlalchemy import text as _sa_text
        db.session.execute(_sa_text("SELECT 1"))
        return jsonify({"status": "ok", "db": "ok"})
    except Exception:
        return jsonify({"status": "error", "db": "unreachable"}), 503

@bp.route("/api/access-policy")
def access_policy():
    """Public read of the entry policy — the student login page uses it to
    show/hide the self-registration form and explain the closed mode.
    v16: university_login_available is true only when a platform connection
    is actually configured AND has a platform URL to send students to."""
    conns = [c for c in PlatformConnection.query.filter_by(
        is_active=True).all() if c.platform_url]
    return jsonify({"success": True,
                    "self_registration_open": self_registration_open(),
                    "university_login_available": bool(conns),
                    "connected_platforms": connected_platforms()})


def _registration_options():
    """Comment 1: only universities/faculties ALREADY in the system, and a
    faculty is offered only when it has a published regulation (has_data —
    a bare shell from comment 4 stays invisible) and its registration is
    not closed by a subscription (comments 3/9)."""
    out = []
    for u in faculties.universities():
        if not _demo_content_visible() and u["slug"] == DEMO_UNIVERSITY_SLUG:
            continue
        facs = [{"slug": f["slug"], "name_ar": f["name_ar"],
                 "name_en": f["name_en"]}
                for f in u["faculties"]
                if faculties.has_data(f["slug"])
                and (_demo_content_visible()
                     or not f["slug"].startswith("demo_"))
                and not _faculty_registration_closed(f["slug"])]
        if facs:
            out.append({"slug": u["slug"], "name_ar": u["name_ar"],
                        "name_en": u["name_en"], "faculties": facs})
    return out

@bp.route("/api/registration-options")
def api_registration_options():
    """Public: the exact lists the registration form may offer (comment 1).
    No free typing anywhere — the server re-validates the same lists."""
    return jsonify({"success": True,
                    "self_registration_open": self_registration_open(),
                    "universities": _registration_options()})


@bp.route("/api/branding")
def api_branding():
    """Public: dynamic branding for the current visitor (note 1)."""
    return jsonify({"success": True, **_student_branding()})

@bp.route("/api/courses")
def api_courses():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401
    level = request.args.get("level", type=int)
    profile = get_or_create_profile(session["user_id"])
    # Item 18/22: a student can never browse another faculty by adding a
    # query parameter, and once a specialization is recorded the course
    # pool is that specialization only (plus common/empty-program rows).
    fac = profile.faculty or ""
    recorded_spec = (profile.specialization or "").strip()
    if recorded_spec and recorded_spec != "undecided":
        spec = recorded_spec
    else:
        spec = request.args.get("specialization", "").strip()
    q = Course.query.filter_by(faculty=fac)
    if level:
        q = q.filter_by(level=level)
    courses = q.order_by(Course.level, Course.semester, Course.code).all()
    if spec:
        def _belongs(course):
            programs = [x.strip() for x in (course.programs or "").split(",") if x.strip()]
            return not programs or spec in programs
        courses = [c for c in courses if _belongs(c)]
    if request.args.get("whatif"):
        # v19 comment 7 (supersedes review note 10): the what-if pool is
        # ONLY the student's CURRENT-TERM registered courses — the ones
        # he is taking right now (trial: picked in the journey; official:
        # his current-term platform enrollments). No past courses, no
        # future courses, no retakes in the simulation.
        enrollments = Enrollment.query.filter_by(
            user_id=session["user_id"], status="in_progress").all()
        current_ids = {e.course_id for e in enrollments}
        out = []
        for c in courses:
            if c.id not in current_ids:
                continue
            d = c.to_dict()
            d["failed_before"] = False
            out.append(d)
        return jsonify({"success": True, "count": len(out), "courses": out})
    return jsonify({"success": True, "count": len(courses),
                    "courses": [c.to_dict() for c in courses]})

@bp.route("/api/faculties")
def api_faculties():
    items = [{"slug": f["slug"], "name_ar": f["name_ar"], "name_en": f["name_en"],
              "has_data": f["status"] == "active"} for f in faculties._faculties.values()]
    items.sort(key=lambda f: (not f["has_data"], f["name_ar"]))
    return jsonify({"success": True, "faculties": items})

@bp.route("/")
def index():
    return render_template("index.html")

@bp.route("/<path:path>")
def serve_static(path):
    return send_from_directory(current_app.static_folder, path)
