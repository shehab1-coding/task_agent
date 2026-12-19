# -*- coding: utf-8 -*-
"""Student auth: registration, login/logout, email verification —
Blueprint extracted from app.py (2026-12-11, split stage 2).
"""
import os

from flask import Blueprint, current_app, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

import faculties
from helpers import (IS_PRODUCTION, _audit, _faculty_registration_closed,
                     _login_failed, _login_lock_response, _login_succeeded,
                     _notice_page, _purge_expired_tombstones, _sha256_hex,
                     _student_branding, RESET_CODE_NEUTRAL_MSG,
                     check_password_reset_code, issue_password_reset_code,
                     mail_configured,
                     self_registration_open, send_mail, validate_email,
                     validate_password, validate_username)
from models import (DeletedAccountNotice, EmailVerificationToken,
                    RegistrationCode, StudentProfile, User, db)

bp = Blueprint("auth", __name__)

EMAIL_VERIFY_TTL_HOURS = 24

def _issue_email_verification(user_id, new_email):
    """Create a fresh verification token (older unused ones are voided).
    Returns the RAW token — only its hash is stored."""
    import secrets as _secrets
    from datetime import datetime, timedelta
    EmailVerificationToken.query.filter_by(
        user_id=user_id, used_at=None).update({"used_at": datetime.utcnow()})
    raw = _secrets.token_urlsafe(32)
    db.session.add(EmailVerificationToken(
        user_id=user_id, new_email=(new_email or "")[:160],
        token_hash=_sha256_hex(raw),
        expires_at=datetime.utcnow()
        + timedelta(hours=EMAIL_VERIFY_TTL_HOURS)))
    db.session.commit()
    return raw

def _verification_link(raw):
    base = (os.environ.get("APP_BASE_URL") or "").rstrip("/")
    if not base:
        try:
            base = request.host_url.rstrip("/")
        except Exception:
            base = "http://127.0.0.1:5000"
    return f"{base}/verify-email?token={raw}"

def _deliver_verification_email(user, email, raw):
    """Send (or honestly report) the verification message.
    Returns {"status": "sent"|"dev"|"inactive", "dev_link": str|None}."""
    link = _verification_link(raw)
    name = ""
    prof = StudentProfile.query.filter_by(user_id=user.id).first()
    if prof and prof.full_name:
        name = prof.full_name
    body = (f"مرحباً {name or user.username}،\n\n"
            "لتأكيد أن هذا البريد الإلكتروني يخصك، افتح الرابط التالي "
            f"خلال {EMAIL_VERIFY_TTL_HOURS} ساعة:\n{link}\n\n"
            "إن لم تطلب هذا التأكيد، تجاهل هذه الرسالة.\n"
            "— المرشد الأكاديمي الذكي")
    if mail_configured():
        try:
            send_mail(email, "تأكيد البريد الإلكتروني — المرشد الأكاديمي الذكي",
                      body)
            return {"status": "sent", "dev_link": None}
        except Exception as e:
            print(f"[verify] SMTP send failed: {e}", flush=True)
            return {"status": "inactive", "dev_link": None}
    if not IS_PRODUCTION:
        # DEV path (non-production only, clearly marked): the link is
        # written to a local outbox file and returned to the caller so
        # the complete flow can be exercised without an SMTP server.
        try:
            outbox = os.path.join(current_app.instance_path, "dev_outbox.log")
            with open(outbox, "a", encoding="utf-8") as f:
                f.write(f"to={email} link={link}\n")
        except Exception:
            pass
        return {"status": "dev", "dev_link": link}
    return {"status": "inactive", "dev_link": None}

def _confirm_email_token(raw):
    """Shared confirm logic. Returns (ok, message)."""
    from datetime import datetime
    if not raw:
        return False, "رابط التأكيد غير مكتمل"
    row = EmailVerificationToken.query.filter_by(
        token_hash=_sha256_hex(raw)).first()
    if not row or row.used_at is not None:
        return False, "رابط التأكيد غير صالح أو تم استخدامه من قبل"
    if row.expires_at < datetime.utcnow():
        return False, "انتهت صلاحية رابط التأكيد — اطلب رابطاً جديداً"
    profile = StudentProfile.query.filter_by(user_id=row.user_id).first()
    if not profile:
        return False, "الحساب المرتبط بهذا الرابط غير موجود"
    row.used_at = datetime.utcnow()
    profile.email = row.new_email or profile.email
    profile.email_verified = True
    db.session.commit()
    _audit("student.email_verified", target=profile.email or "",
           details="email ownership confirmed by token")
    return True, "تم تأكيد بريدك الإلكتروني بنجاح — يمكنك تسجيل الدخول الآن."

@bp.route("/api/email-verification/confirm", methods=["POST"])
def api_email_verification_confirm():
    body = request.get_json() or {}
    ok, msg = _confirm_email_token(str(body.get("token") or ""))
    return jsonify({"success": ok, "message" if ok else "error": msg}), \
        (200 if ok else 400)

@bp.route("/verify-email")
def verify_email_page():
    ok, msg = _confirm_email_token(request.args.get("token") or "")
    title = "تم تأكيد البريد الإلكتروني" if ok else "تعذّر تأكيد البريد"
    return _notice_page(title, msg)

@bp.route("/api/email-verification/resend", methods=["POST"])
def api_email_verification_resend():
    """Re-issue a verification link for an account still awaiting one
    (registration confirmation or a pending email change)."""
    body = request.get_json() or {}
    username = str(body.get("username") or "").strip()
    user = User.query.filter_by(username=username).first()
    if not user:
        return jsonify({"error": "الحساب غير موجود"}), 404
    profile = StudentProfile.query.filter_by(user_id=user.id).first()
    pending = EmailVerificationToken.query.filter_by(
        user_id=user.id, used_at=None).order_by(
        EmailVerificationToken.id.desc()).first()
    target_email = (pending.new_email if pending and pending.new_email
                    else (profile.email if profile else ""))
    if not target_email:
        return jsonify({"error": "لا يوجد بريد إلكتروني بانتظار التأكيد لهذا الحساب"}), 400
    if profile and profile.email_verified and (
            not pending or pending.new_email == profile.email):
        return jsonify({"error": "بريد هذا الحساب مؤكد بالفعل"}), 400
    raw = _issue_email_verification(user.id, target_email)
    delivery = _deliver_verification_email(user, target_email, raw)
    out = {"success": True, "verification": delivery["status"]}
    if delivery["status"] == "dev":
        out["dev_verification_link"] = delivery["dev_link"]
        out["message"] = ("وضع التطوير: لم يُرسل بريد فعلي — رابط التأكيد "
                          "متاح هنا للتجربة المحلية فقط.")
    elif delivery["status"] == "sent":
        out["message"] = "تم إرسال رابط تأكيد جديد إلى بريدك الإلكتروني."
    else:
        out["message"] = ("إرسال بريد التأكيد غير مفعّل في هذا التشغيل — "
                          "تواصل مع إدارة الكلية لتفعيل حسابك.")
    return jsonify(out)

REG_CODE_TTL_MINUTES = 10
REG_CODE_MAX_ATTEMPTS = 5
REG_CODE_COOLDOWN_SECONDS = 60


@bp.route("/api/register/send-code", methods=["POST"])
def api_register_send_code():
    """Step 1 of registration: email a 6-digit ownership code. The
    account is created only when the code is entered in the form."""
    import secrets as _secrets
    from datetime import datetime, timedelta
    if not self_registration_open():
        return jsonify({"error": "التسجيل المفتوح مقفول — ادخل بحساب الجامعة"}), 403
    body = request.get_json() or {}
    email = str(body.get("email") or "").strip().lower()
    err = validate_email(email)
    if err:
        return jsonify({"error": err}), 400
    if StudentProfile.query.filter_by(email=email).first():
        return jsonify({"error": "هذا البريد مسجل بحساب آخر"}), 400
    last = RegistrationCode.query.filter_by(email=email).order_by(
        RegistrationCode.id.desc()).first()
    if last and (datetime.utcnow() - last.created_at).total_seconds() \
            < REG_CODE_COOLDOWN_SECONDS:
        return jsonify({"error": "انتظر دقيقة قبل طلب كود جديد"}), 429
    code = f"{_secrets.randbelow(1000000):06d}"
    RegistrationCode.query.filter_by(email=email, used_at=None).update(
        {"used_at": datetime.utcnow()})
    db.session.add(RegistrationCode(
        email=email, code_hash=_sha256_hex(code),
        expires_at=datetime.utcnow()
        + timedelta(minutes=REG_CODE_TTL_MINUTES)))
    db.session.commit()
    text = (f"كود تأكيد بريدك الإلكتروني في المرشد الأكاديمي الذكي هو:\n\n"
            f"{code}\n\n"
            f"الكود صالح لمدة {REG_CODE_TTL_MINUTES} دقائق. "
            "إن لم تطلب إنشاء حساب، تجاهل هذه الرسالة.")
    if mail_configured():
        try:
            send_mail(email, "كود تأكيد البريد — المرشد الأكاديمي الذكي", text)
            return jsonify({"success": True,
                            "message": "أرسلنا كود التأكيد إلى بريدك الإلكتروني — اكتبه في خانة الكود."})
        except Exception as e:
            print(f"[reg-code] SMTP send failed: {e}", flush=True)
            return jsonify({"error": "تعذّر إرسال الكود الآن — حاول مرة أخرى بعد قليل"}), 502
    if not IS_PRODUCTION:
        return jsonify({"success": True, "dev_code": code,
                        "message": "وضع التطوير: الكود ظاهر هنا للتجربة المحلية فقط."})
    return jsonify({"error": "إرسال بريد التأكيد غير مفعّل في هذا التشغيل — تواصل مع إدارة الكلية"}), 503


def _check_registration_code(email, code):
    """(ok, error) — consumes the code on success, counts attempts."""
    from datetime import datetime
    if not code:
        return False, "اكتب كود التأكيد الذي وصلك على البريد الإلكتروني"
    row = RegistrationCode.query.filter_by(
        email=email, used_at=None).order_by(
        RegistrationCode.id.desc()).first()
    if not row:
        return False, "اطلب كود التأكيد أولاً من زر إرسال الكود"
    if row.expires_at < datetime.utcnow():
        return False, "انتهت صلاحية الكود — اطلب كوداً جديداً"
    if row.attempts >= REG_CODE_MAX_ATTEMPTS:
        return False, "محاولات كثيرة خاطئة — اطلب كوداً جديداً"
    if _sha256_hex(code) != row.code_hash:
        row.attempts += 1
        db.session.commit()
        return False, "الكود غير صحيح — تأكد منه وحاول مرة أخرى"
    row.used_at = datetime.utcnow()
    db.session.commit()
    return True, ""


@bp.route("/register", methods=["POST"])
def register():
    if not self_registration_open():
        return jsonify({"error": "التسجيل المفتوح مقفول — ادخل بحساب الجامعة"}), 403
    data     = request.get_json() or {}
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()
    name     = str(data.get("name") or "").strip()
    email    = str(data.get("email") or "").strip().lower()
    university = str(data.get("university") or "").strip()
    faculty    = str(data.get("faculty") or "").strip()

    if not username or not password:
        return jsonify({"error": "اسم المستخدم وكلمة المرور مطلوبان"}), 400
    err = (validate_username(username) or validate_password(password)
           or validate_email(email))
    if err:
        return jsonify({"error": err}), 400
    if not name:
        return jsonify({"error": "اكتب اسمك الكامل"}), 400
    # Comment 1: university and faculty must come from the system's own
    # lists — the faculty must belong to the chosen university and must
    # have a published regulation in the system.
    if not university or not faculties.university(university):
        return jsonify({"error": "اختر جامعتك من القائمة — التسجيل متاح "
                                 "فقط للجامعات الموجودة في النظام"}), 400
    if (not faculty
            or faculties.university_of_faculty(faculty) != university):
        return jsonify({"error": "اختر كليتك من كليات جامعتك الموجودة "
                                 "في النظام"}), 400
    if not faculties.has_data(faculty):
        return jsonify({"error": "هذه الكلية غير متاحة للتسجيل بعد — "
                                 "لائحتها لم تُنشر في النظام"}), 400
    if _faculty_registration_closed(faculty):
        return jsonify({"error": "التسجيل الذاتي لهذه الكلية مقفول لأنها "
                                 "مشتركة رسمياً — الدخول من منصة الجامعة"}), 403
    if User.query.filter_by(username=username).first():
        return jsonify({"error": "اسم المستخدم موجود مسبقاً"}), 400
    if StudentProfile.query.filter_by(email=email).first():
        return jsonify({"error": "هذا البريد مسجل بحساب آخر"}), 400
    ok, code_err = _check_registration_code(
        email, str(data.get("code") or "").strip())
    if not ok:
        return jsonify({"error": code_err}), 400

    new_user = User(username=username,
                    password_hash=generate_password_hash(password))
    db.session.add(new_user)
    db.session.flush()
    year = data.get("current_year")
    try:
        year = int(year) if year else 0
    except (TypeError, ValueError):
        year = 0
    profile = StudentProfile(
        user_id=new_user.id, student_id=username, full_name=name,
        faculty=faculty, email=email, email_verified=True,
        origin="self", current_year=year if 0 <= year <= 6 else 0)
    db.session.add(profile)
    db.session.commit()
    _audit("student.email_verified", target=email,
           details="email ownership confirmed by registration code")
    return jsonify({"success": True,
                    "message": "تم إنشاء حسابك وتأكيد بريدك — سجّل الدخول الآن.",
                    "username": new_user.username})


@bp.route("/login", methods=["POST"])
def login():
    _purge_expired_tombstones()
    data     = request.get_json() or {}
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()

    if not username or not password:
        return jsonify({"error": "اسم المستخدم وكلمة المرور مطلوبان"}), 400

    locked = _login_lock_response("student", username)
    if locked:
        return locked
    user = User.query.filter_by(username=username).first()
    if not user and "@" in username:
        prof = StudentProfile.query.filter_by(
            email=username.lower()).first()
        if prof:
            user = User.query.get(prof.user_id)
    if user and check_password_hash(user.password_hash, password):
        profile = StudentProfile.query.filter_by(user_id=user.id).first()
        # v19 (comment 9): a frozen official account (its faculty's
        # subscription ended, retention running) cannot log in — but
        # nothing was deleted, and reactivation restores it as it was.
        if profile and profile.account_frozen:
            return jsonify({
                "error": "حسابك مجمّد حالياً لأن اشتراك كليتك في المنصة "
                         "انتهى — تواصل مع إدارة جامعتك. حسابك وبياناتك "
                         "محفوظة ولم تُحذف.",
                "frozen": True}), 403
        # v19 (comments 1/2): a self-registered account may not log in
        # before its email ownership is verified.
        if (profile and profile.origin == "self" and profile.email
                and not profile.email_verified):
            return jsonify({
                "error": "فعّل بريدك الإلكتروني أولاً من رابط التأكيد "
                         "الذي وصلك عند التسجيل، ثم سجّل الدخول.",
                "email_unverified": True}), 403
        _login_succeeded("student", username)
        session.permanent   = True
        session["user_id"]  = user.id
        session["username"] = user.username
        session["user_sv"]  = user.session_version or 1
        return jsonify({"success": True, "message": "تم تسجيل الدخول بنجاح",
                        "username": user.username})
    # v19 (comment 3ز): the account may have been a TRIAL account deleted
    # when its faculty subscribed officially — say exactly that instead
    # of a generic wrong-credentials error. Showing the notice here IS
    # its delivery, so the minimal tombstone is purged on display.
    notice = DeletedAccountNotice.query.filter_by(
        username=username).order_by(
        DeletedAccountNotice.id.desc()).first()
    if notice:
        db.session.delete(notice)
        db.session.commit()
        return jsonify({
            "error": "حسابك التجريبي حُذف لأن كليتك اشتركت رسمياً — "
                     "الدخول الآن من منصة الجامعة",
            "trial_deleted": True}), 401
    _login_failed("student", username)
    return jsonify({"error": "اسم المستخدم أو كلمة المرور غير صحيحة"}), 401

@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True})

@bp.route("/check_auth")
def check_auth():
    if "user_id" in session:
        return jsonify({"logged_in": True, "username": session["username"],
                        "self_registration_open": self_registration_open(),
                        **_student_branding()})
    return jsonify({"logged_in": False,
                    "self_registration_open": self_registration_open(),
                    **_student_branding()})

@bp.route("/api/password-reset/send-code", methods=["POST"])
def api_password_reset_send_code():
    """Forgot password step 1: email a 6-digit code. The response is
    always the same neutral message — it never reveals whether the
    email is registered (dev mode exposes the code for local testing,
    exactly like the registration code)."""
    body = request.get_json() or {}
    email = str(body.get("email") or "").strip().lower()
    if not email or validate_email(email):
        return jsonify({"error": validate_email(email)
                        or "اكتب بريدك الإلكتروني"}), 400
    profile = StudentProfile.query.filter_by(email=email).first()
    dev_code = None
    # Official platform accounts sign in through the university; frozen
    # accounts stay frozen — no code is issued for either, and the
    # neutral response does not say so.
    if profile and (profile.origin or "") != "platform" \
            and not profile.account_frozen:
        issued = issue_password_reset_code("student", profile.user_id, email)
        if isinstance(issued, str):
            dev_code = issued
    out = {"success": True, "message": RESET_CODE_NEUTRAL_MSG}
    if dev_code:
        out["dev_code"] = dev_code
    return jsonify(out)


@bp.route("/api/password-reset/confirm", methods=["POST"])
def api_password_reset_confirm():
    """Forgot password step 2: code + new password (twice)."""
    body = request.get_json() or {}
    email = str(body.get("email") or "").strip().lower()
    new_pw = str(body.get("new_password") or "")
    confirm = str(body.get("confirm_password") or "")
    if not email or validate_email(email):
        return jsonify({"error": validate_email(email)
                        or "اكتب بريدك الإلكتروني"}), 400
    if new_pw != confirm:
        return jsonify({"error": "تأكيد كلمة المرور الجديدة غير مطابق"}), 400
    err = validate_password(new_pw)
    if err:
        return jsonify({"error": err}), 400
    profile = StudentProfile.query.filter_by(email=email).first()
    if not profile or (profile.origin or "") == "platform" \
            or profile.account_frozen:
        return jsonify({"error": "الكود غير صحيح — تأكد منه وحاول مرة أخرى"}), 400
    ok, code_err = check_password_reset_code(
        "student", profile.user_id, body.get("code"))
    if not ok:
        return jsonify({"error": code_err}), 400
    user = User.query.get(profile.user_id)
    if not user:
        return jsonify({"error": "الحساب غير موجود"}), 400
    user.password_hash = generate_password_hash(new_pw)
    # revoke every older session; the code proved email ownership
    user.session_version = (user.session_version or 1) + 1
    profile.email_verified = True
    db.session.commit()
    session.clear()
    _audit("student.password_reset", target=email,
           details="password reset by email code; sessions revoked")
    return jsonify({"success": True,
                    "message": "تم تعيين كلمة المرور الجديدة — سجّل الدخول الآن."})

