# -*- coding: utf-8 -*-
"""Public admissions/visitor advisor (item 29, 2026-12-11).

The visitor picks a university, then one of its faculties whose
regulation is in the system (dependent selection), and gets the SAME
bot behavior as a signed-in student — deterministic routes first,
Gemini for ordinary/general questions — scoped to that faculty only:
its regulation, courses, published course content and faculty
info/updates. Never any student/personal data or account tools.
Public rate/quota protection is DB-backed so it holds across workers.
"""
import os
from datetime import datetime, timedelta

from flask import Blueprint, jsonify, render_template, request

import faculties
import query_router
import route_common
import route_semantic
from helpers import _bot_chunks, _demo_content_visible, _is_gibberish, \
    _off_topic_reply, _smalltalk_reply
from models import PublicRateLimit, db

bp = Blueprint("admissions", __name__)

_FAQ_STOP = {"ايه", "اي", "في", "من", "علي", "على", "الى", "ما", "هو", "هي",
             "عايز", "عاوز", "اعرف", "قولي", "عندكم", "the", "is", "a", "an",
             "of", "what", "are", "do", "does", "i", "to", "in"}


def _visitor_options():
    """Universities -> regulation-bearing faculties only (item 28/29)."""
    out = []
    for u in faculties.universities():
        if not _demo_content_visible() and u["slug"] == "demo_university":
            continue
        facs = [{"slug": f["slug"], "name_ar": f["name_ar"],
                 "name_en": f["name_en"]}
                for f in u["faculties"]
                if faculties.has_data(f["slug"])
                and (_demo_content_visible()
                     or not f["slug"].startswith("demo_"))]
        if facs:
            out.append({"slug": u["slug"], "name_ar": u["name_ar"],
                        "name_en": u["name_en"], "faculties": facs})
    return out


def _faq_match(message, faculty):
    """Best FAQ entry of THIS faculty, read fresh from disk every call —
    no stale per-process cache (item 29)."""
    q_tokens = {t for t in faculties._tokens(message or "")
                if t not in _FAQ_STOP}
    if not q_tokens:
        return None
    best, best_score = None, 0.0
    for entry in route_semantic.faq_entries(faculty):
        for variant in entry.get("q", []):
            v_tokens = {t for t in faculties._tokens(variant)
                        if t not in _FAQ_STOP}
            if not v_tokens:
                continue
            overlap = len(q_tokens & v_tokens)
            if not overlap:
                continue
            score = overlap / max(1, min(len(q_tokens), len(v_tokens)))
            if score > best_score:
                best, best_score = entry, score
    if best and best_score >= 0.6:
        return best
    return None


def _rate_ok(key, limit, window):
    """DB-backed fixed-window counter. True when under the limit."""
    now = datetime.utcnow()
    if window == "hour":
        start = now.replace(minute=0, second=0, microsecond=0)
    else:
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        row = PublicRateLimit.query.filter_by(
            key=key, window_start=start).first()
        if row is None:
            row = PublicRateLimit(key=key, window_start=start, count=0)
            db.session.add(row)
            db.session.flush()
        if (row.count or 0) >= limit:
            db.session.rollback()
            return False
        row.count = (row.count or 0) + 1
        # opportunistic cleanup of old windows
        PublicRateLimit.query.filter(
            PublicRateLimit.window_start < now - timedelta(days=2)
        ).delete(synchronize_session=False)
        db.session.commit()
        return True
    except Exception as e:
        db.session.rollback()
        print(f"[visitor] rate limit check failed: {e}", flush=True)
        return True


@bp.route("/admissions")
def admissions_page():
    return render_template("admissions.html",
                           universities=_visitor_options())


@bp.route("/api/admissions/options")
def admissions_options():
    return jsonify({"success": True, "universities": _visitor_options()})


@bp.route("/api/admissions/chat", methods=["POST"])
def admissions_chat():
    data = request.get_json() or {}
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "اكتب سؤالك الأول"}), 400
    if len(message) > 500:
        message = message[:500]
    university = str(data.get("university") or "").strip()
    faculty = str(data.get("faculty") or "").strip()
    # Backward-compatible default only when exactly one choice exists.
    options = _visitor_options()
    if not faculty and len(options) == 1 and \
            len(options[0]["faculties"]) == 1:
        university = options[0]["slug"]
        faculty = options[0]["faculties"][0]["slug"]
    if not university or not faculties.university(university):
        return jsonify({"error": "اختر الجامعة أولاً"}), 400
    if faculty not in faculties.faculties_of_university(university) or \
            not faculties.has_data(faculty):
        return jsonify({"error": "اختر كلية تابعة للجامعة المختارة "
                                 "ولائحتها موجودة في النظام"}), 400

    ip = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() \
        or request.remote_addr or "unknown"
    chat_limit = int(os.environ.get("VISITOR_CHAT_PER_HOUR", "60"))
    if not _rate_ok(f"visitor:chat:{ip}", chat_limit, "hour"):
        return jsonify({"error": "وصلت للحد المسموح من الأسئلة مؤقتاً — "
                                 "حاول مرة أخرى بعد قليل"}), 429

    lang = route_common.detect_lang(message)
    if route_common.is_personal(message):
        return jsonify({"reply": "دي صفحة للزوار اللي بيفكروا يقدموا على "
                                 "الكلية، ومفيهاش أي بيانات طلاب. لو انت "
                                 "طالب مسجل، سجل دخولك في المرشد الأساسي "
                                 "وهيشوف درجاتك وخطتك.",
                        "route": "admissions"})
    smalltalk = _smalltalk_reply(message)
    if smalltalk:
        return jsonify({"reply": smalltalk, "route": "greeting"})
    off_topic = _off_topic_reply(message, lang=data.get("lang") or lang,
                                 visitor=True)
    if off_topic:
        return jsonify({"reply": off_topic, "route": "scope"})
    if _is_gibberish(message):
        return jsonify({"reply": "قصدك إيه؟ ممكن توضح سؤالك؟",
                        "route": "clarify"})
    # Deterministic routes first (like the student bot): a clear
    # regulation question must not be captured by a loose FAQ overlap
    # (e.g. «كام ساعة التخرج؟» matching the graduation-project FAQ).
    routed = None
    try:
        routed = query_router.route(
            message, faculty, student=None,
            extra_chunks=_bot_chunks(faculty),
            history=data.get("history") if isinstance(
                data.get("history"), list) else None)
    except Exception as e:
        print(f"[admissions] router failed: {e}", flush=True)
    if routed:
        return jsonify({"reply": routed["reply"],
                        "route": routed["route"]})
    hit = _faq_match(message, faculty)
    if hit:
        return jsonify({"reply": hit.get("en" if lang == "en" else "ar")
                        or hit.get("ar", ""), "route": "semantic"})

    # Like the normal bot: Gemini for ordinary/general questions, with
    # public quota protection (per-IP hourly + global daily).
    gemini_ip_limit = int(os.environ.get("VISITOR_GEMINI_PER_HOUR", "15"))
    gemini_day_limit = int(os.environ.get("VISITOR_GEMINI_PER_DAY", "300"))
    if not _rate_ok(f"visitor:gemini:{ip}", gemini_ip_limit, "hour") or \
            not _rate_ok("visitor:gemini:global", gemini_day_limit, "day"):
        return jsonify({"reply": "وصلت للحد المسموح من الأسئلة المفتوحة "
                                 "مؤقتاً — جرّب سؤالاً محدداً عن اللائحة "
                                 "أو التخصصات أو ساعات التخرج.",
                        "route": "rate_limited"}), 429
    try:
        from blueprints.chat import visitor_reply
        reply = visitor_reply(message, faculty,
                              history=data.get("history"),
                              lang=data.get("lang"))
    except Exception as e:
        print(f"[admissions] visitor gemini failed: {e}", flush=True)
        reply = None
    if reply:
        return jsonify({"reply": reply, "route": "gemini"})
    rules = faculties.academic_rules(faculty)
    return jsonify({"reply": "أقدر أجاوبك على أسئلة عن "
                             f"{faculties.display_name(faculty)}: تخصصاتها، "
                             "نظام الساعات المعتمدة، إجمالي ساعات التخرج "
                             f"({rules['total_hours']} ساعة)، التخصص بيبدأ "
                             "إمتى، وشروط التخرج. جرّب تسأل: «ايه "
                             "التخصصات الموجودة؟» أو «كام ساعة التخرج؟»",
                    "route": "admissions"})
