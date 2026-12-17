# -*- coding: utf-8 -*-
"""University-platform integration endpoints (sync + signed launch) —
Blueprint extracted from app.py (2026-12-11, split stage 4).
"""
import base64
import hashlib
import hmac as _hmac
import json
import threading

from flask import Blueprint, jsonify, redirect, request, session

import faculties
from data_import import _IMPORT_APPLIERS, _IMPORT_VALIDATORS
from helpers import (PLATFORM_NOT_CONNECTED_MSG, _notice_page,
                     recalculate_progress)
from models import (FacultySubscription, LaunchNonce, PlatformConnection,
                    StudentProfile, SyncLog, User, db)

bp = Blueprint("platform", __name__)

def _hash_api_key(key):
    return hashlib.sha256((key or "").encode("utf-8")).hexdigest()

def _connection_by_key():
    """The active PlatformConnection matching the X-Platform-Key header."""
    key = request.headers.get("X-Platform-Key") or ""
    if not key:
        auth = request.headers.get("Authorization") or ""
        if auth.startswith("Bearer "):
            key = auth[7:].strip()
    if not key:
        return None
    digest = _hash_api_key(key)
    conn = PlatformConnection.query.filter_by(api_key_hash=digest).first()
    if conn and conn.is_active and _hmac.compare_digest(
            conn.api_key_hash, digest):
        return conn
    return None

_SYNC_LOCK = threading.Lock()

@bp.route("/api/platform/sync", methods=["POST"])
def api_platform_sync():
    # Serialized: two overlapping pushes (e.g. a platform retrying after a
    # slow first sync) must never race each other's upserts into unique-
    # constraint collisions — the second one simply updates what the
    # first created.
    with _SYNC_LOCK:
        return _api_platform_sync_impl()

def _api_platform_sync_impl():
    """Authenticated data push from a university platform. Runs the SAME
    validators/appliers as the file-import pipeline, with the university
    fixed server-side from the connection (rows can never cross into
    another university or an unlisted faculty — they become error rows)."""
    conn = _connection_by_key()
    if conn is None:
        return jsonify({"success": False,
                        "error": "مفتاح اتصال غير صحيح أو الاتصال غير مفعّل"}), 401
    body = request.get_json(silent=True) or {}
    stage = str(body.get("stage") or "commit").strip().lower()
    if stage not in ("preview", "commit"):
        stage = "commit"
    datasets = {}
    if isinstance(body.get("datasets"), dict):
        datasets = body["datasets"]
    elif body.get("kind"):
        datasets = {str(body.get("kind")): body.get("rows") or []}
    if not datasets:
        return jsonify({"success": False,
                        "error": "لا توجد بيانات في الطلب"}), 400
    uni = conn.university
    allowed = set(faculties.faculties_of_university(uni))
    # v19 (comment 9): a faculty in post-subscription RETENTION is frozen —
    # its rows are refused here (they surface as error rows) even when the
    # university's connection still serves other faculties.
    for sub in FacultySubscription.query.filter_by(
            university=uni, status="retention").all():
        allowed.discard(sub.faculty)
    results = {}
    for kind, raw_rows in datasets.items():
        if kind not in _IMPORT_VALIDATORS:
            return jsonify({"success": False,
                            "error": f"نوع بيانات غير معروف: {kind}"}), 400
        rows = []
        for i, r in enumerate(raw_rows or [], start=2):
            if not isinstance(r, dict):
                continue
            rows.append((i, {k: ("" if v is None else str(v))
                             for k, v in r.items()}))
        actions, errors, skipped = _IMPORT_VALIDATORS[kind](rows, uni,
                                                             allowed)
        applied = None
        if stage == "commit":
            applied = _IMPORT_APPLIERS[kind](actions, uni)
            db.session.commit()
        results[kind] = {"valid_rows": len(actions),
                         "error_rows": len(errors),
                         "skipped": skipped,
                         "errors": errors[:50],
                         "applied": applied}
        db.session.add(SyncLog(
            university=uni, kind=kind, stage=stage,
            valid_rows=len(actions), error_rows=len(errors),
            applied=json.dumps(applied or {})))
        db.session.commit()
    return jsonify({"success": True, "university": uni, "stage": stage,
                    "results": results})

@bp.route("/platform/launch")
def platform_launch():
    """Receive a student arriving from his university platform. The token
    is HMAC-signed by the platform with the shared launch secret and
    carries (university, student_id, timestamp, nonce): expired, replayed
    or tampered tokens are rejected, and NO session is created unless the
    student resolves inside that university. No password ever crosses."""
    from datetime import datetime, timedelta as _td
    token = str(request.args.get("token") or "")
    payload_b64, _, sig = token.partition(".")
    if not payload_b64 or not sig:
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            "رابط الدخول غير مكتمل — حاول مرة أخرى من منصة الجامعة."), 400
    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except Exception:
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            "رابط الدخول غير صالح."), 400
    uni = str(payload.get("university") or "")
    sid = str(payload.get("student_id") or "")
    ts = payload.get("ts") or 0
    nonce = str(payload.get("nonce") or "")
    conn = PlatformConnection.query.filter_by(university=uni).first()
    if not conn or not conn.is_active or not conn.launch_secret:
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            PLATFORM_NOT_CONNECTED_MSG), 403
    expected = _hmac.new(conn.launch_secret.encode("utf-8"),
                         payload_b64.encode("ascii"),
                         hashlib.sha256).hexdigest()
    if not _hmac.compare_digest(expected, sig):
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            "توقيع رابط الدخول غير صحيح."), 403
    now = datetime.utcnow()
    try:
        issued = datetime.utcfromtimestamp(int(ts))
    except Exception:
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            "رابط الدخول غير صالح."), 400
    if abs((now - issued).total_seconds()) > 300:
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            "انتهت صلاحية رابط الدخول — حاول مرة أخرى من منصة الجامعة."), 403
    if not nonce or LaunchNonce.query.filter_by(nonce=nonce).first():
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            "رابط الدخول مستخدم من قبل — حاول مرة أخرى من منصة الجامعة."), 403
    db.session.add(LaunchNonce(nonce=nonce, university=uni,
                               expires_at=now + _td(minutes=10)))
    LaunchNonce.query.filter(LaunchNonce.expires_at.isnot(None),
                             LaunchNonce.expires_at < now).delete(
                                 synchronize_session=False)
    db.session.commit()
    allowed = set(faculties.faculties_of_university(uni))
    profile = (StudentProfile.query
               .filter(StudentProfile.student_id == sid,
                       StudentProfile.faculty.in_(allowed or {""}))
               .first())
    if not profile:
        return _notice_page(
            "تعذر الدخول بحساب الجامعة",
            "بيانات هذا الطالب غير موجودة في المرشد الأكاديمي بعد — يجب أن "
            "تُزامَن بيانات المنصة إلى المرشد أولاً."), 404
    if profile.account_frozen:
        # v19 (comment 9): the faculty's subscription ended — the account
        # is frozen for the retention window, not deleted.
        return _notice_page(
            "الحساب مجمّد مؤقتاً",
            "اشتراك كليتك في المرشد الأكاديمي انتهى وحسابك مجمّد خلال "
            "فترة الاحتفاظ بالبيانات — تواصل مع إدارة جامعتك."), 403
    user = User.query.get(profile.user_id)
    if not user:
        return _notice_page("تعذر الدخول بحساب الجامعة",
                            "حساب الطالب غير موجود في المرشد."), 404
    session.permanent = True
    session["user_id"] = user.id
    session["username"] = user.username
    recalculate_progress(user.id)
    return redirect("/")

@bp.route("/auth/platform/start")
def auth_platform_start():
    """The «الدخول بحساب الجامعة» entry: sends the student to the
    configured platform's own login page. With no connection configured it
    stays honestly inert (note 13/14) — no session, just the notice."""
    conns = [c for c in PlatformConnection.query.filter_by(
        is_active=True).all() if c.platform_url and c.launch_secret]
    if not conns:
        return _notice_page("الدخول بحساب الجامعة",
                            PLATFORM_NOT_CONNECTED_MSG)
    if len(conns) == 1:
        return redirect(conns[0].platform_url.rstrip("/")
                        + "/advisor-login")
    items = "".join(
        "<p><a href='" + c.platform_url.rstrip("/") + "/advisor-login'>"
        + "منصة " + (faculties.university_name(c.university)
                     or c.university) + "</a></p>"
        for c in conns)
    return _notice_page("اختر جامعتك", items)
