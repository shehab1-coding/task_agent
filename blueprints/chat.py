# -*- coding: utf-8 -*-
"""Chat brain wiring: Gemini setup, routing layers, conversation
context/memory, /chat + /get_chats — Blueprint extracted from app.py
(2026-12-11, split stage 4).
"""
import hashlib
import os
import re
import time

from flask import (Blueprint, g, has_request_context, jsonify,
                   request, session)
from google import genai
from google.genai import types as genai_types

import agent_brain
import faculties
import query_router
import route_common
import route_lookup
import route_semantic
from helpers import (CLARIFY_REPLY, _attendance_rows, _bot_chunks,
                     _is_gibberish, _names_a_course, _off_topic_reply,
                     _smalltalk_reply,
                     _student_dates, get_or_create_profile)
from models import (AdminData, Chat, ConversationSummary, Course,
                    CourseContent, Enrollment, MemoryNote, QuizGrade,
                    UnmatchedQuestion, db)

bp = Blueprint("chat", __name__)

def _record_unmatched(user_id, faculty, message, route="gemini"):
    """Save a fall-through question for the admin learning loop (never breaks chat)."""
    try:
        msg = " ".join((message or "").split())[:500]
        if not msg or not faculty:
            return
        norm_msg = route_common.norm(msg)
        for row in UnmatchedQuestion.query.filter_by(status="pending", faculty=faculty).all():
            if route_common.norm(row.message) == norm_msg:
                return                      # already waiting for review
        db.session.add(UnmatchedQuestion(user_id=user_id, faculty=faculty,
                                         message=msg, route=route))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"[unmatched] could not record: {e}", flush=True)

ENV_KEYS    = os.environ.get("GEMINI_API_KEYS", "").split(",")

API_KEYS    = [k.strip() for k in ENV_KEYS if k.strip()]

MODEL_VERSIONS = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
]

model_idx = 0

GENAI_TIMEOUT = 25  # seconds max per Gemini attempt - rotate fast on overload

TOTAL_CHAT_BUDGET = 180  # seconds max for one /chat request (all retries + models)

GENAI_RETRY = genai_types.HttpRetryOptions(
    attempts=3, initial_delay=1.0, max_delay=3.0, exp_base=2.0)

def get_university_rules(slug):
    r = faculties.rules(slug)
    if not r:
        return ""
    lines = [f"{faculties.display_name(slug)} - Graduation Requirements:"]
    if r.get("total_hours"):     lines.append(f"- Total credit hours required: {r['total_hours']}")
    if r.get("min_gpa"):         lines.append(f"- Minimum GPA: {r['min_gpa']} (on a 4.0 scale)")
    if r.get("min_attendance"):  lines.append(f"- Minimum attendance rate: {r['min_attendance']}%")
    if r.get("max_semesters"):   lines.append(f"- Maximum study duration: {r['max_semesters']} semesters")
    lines += ["- Students must pass all core/mandatory courses",
              "- Students on academic probation must achieve GPA >= 2.0 next semester",
              f"- A student fails a course if attendance drops below {r.get('min_attendance', 75)}%",
              "- Failed courses can be retaken (counted toward max duration)"]
    return "\n".join(lines)

GENERAL_INSTRUCTION = """You are a professional academic advisor chatbot. The student has not told you their faculty yet, and you do NOT know which university they belong to — never name or assume any specific university.
Reply briefly and directly in the student's language (clear Egyptian Arabic when they write Arabic). Use a formal, respectful academic-advisor tone: no endearments, no religious or emotional phrases, and no greeting unless the student greeted you first.
Do NOT state any fact about this student's courses, credit hours, regulations, registration or grades: you do not know their faculty. Useful ordinary questions related to study, university life, specialization, study skills, career future, or general scientific concepts (what machine learning is, differences between concepts, how to study, job-market direction) you MAY answer naturally, briefly and formally from your own knowledge, even when they are not in the regulation. Topics wholly outside study and university life (clothing, fashion, appearance, relationships, entertainment) must NOT be answered: briefly and formally apologise that you are an academic advisor and can help with study, regulations, courses and the study plan. Never comment on the student's appearance or clothing, and never use phrases such as «معاكي دايماً», «يسعدني أرد عليكي في أي حاجة», «يا حبيبتي» or «جزاك الله خيراً على سؤالك», or English equivalents.
If they ask about those things, ask which faculty they are in.
If the student's message is unclear or unintelligible, do NOT guess a topic and do NOT answer a question they did not ask: politely ask them to clarify what they mean (in their language, e.g. "قصدك إيه؟ ممكن توضح سؤالك؟").
No markdown, no bullet points, no lists. Answer the question directly without filler, repeated information, or a closing referral unless the information is genuinely unavailable or needs an administrative decision.
If the message contains more than one question, answer EVERY question in it, each under its own short heading — never answer only the last one."""

def _lang_instruction(lang):
    if lang == "en":
        return ("\n=== REPLY LANGUAGE ===\nThe user chose English in the interface: "
                "reply in English (course names/codes stay as they are).")
    if lang == "ar":
        return ("\n=== REPLY LANGUAGE ===\nالمستخدم اختار العربية في الواجهة: "
                "رد بالعربية (أسماء المواد وأكوادها كما هي).")
    return ""

def get_system_instruction(faculty_slug=None, university_name=None, lang=None):
    if not faculty_slug:
        return GENERAL_INSTRUCTION + _lang_instruction(lang)
    admin_text = ""
    try:
        rows = (AdminData.query.filter_by(faculty=faculty_slug)
                .order_by(AdminData.created_at.asc()).all())
        if rows:
            admin_text = "\n=== ADMIN UPDATED INFORMATION (PRIORITIZE THIS) ===\n"
            for row in rows:
                admin_text += f"- {row.key}: {row.value}\n"
    except Exception:
        pass

    fac_name = faculties.get(faculty_slug)["name_en"] if faculties.get(faculty_slug) else "the student's faculty"
    uni_name = university_name or faculties.university_name(
        faculties.university_of_faculty(faculty_slug)) or "the student's university"
    return f"""You are a professional academic advisor for {uni_name}, currently helping a student of {fac_name}.
Answer ONLY about this faculty. Never mix in rules, courses or numbers of another faculty.
You have access to the following university knowledge base and rules.
=== UNIVERSITY KNOWLEDGE BASE ===
{faculties.knowledge(faculty_slug)}
{admin_text}
=== GRADUATION RULES ===
{get_university_rules(faculty_slug)}
=== YOUR BEHAVIOR ===
1. You must first ALWAYS check if the answer exists in the UNIVERSITY KNOWLEDGE BASE or GRADUATION RULES.
2. IF the answer depends on the provided university rules or context, provide the rule directly in conversational human text.
3. Ordinary conversation and useful questions related to study, university life, specialization, study skills, career future, feelings about study, and general guidance: reply naturally, briefly, respectfully and professionally, even when the answer is not in the regulation. Do not use endearments, religious phrases, emotional familiarity, or a greeting unless the student greeted you first. General scientific concepts related to the student's studies (what machine learning is, how a concept works, differences between concepts) you MAY explain from your own knowledge. Topics wholly outside study and university life (clothing, fashion, appearance, relationships, entertainment) must NOT be answered: briefly and formally apologise that you are an academic advisor and can help with study, regulations, courses and the study plan. Never comment on the student's appearance or clothing. Published course-content passages provided to you are the faculty's own material for course content — prefer them. But faculty/regulation facts and numbers (hours, prerequisites, deadlines, registration rules, fees) come ONLY from the provided data — if a regulation fact is not in the data given to you, say plainly that it is not available in the data here; mention student affairs or the academic advisor only when the missing information or an administrative decision genuinely requires them, never as a routine closing line. Never invent a number, a rule, a course or a deadline.
4. DO NOT use any markdown formatting (no asterisks **, no hash #). DO NOT use bullet points or numbered lists.
5. DO NOT output any code or JSON. Be concise and direct: answer first, add only necessary explanation, and never repeat the same rule or fact in one reply.
6. If the student shares their academic data (credit hours, GPA, attendance), calculate their eligibility naturally in conversation and prefix with "📊 (تحليل البيانات): ".
7. Respond in the same language the student uses (Arabic or English), in a formal, respectful academic tone. Never use phrases such as «يا حبيبتي», «جزاك الله خيراً على سؤالك», «حاسس بيكي», «معاكي دايماً» or «يسعدني أرد عليكي في أي حاجة», or their English equivalents.
8. FORMATTING with English course names/codes inside Arabic replies: never embed several English names in one Arabic sentence (it renders scrambled). Put each fact on its own line with a short Arabic label, e.g. «المقرر: <English name> (<code>)» then «عدد الساعات: 3» then «المتطلب السابق: <code> — <English name>», and list multiple courses one per line. This labelled-lines format is the one exception to rule 4's no-lists rule.
9. If the student's message contains more than one question, answer EVERY question in it, each under its own short heading in order — never answer only the last one and never drop a question. Use at most one brief greeting for the whole reply, do not greet again under each heading, and do not repeat a fact already stated for another part.
10. Short follow-ups («طب والتانية؟», «والمادة دي؟») refer to the conversation above: resolve them from the history and answer directly. Only when a message is truly unintelligible even with the history, politely ask the student to clarify (e.g. "قصدك إيه؟ ممكن توضح سؤالك؟"). Never ask for clarification when the history makes the meaning clear.""" + _lang_instruction(lang)

def _gemini_client():
    """(client, model_name) for the current key/model rotation slot."""
    if not API_KEYS:
        raise ValueError("No API keys configured.")
    k_idx = (model_idx // len(MODEL_VERSIONS)) % len(API_KEYS)
    m_idx = model_idx % len(MODEL_VERSIONS)
    return genai.Client(api_key=API_KEYS[k_idx]), MODEL_VERSIONS[m_idx]

def get_next_model(faculty_slug=None):
    # Kept for the retry path: validates a client can be built for the
    # current rotation slot and returns it. Callers that need a reply use
    # _gemini_client() / agent_brain directly.
    client, _name = _gemini_client()
    return client

try:
    model = get_next_model()
except Exception as e:
    print(f"Warning: Could not initialize Gemini model: {e}")
    model = None

response_cache = {}

chat_sessions  = {}

def _cache_key(faculty_slug, message, user_id=None):
    """Replies can contain the student's own numbers, so the cache is per user."""
    return (faculty_slug, user_id, message.strip().lower())

def _data_version(faculty_slug):
    """Fingerprint of the faculty's published bot data (faculty info +
    course content) so a publish/update immediately invalidates cached
    Gemini replies in this worker (item 23 propagation)."""
    if not faculty_slug:
        return ""
    try:
        a = AdminData.query.filter_by(faculty=faculty_slug).count()
        a_max = db.session.query(db.func.max(AdminData.id)).filter(
            AdminData.faculty == faculty_slug).scalar() or 0
        c = CourseContent.query.filter_by(
            faculty=faculty_slug, status="published").count()
        c_max = db.session.query(db.func.max(CourseContent.updated_at)).filter(
            CourseContent.faculty == faculty_slug,
            CourseContent.status == "published").scalar()
        knowledge = faculties.knowledge(faculty_slug) or ""
        faq_path = os.path.join(os.path.dirname(os.path.abspath(
            faculties.__file__)), faculty_slug, "faq.json")
        faq_sig = ""
        try:
            st = os.stat(faq_path)
            faq_sig = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            pass
        ksig = hashlib.sha256(knowledge.encode("utf-8")).hexdigest()[:16]
        return f"{a}:{a_max}:{c}:{c_max}:{ksig}:{faq_sig}"
    except Exception:
        return ""

def visitor_reply(message, faculty_slug, history=None, lang=None):
    """Item 29: the visitor bot behaves like the normal bot — same system
    instruction and retrieved faculty data, Gemini for ordinary/general
    questions — but with NO student record, memory or tools, scoped to
    the visitor's selected faculty. Returns reply text or None when
    Gemini is unavailable (caller then answers honestly)."""
    if not API_KEYS or not faculty_slug:
        return None
    try:
        client, model_name = _gemini_client()
        hist = []
        for turn in (history or [])[-6:]:
            if isinstance(turn, dict) and turn.get("user") and turn.get("bot"):
                hist.append(genai_types.Content(
                    role="user", parts=[genai_types.Part(text=str(turn["user"])[:500])]))
                hist.append(genai_types.Content(
                    role="model", parts=[genai_types.Part(text=str(turn["bot"])[:1000])]))
        instruction = (
            get_system_instruction(faculty_slug, lang=lang)
            + route_semantic.context_for(message, faculty_slug,
                                         _bot_chunks(faculty_slug))
            + "\n=== VISITOR MODE ===\nYou are answering a public visitor "
              "asking about this faculty and admission. You have NO student "
              "record and must never invent or reveal personal data. If he "
              "asks about his own grades/plan, tell him to sign in as a "
              "student. Faculty facts come only from the provided data; "
              "useful questions about study, specialization, study skills, "
              "career future and general scientific concepts may be "
              "explained "
              "normally. Topics wholly outside study and university life "
              "(clothing, fashion, appearance, relationships, "
              "entertainment) must NOT be answered: briefly and formally "
              "apologise that you are an academic advisor and can help "
              "with this faculty's courses, regulations and admission. "
              "Never use endearments or comment on appearance/clothing.")
        chat = client.chats.create(
            model=model_name,
            config=genai_types.GenerateContentConfig(
                system_instruction=instruction,
                http_options=genai_types.HttpOptions(
                    timeout=GENAI_TIMEOUT * 1000)),
            history=hist)
        resp = chat.send_message(message)
        text = (getattr(resp, "text", "") or "").strip()
        return text or None
    except Exception as e:
        print(f"[visitor] gemini failed: {type(e).__name__}", flush=True)
        return None

def _student_for_router(user_id):
    if not user_id:
        return None
    p = get_or_create_profile(user_id)
    if not p:
        return None
    out = {"specialization": p.specialization or "undecided",
           "current_year": p.current_year or 0,
           "current_term": p.current_term or ""}
    if p.credit_hours_completed:
        out.update({"gpa": p.gpa, "hours": p.credit_hours_completed})
    return out

@bp.route("/get_chats")
def get_chats():
    if "user_id" not in session:
        return jsonify({"error": "غير مصرح لك"}), 401

    chats = Chat.query.filter_by(user_id=session["user_id"])\
                      .order_by(Chat.timestamp.asc()).all()
    sessions_dict = {}
    for chat in chats:
        sid = chat.session_id
        if sid not in sessions_dict:
            title = chat.user_message[:30] + "..." if len(chat.user_message) > 30 else chat.user_message
            sessions_dict[sid] = {"session_id": sid, "title": title, "messages": []}
        sessions_dict[sid]["messages"].append({"sender": "user", "text": chat.user_message})
        sessions_dict[sid]["messages"].append({"sender": "bot",  "text": chat.bot_reply})

    sessions_list = list(sessions_dict.values())
    sessions_list.reverse()
    return jsonify({"success": True, "sessions": sessions_list,
                    "username": session["username"]})

@bp.route("/chat", methods=["POST"])
def chat():
    if "user_id" not in session:
        return jsonify({"error": "يجب تسجيل الدخول أولاً"}), 401
    return _handle_chat(request.get_json() or {})

MEMORY_TRIGGERS = ("احفظ", "افتكر", "متنساش", "خطتي", "هدفي", "ناوي", "ناوية",
                   "بحب", "بفضل", "بكره", "عايزة أتخرج", "عايز اتخرج",
                   "my goal", "my plan", "remember this")

def _store_fact(user_id, fact):
    fact = (fact or "").strip()[:300]
    if not user_id or not fact:
        return
    exists = MemoryNote.query.filter_by(user_id=user_id, fact=fact).first()
    if exists:
        return
    db.session.add(MemoryNote(user_id=user_id, fact=fact))
    db.session.commit()
    print(f"[memory] saved fact: {fact[:60]}", flush=True)

def _save_memory_facts(user_id, text):
    """Keyword backup: catch durable-fact phrasings even if the model forgets
    its memory footer."""
    t = (text or "").strip()
    if not t:
        return
    low = t.lower()
    if any(tr in low for tr in MEMORY_TRIGGERS):
        _store_fact(user_id, t)

def _build_student_context(user_id):
    """Summary + memory strings for the agent/fallback system prompt."""
    if not user_id:
        return "", ""
    profile = get_or_create_profile(user_id)
    enrs = Enrollment.query.filter_by(user_id=user_id).all()
    # Owner's principle (2026-12-18): EVERYTHING the student entered —
    # at signup, in his profile, or in his record — is in the bot's
    # context and used in any answer; anything not entered yet is
    # marked 'not recorded' explicitly so the bot says so and asks him
    # to enter it, instead of assuming or inventing it.
    _nr = "not recorded"
    _spec = profile.specialization or ""
    _has_record = bool(enrs)
    _missing = []
    if not (getattr(profile, "full_name", "" if "full_name" not in ("current_year",) else 0) or "").strip(): _missing.append("full name")
    if not profile.faculty: _missing.append("faculty")
    if not getattr(profile, "current_year", "" if "current_year" not in ("current_year",) else 0): _missing.append("current year")
    if not getattr(profile, "current_term", "" if "current_term" not in ("current_year",) else 0): _missing.append("current term")
    if _spec in ("", "undecided"): _missing.append("specialization")
    if not (getattr(profile, "group_name", "" if "group_name" not in ("current_year",) else 0) or "").strip(): _missing.append("group")
    if not _has_record: _missing.append("courses/grades record")
    # Grades grouped by their OWN term (live bug 2026-12-18: a flat
    # code=grade list let the model attach invented grades to the
    # current in-progress courses). Current courses carry NO grade.
    _done = [e for e in enrs if e.course and e.status != "in_progress"
             and (e.grade or "").upper() != "I"]
    _cur = [e for e in enrs if e.course and (e.status == "in_progress"
                                             or (e.grade or "").upper() == "I")]
    _by_term = {}
    for e in _done:
        _by_term.setdefault(_enrollment_term_key(e)[2], []).append(
            f"{e.course.code}={e.grade}")
    grades_txt = "; ".join(
        f"[{label}: {', '.join(sorted(v))}]"
        for label, v in _by_term.items()) or _nr
    current_txt = ", ".join(sorted(e.course.code for e in _cur)) or _nr
    _uni = faculties.university_name(
        faculties.university_of_faculty(profile.faculty)) if profile.faculty else ""
    summary = (
        f"name={getattr(profile, "full_name", "" if "full_name" not in ("current_year",) else 0) or _nr}; "
        f"university={_uni or _nr}; "
        f"faculty={faculties.display_name(profile.faculty) or _nr}; "
        f"student_id={getattr(profile, "student_id", "" if "student_id" not in ("current_year",) else 0) or _nr}; "
        f"current_year={getattr(profile, "current_year", "" if "current_year" not in ("current_year",) else 0) or _nr}; "
        f"current_term={getattr(profile, "current_term", "" if "current_term" not in ("current_year",) else 0) or _nr}; "
        f"specialization={_spec if _spec not in ('', 'undecided') else _nr}; "
        f"group={getattr(profile, "group_name", "" if "group_name" not in ("current_year",) else 0) or _nr}; "
        f"record={'has ' + str(len(enrs)) + ' course(s) entered' if _has_record else 'EMPTY (no courses/grades entered yet)'}; "
        f"completed_hours_entered={profile.credit_hours_completed}/{profile.total_hours}; "
        f"GPA={profile.gpa if _has_record and profile.gpa else _nr}; "
        f"level_from_completed_hours={profile.level}; "
        f"attendance={profile.attendance_rate}%; "
        f"semesters_completed={profile.derived_semesters_completed()}; "
        f"training={'done' if profile.training_done else 'not done'}; "
        f"recorded_grades_by_term: {grades_txt}; "
        f"current_term_courses_NO_grade_yet: {current_txt}; "
        f"missing_from_account={', '.join(_missing) if _missing else 'nothing'}")
    notes = (MemoryNote.query.filter_by(user_id=user_id)
             .order_by(MemoryNote.id.desc()).limit(15).all())
    memory_txt = "\n".join("- " + n.fact for n in reversed(notes)) if notes else ""
    return summary, memory_txt

def _memory_instruction(summary, memory_txt):
    extra = ""
    if summary:
        extra += ("\n=== STUDENT RECORD NOW (pre-fetched, saves tool calls) ===\n" + summary)
    if memory_txt:
        extra += ("\n=== STUDENT MEMORY (facts from past chats) ===\n" + memory_txt)
    if summary:
        extra += ("\nEverything recorded in the student's account above "
                  "(signup, profile and record data) is authoritative — "
                  "use it in any answer without asking him to retype it. "
                  "The registered current_year/current_term decide which "
                  "year/term he is in; level_from_completed_hours only "
                  "reflects hours entered so far, so a new account with an "
                  "EMPTY record shows the lowest level even when he "
                  "registered as year 3 or 4 — NEVER tell him he is in "
                  "level/year 1 from that, and when he asks about a "
                  "term's courses without naming a year, use his "
                  "registered current_year. For anything marked 'not "
                  "recorded' or listed in missing_from_account (year, "
                  "specialization, group, courses, grades, GPA...): if "
                  "the question needs it, say plainly that it is not in "
                  "his account yet and ask him to enter it from his "
                  "profile/record page — never assume a year, a "
                  "specialization, courses or grades he has not entered. "
                  "NEVER invent a grade, course, hours figure or GPA, and "
                  "never copy a grade from one course/term onto another: "
                  "the only grades that exist are those in "
                  "recorded_grades_by_term, each under its own term; "
                  "current_term_courses have NO grade yet. If he asks "
                  "about grades of a term that is not listed there, say "
                  "that term is not in his record and ask him to enter "
                  "it — do not fill it in.")
    return extra

def _plain_fallback(data):
    """Last resort: plain chat without tools (pre-agent behavior).
    Returns a Flask response on success, None on failure."""
    try:
        remaining = data.get("_start", time.time()) + TOTAL_CHAT_BUDGET - time.time()
        if remaining <= 5:
            raise TimeoutError("chat time budget exceeded (timeout)")
        cur = MODEL_VERSIONS[model_idx % len(MODEL_VERSIONS)]
        print(f"[chat] trying plain fallback on {cur} ({int(remaining)}s left)...", flush=True)
        fb_uid = session.get("user_id")
        fb_summary, fb_memory = _build_student_context(fb_uid)
        fb_client, _ = _gemini_client()
        fb_hist = []
        for turn in _session_history(data.get("session_id", "default"))[-10:]:
            fb_hist.append(genai_types.Content(
                role="user", parts=[genai_types.Part(text=turn["user"])]))
            fb_hist.append(genai_types.Content(
                role="model", parts=[genai_types.Part(text=turn["bot"])]))
        fb_chat = fb_client.chats.create(
            model=cur,
            config=genai_types.GenerateContentConfig(
                system_instruction=(get_system_instruction(data.get("_faculty"), lang=data.get("lang"))
                                    + _memory_instruction(fb_summary, fb_memory)),
                http_options=genai_types.HttpOptions(
                    timeout=int(min(GENAI_TIMEOUT, remaining) * 1000))),
            history=fb_hist)
        fb_resp = fb_chat.send_message(data.get("message", "").strip())
        bot_reply = fb_resp.text.strip()
        if not bot_reply:
            return None
        bot_reply += "\n(ملحوظة: إجابة سريعة بدون حسابات معمّقة - الخدمة مشغولة حالياً)"
        print("[chat] plain fallback answered OK", flush=True)
        uid = session.get("user_id")
        if uid and not _chat_log_suppressed():
            db.session.add(Chat(user_id=uid, session_id=data.get("session_id", "default"), route="gemini",
                                user_message=data.get("message", "").strip(), bot_reply=bot_reply))
            db.session.commit()
        response_cache[_cache_key(data.get("_faculty"), data.get("message", ""), uid)] = bot_reply
        chat_sessions.setdefault(data.get("session_id", "default"), []).append(
            {"user": data.get("message", "").strip(), "bot": bot_reply})
        return _reply_json(bot_reply, data.get("session_id", "default"), "gemini")
    except Exception as e2:
        print(f"[chat] plain fallback also failed: {e2}", flush=True)
        return None

SHOW_ROUTE = os.environ.get("SHOW_ROUTE", "0") != "0"

ROUTE_LABELS = {"multi": "أسئلة متعددة", "registration": "قواعد التسجيل", "lookup": "بيانات المادة",
                "personal": "بياناتك المسجلة",
                "semantic": "اللايحة", "gemini": "Gemini"}

def _reply_json(reply, session_id, route):
    out = {"reply": reply, "session_id": session_id, "route": route}
    if SHOW_ROUTE and route in ROUTE_LABELS:
        out["route_label"] = ROUTE_LABELS[route]
    return jsonify(out)

def _log_chat(user_message, bot_reply, session_id, route=""):
    if _chat_log_suppressed():
        return
    uid = session.get("user_id")
    if uid:
        db.session.add(Chat(user_id=uid, session_id=session_id, route=route,
                            user_message=user_message, bot_reply=bot_reply))
        db.session.commit()

def _session_history(session_id):
    """Conversation history from the DATABASE, not process memory.
    Production runs 2 gunicorn workers, each with its own chat_sessions
    dict: consecutive messages land on different workers, so in-memory
    history randomly vanished and follow-ups («طب والتانية» after the
    year-one list) reached Gemini with no context (live report
    2026-12-10). Every reply path logs to Chat, so the DB is the one
    history both workers — and restarts — agree on."""
    uid = session.get("user_id") if has_request_context() else None
    if not uid:
        return list(chat_sessions.get(session_id) or [])
    rows = (Chat.query.filter_by(user_id=uid, session_id=session_id)
            .order_by(Chat.id.desc()).limit(16).all())
    return [{"user": r.user_message, "bot": r.bot_reply}
            for r in reversed(rows)]

_FOLLOWUP_START = re.compile(r"^(طب|طيب|وكمان|يعني|و)\b")

_PERSONAL_COURSE_MARK = re.compile(
    r"(تقدير|درجت|درجه|جبت|نتيجت|نتيجه|كويز|حضور|غياب|بتاعي|بتاعتي|جايب)")

def _looks_like_followup(message, session_id):
    """Short follow-up-shaped message («طب و...؟») with history behind it."""
    history = _session_history(session_id)
    if not history:
        return False
    q = route_common.norm(message or "")
    if not q or len(q.split()) > 7:
        return False
    return bool(query_router._FOLLOWUP.search(q)
                or _FOLLOWUP_START.search(q))

def _resolve_course_followup(session_id, message, fac_slug):
    """The previous question re-asked for the follow-up's course, or None."""
    history = _session_history(session_id)
    if not history:
        return None
    q = route_common.norm(message or "")
    if len(q.split()) > 7 or not _FOLLOWUP_START.search(q):
        return None
    slugs = [fac_slug] if fac_slug else \
        [f["slug"] for f in faculties.active_list()]
    new_courses, used_slug = [], None
    for s in slugs:
        new_courses = route_lookup.find_courses(message, s)
        if new_courses:
            used_slug = s
            break
    if not new_courses or not used_slug:
        return None
    prev_user = None
    for turn in reversed(history):
        t = (turn.get("user") or "").strip() if isinstance(turn, dict) else ""
        if t:
            prev_user = t
            break
    if not prev_user or not _PERSONAL_COURSE_MARK.search(
            route_common.norm(prev_user)):
        return None
    prev_courses = route_lookup.find_courses(prev_user, used_slug)
    if not prev_courses:
        return None
    old, new = prev_courses[0], new_courses[0]
    if not old.get("code") or old["code"] == new.get("code"):
        return None
    synthesized = re.sub(re.escape(old["code"]), new["code"], prev_user,
                         flags=re.IGNORECASE)
    if synthesized == prev_user and old.get("name") and new.get("name"):
        synthesized = prev_user.replace(old["name"], new["name"])
    return synthesized if synthesized != prev_user else None

_SELF_STATEMENT_MARKERS = {"انا", "تخصصي", "كليتي", "مستواي", "قسمي",
                           "فرقتي", "جامعتي"}

_QUESTION_MARKERS = {"ايه", "امتى", "ازاي", "كام", "ليه", "هل", "مين",
                     "فين", "عايز", "عاوز", "اعرف", "ممكن", "ينفع",
                     "اقدر", "احسن", "افضل"}

def _is_self_statement(message):
    """A first-person statement about himself («انا ف ذكاء اصطناعي»,
    «تخصصي امن سيبراني», «انا في سنة تالتة») is conversation, not a
    question: the semantic FAQ must not answer it with whatever entry
    shares a word (live report 2026-12-10: «ذكاء اصطناعي» got the labs
    answer). Statements go to Gemini with the history and his context,
    which replies like a person. Question-shaped messages never match."""
    if "؟" in message or "?" in message:
        return False
    tokens = route_common.norm(message).split()
    if not tokens or len(tokens) > 8:
        return False
    if not any(t in _SELF_STATEMENT_MARKERS for t in tokens):
        return False
    return not any(t in _QUESTION_MARKERS for t in tokens)

def _resolve_faculty(user_message):
    """Decide which faculty this message is about: profile -> faculty named in the message -> ask.
    Returns (faculty_slug, canned_reply, effective_message).
    A canned reply means: send it and stop (ask which faculty / no data for that faculty).
    effective_message is the question to actually answer (the one the student asked before we
    asked them for their faculty, when they just replied with the faculty name)."""
    uid = session.get("user_id")
    profile = get_or_create_profile(uid) if uid else None
    mentioned = faculties.detect(user_message)
    current = profile.faculty if profile else session.get("faculty", "")
    effective = user_message
    just_a_name = mentioned and len(faculties._tokens(user_message)) <= 6

    if mentioned:
        if not current or not faculties.has_data(current):
            # first time (or the earlier choice had no data): remember what they told us
            if profile:
                profile.faculty = mentioned
                db.session.commit()
            else:
                session["faculty"] = mentioned
            current = mentioned
            pending = session.pop("pending_question", None)
            if faculties.has_data(current):
                if pending and just_a_name:
                    effective = pending            # now answer the question they asked first
                elif just_a_name:
                    return current, ("تمام، سجلتك في " + faculties.display_name(current)
                                     + ". اسألني في أي حاجة عن اللايحة أو التسجيل أو موادك."), effective
        elif mentioned != current and not faculties.has_data(mentioned):
            # asked about another faculty that has no data: answer that, keep their own faculty
            return current, faculties.no_data_message(mentioned), effective
        elif mentioned != current:
            current = mentioned  # another faculty WITH data: use it for this message only

    if not current:
        if not route_common.is_academic(user_message) and not _names_a_course(user_message):
            # small talk ("عامل ايه"): answer normally, ask for the faculty only when it matters
            return None, None, effective
        session["pending_question"] = user_message[:500]
        return None, faculties.ask_faculty_message(), effective
    if not faculties.has_data(current):
        return current, faculties.no_data_message(current), effective
    return current, None, effective

def _detect_intent(message, session_id):
    if _smalltalk_reply(message):
        return "greeting"
    if _is_self_statement(message):
        return "self_statement"
    if _looks_like_followup(message, session_id):
        return "followup"
    return "question"

def _gemini_oneshot(prompt):
    """One small model call with the current key/model rotation, or None."""
    if not API_KEYS:
        return None
    try:
        client, model_name = _gemini_client()
        resp = client.models.generate_content(model=model_name,
                                              contents=prompt)
        text = (getattr(resp, "text", "") or "").strip()
        return text or None
    except Exception as e:
        print(f"[context] oneshot failed: {e}", flush=True)
        return None

def _rewrite_followup(message, history):
    """«طب أبدأ بإيه؟» -> a standalone question carrying its context, so
    routing/retrieval see what the student actually means. Returns the
    rewritten question or None (keep the original)."""
    if not history or len((message or "").split()) > 10:
        return None
    recent = "\n".join(f"الطالب: {t['user']}\nالمرشد: {t['bot'][:300]}"
                       for t in history[-4:])
    prompt = (
        "أعد صياغة رسالة الطالب الأخيرة كسؤال مكتمل قائم بذاته اعتماداً على "
        "المحادثة، بنفس لغة الطالب ولهجته، في سطر واحد فقط ومن غير أي شرح "
        "أو علامات اقتباس. لو الرسالة مكتملة أصلاً أعدها كما هي.\n\n"
        f"المحادثة:\n{recent}\n\nرسالة الطالب الأخيرة: {message}\n"
        "السؤال المكتمل:")
    out = _gemini_oneshot(prompt)
    if not out:
        return None
    out = out.splitlines()[0].strip().strip('"«»')
    if not out or len(out) > 300 or out == message:
        return None
    return out

def _conversation_summary(uid, session_id):
    """Rolling summary of the turns that no longer fit the verbatim
    window. Updated when the chat grows past 14 turns and at least 6 new
    turns arrived since the last summary. Returns '' when not needed."""
    if not uid:
        return ""
    try:
        total = Chat.query.filter_by(user_id=uid, session_id=session_id).count()
        if total <= 14:
            return ""
        row = ConversationSummary.query.filter_by(
            user_id=uid, session_id=session_id).first()
        covered = row.turns_covered if row else 0
        if row and total - covered < 6:
            return row.summary or ""
        older = (Chat.query.filter_by(user_id=uid, session_id=session_id)
                 .order_by(Chat.id.asc()).limit(max(total - 8, 0)).all())
        if not older:
            return row.summary if row else ""
        transcript = "\n".join(
            f"الطالب: {r.user_message}\nالمرشد: {r.bot_reply[:300]}"
            for r in older[-24:])
        prompt = (
            "لخّص المحادثة التالية بين طالب ومرشد أكاديمي في فقرة قصيرة "
            "(٣-٥ جمل بالعربية): المواضيع اللي اتكلموا فيها، وصلنا لفين، "
            "وأي قرارات أو خطط اتفقوا عليها. من غير أي مقدمات.\n\n"
            + transcript)
        summary = _gemini_oneshot(prompt)
        if not summary:
            return row.summary if row else ""
        if row is None:
            row = ConversationSummary(user_id=uid, session_id=session_id)
            db.session.add(row)
        row.summary = summary[:2000]
        row.turns_covered = total
        db.session.commit()
        return row.summary
    except Exception as e:
        print(f"[context] summary failed: {e}", flush=True)
        db.session.rollback()
        return ""

# --- Multi-question messages (live bug 2026-12-18) ---
# «عدد ساعات الماشين كام و عدد ساعات الكمبيوتر فيجن كام؟» answered only
# the last question: «الماشين» alone matches Machine Learning only via
# the fuzzy fallback, which is disabled once another course matches
# exactly. A message with 2+ questions is split and each question goes
# through the normal pipeline on its own (deterministic / personal /
# Gemini), then the answers are combined in one organised reply.
_Q_MARKER = re.compile(
    r"(كام|ايه|إيه|امتي|امتى|ازاي|إزاي|ليه|هل|ينفع|اقدر|أقدر|ممكن|"
    r"عايز اعرف|عاوز اعرف|اعرف|متطلب|ساعات|تقدير|درج|معدل|خلصت|شروط|"
    r"مواد|اسمي|تخصصي|سنتي|مجموعتي|رقمي|حضور|غياب|كويز|"
    r"what|how|when|which|can i|is it|are there|does|do i|gpa|"
    r"prerequisite|credit hours)")
# A conjunction only separates questions when what follows it starts a
# new question — «الفرق بين الماشين والكمبيوتر فيجن؟» is ONE question
# and «الاحتمالات والإحصاء كام ساعة؟» names one course; neither splits.
_Q_START = (r"(?:عدد|ايه|إيه|كام|امتي|امتى|ازاي|إزاي|هل|ينفع|ممكن|متطلب(?:ها|ه|اتها)?|"
            r"شروط|مواد|معدلي|خلصت|تقديراتي|درجاتي|اسمي|تخصصي|ساعات(?:ها|ه)?|"
            r"حضور|غياب|كويزاتي|مواعيدي|جدولي)")
_CONJ_SPLIT = re.compile(
    r"\s+(?:وكمان|و)\s*(?=" + _Q_START + r"\b)"
    r"|\s+و(?=" + _Q_START + r"\b)"
    r"|\s+and\s+(?=(?:how|what|when|which|can|is|are|does|do)\b)",
    re.IGNORECASE)
_PUNCT_SPLIT = re.compile(r"[؟?;؛\n]+")


def _question_like(segment):
    q = route_common.norm(segment)
    return len(q.split()) >= 2 and bool(_Q_MARKER.search(q))


def split_questions(message):
    """[question, ...] when the message clearly asks 2+ questions,
    else [message]. Conservative: every part must look like a question
    of its own, otherwise the message stays whole."""
    text = " ".join((message or "").split())
    if not text:
        return [message]
    parts = []
    for chunk in _PUNCT_SPLIT.split(text):
        chunk = chunk.strip(" ،,.")
        if chunk:
            parts.extend(p.strip(" ،,.") for p in _CONJ_SPLIT.split(chunk)
                         if p.strip(" ،,."))
    # a leading greeting («اهلا، الماشين كام ساعة و...») is not a question
    if len(parts) > 1 and _smalltalk_reply(parts[0]):
        parts = parts[1:]
    parts = [re.sub(r"^و\s+", "", p) for p in parts]
    if len(parts) < 2 or not all(_question_like(p) for p in parts):
        return [message]
    if len(parts) > 4:      # answer at most 4; the rest rides with #4
        parts = parts[:3] + [" و ".join(parts[3:])]
    return parts


def _chat_log_suppressed():
    return bool(has_request_context()
                and getattr(g, "_suppress_chat_log", False))


def _answer_multi_question(data, parts):
    """Answer each part through the normal pipeline and combine.
    The original message is logged once, as one turn."""
    session_id = data.get("session_id", "default")
    saved_session = list(chat_sessions.get(session_id) or [])
    uid = session.get("user_id")
    profile = get_or_create_profile(uid) if uid else None
    fac = profile.faculty if profile else None
    answers, routes = [], []
    prev_part = ""
    g._suppress_chat_log = True
    try:
        for part in parts:
            ask = part
            # «الماشين كام ساعة ومتطلبها ايه؟» — the second part refers
            # back to the course named in the first; carry its code over.
            if fac and prev_part and not route_lookup.find_courses(part, fac) \
                    and re.search(r"(ها|فيها|دي|ده|بتاعتها|بتاعته)\b",
                                  route_common.norm(part)):
                prev_courses = route_lookup.find_courses(prev_part, fac)
                if prev_courses:
                    ask = prev_courses[0]["code"] + " " + part
            sub = dict(data)
            sub.update({"message": ask, "_multi_part": True, "retries": 0,
                        "_multi_part_index": len(answers) + 1,
                        "_multi_part_total": len(parts)})
            resp = _handle_chat(sub)
            payload, status = {}, 200
            if isinstance(resp, tuple):
                resp, status = resp[0], resp[1]
            try:
                payload = resp.get_json() or {}
            except Exception:
                payload = {}
            reply = (payload.get("reply") or "").strip()
            if status != 200 or not reply:
                reply = ("عذراً، ما قدرتش أجاوب على السؤال ده دلوقتي — "
                         "جرّب تسأله لوحده.")
            answers.append(reply)
            routes.append(payload.get("route") or "gemini")
            prev_part = part
    finally:
        g._suppress_chat_log = False
        chat_sessions[session_id] = saved_session
    combined = "\n\n".join(
        f"{i}. {part}\n{answer}"
        for i, (part, answer) in enumerate(zip(parts, answers), 1))
    original = data.get("message", "").strip()
    _log_chat(original, combined, session_id, "multi")
    chat_sessions.setdefault(session_id, []).append(
        {"user": original, "bot": combined})
    return _reply_json(combined, session_id, "multi")


def _handle_chat(data):
    global model, model_idx
    try:
        user_message = data.get("message", "").strip()
        session_id   = data.get("session_id", "default")
        data.setdefault("_start", time.time())
        if not user_message:
            return jsonify({"error": "No message provided"}), 400

        # 0m) more than one question in one message: answer them ALL
        if not data.get("_multi_part"):
            _parts = split_questions(user_message)
            if len(_parts) > 1:
                print(f"[chat] multi-question message: {len(_parts)} parts",
                      flush=True)
                return _answer_multi_question(data, _parts)

        # 0z) live-round issue 1: greetings / small talk get a warm short
        # reply BEFORE the gibberish gate — «السلام عليكم» is conversation,
        # not keyboard mash.
        smalltalk = _smalltalk_reply(user_message)
        if smalltalk:
            _log_chat(user_message, smalltalk, session_id, "greeting")
            chat_sessions.setdefault(session_id, []).append(
                {"user": user_message, "bot": smalltalk})
            return _reply_json(smalltalk, session_id, "greeting")

        # 0z2) wholly non-academic topics (clothing/fashion/relationships/
        # entertainment) get a short formal scope refusal, never a model
        # answer (live screenshot 2026-12-18: warm-undertone clothing).
        off_topic = _off_topic_reply(user_message, lang=data.get("lang"))
        if off_topic:
            _log_chat(user_message, off_topic, session_id, "scope")
            chat_sessions.setdefault(session_id, []).append(
                {"user": user_message, "bot": off_topic})
            return _reply_json(off_topic, session_id, "scope")

        # 0a) v16 note 3: unintelligible input -> a friendly clarification
        # request. Never a generic greeting, never a guessed topic, and it
        # is NOT recorded as an unmatched question. Live-round issue 2: a
        # follow-up-shaped message with a conversation behind it is never
        # stopped here — the router / model see it WITH the history.
        if _is_gibberish(user_message) \
                and not _looks_like_followup(user_message, session_id):
            _log_chat(user_message, CLARIFY_REPLY, session_id, "clarify")
            chat_sessions.setdefault(session_id, []).append(
                {"user": user_message, "bot": CLARIFY_REPLY})
            return _reply_json(CLARIFY_REPLY, session_id, "clarify")

        # 0) which faculty is this about?  (profile -> message -> ask)
        fac_slug, gate_reply, effective_message = _resolve_faculty(user_message)
        data["_faculty"] = fac_slug
        if gate_reply is not None:
            _log_chat(user_message, gate_reply, session_id)
            return jsonify({"reply": gate_reply, "session_id": session_id})
        user_message = effective_message
        data["message"] = effective_message   # retries must not re-trigger the faculty gate

        # 0b) live-round issue 2: «طب و<course>؟» after a personal question
        # about another course -> re-ask the same question for the new
        # course and let the normal pipeline answer it.
        followup_msg = _resolve_course_followup(session_id, user_message,
                                                fac_slug)
        if followup_msg:
            print(f"[chat] follow-up resolved as: {followup_msg}", flush=True)
            user_message = followup_msg
            data["message"] = followup_msg

        # 0b1) term-grades questions are record facts: answered
        # deterministically from Enrollment rows BEFORE rewriting,
        # routing or Gemini (live bug 2026-12-18: the model listed the
        # current in-progress courses for «آخر ترم» and invented grades
        # for them on the «الترم اللي قبله» follow-up).
        _uid0 = session.get("user_id")
        if _uid0:
            _tg = _term_grades_answer(_uid0, user_message,
                                      get_or_create_profile(_uid0),
                                      session_id)
            if _tg:
                print("[chat] answered by route: personal (term grades)",
                      flush=True)
                _log_chat(user_message, _tg, session_id, "personal")
                chat_sessions.setdefault(session_id, []).append(
                    {"user": user_message, "bot": _tg})
                return _reply_json(_tg, session_id, "personal")

        # 0b2) intent + contextual query rewriting (review 2026-12-10):
        # a follow-up that the deterministic resolvers did not claim
        # («طب أبدأ بإيه؟», «وده ينفع مع تخصصي؟») is rewritten into a
        # standalone question before routing/retrieval/model. The
        # student's original words stay what unmatched-question recording
        # and memory see.
        original_message = user_message
        intent = _detect_intent(user_message, session_id)
        print(f"[chat] intent: {intent}", flush=True)
        if intent == "followup":
            rewritten = _rewrite_followup(
                user_message, _session_history(session_id))
            if rewritten:
                print(f"[chat] follow-up rewritten as: {rewritten}",
                      flush=True)
                user_message = rewritten
                data["message"] = rewritten

        # 0c) identity questions («اسمي ايه؟» / «كام رقمي الجامعي؟») are
        # answered from the signed-in profile BEFORE the query router —
        # «رقمي» fuzzy-matches the Digital Logic course alias, so the
        # course lookup must never see these first.
        uid = session.get("user_id")
        if uid:
            identity = _identity_answer(
                uid, user_message, get_or_create_profile(uid))
            if identity:
                print("[chat] answered by route: personal (identity)",
                      flush=True)
                _log_chat(user_message, identity, session_id, "personal")
                chat_sessions.setdefault(session_id, []).append(
                    {"user": user_message, "bot": identity})
                return _reply_json(identity, session_id, "personal")

        # 0d) a first-person statement («انا ف ذكاء اصطناعي») is
        # conversation, not a question: skip the deterministic/semantic
        # routes (they answer it with whatever FAQ shares a word) and let
        # Gemini reply with the history and his context. The fact itself
        # is SAVED (owner's question 2026-12-10): as a memory note the
        # bot recalls in later chats, and — only while his recorded
        # specialization is still undecided — into the profile field.
        # A recorded specialization is never overwritten from chat.
        self_statement = _is_self_statement(user_message)
        if self_statement and uid:
            _store_fact(uid, user_message)
            _spec_words = (("ذكاء اصطناعي", "ai"),
                           ("امن سيبراني", "cyber_security"),
                           ("أمن سيبراني", "cyber_security"),
                           ("امن معلومات", "cyber_security"),
                           ("معلوماتية حيوية", "bioinformatics"),
                           ("معلوماتيه حيويه", "bioinformatics"))
            _prof = get_or_create_profile(uid)
            if _prof.specialization in ("", "undecided"):
                for _w, _slug in _spec_words:
                    if _w in user_message:
                        _prof.specialization = _slug
                        db.session.commit()
                        print(f"[memory] specialization from chat: {_slug}",
                              flush=True)
                        break

        # 1) three routes before Gemini: registration rules -> exact course lookup -> semantic search
        routed = None if self_statement else query_router.route(user_message, fac_slug,
                                    student=_student_for_router(uid),
                                    extra_chunks=_bot_chunks(fac_slug),
                                    history=_session_history(session_id))     # follow-ups ("والصيفي؟")
        if routed:
            print(f"[chat] answered by route: {routed['route']}", flush=True)
            _log_chat(user_message, routed["reply"], session_id, routed["route"])
            # keep routed turns in the session too: the next follow-up and Gemini both need them
            chat_sessions.setdefault(session_id, []).append({"user": user_message, "bot": routed["reply"]})
            return _reply_json(routed["reply"], session_id, routed["route"])

        # 1a) the student's own recorded data (quiz grades, attendance, his
        # dates) — deterministic answers from the database, never the model
        # (notes 32/34/36-38)
        if uid and not self_statement:
            personal = _personal_data_answer(
                uid, user_message, get_or_create_profile(uid))
            if personal:
                print("[chat] answered by route: personal", flush=True)
                _log_chat(user_message, personal, session_id, "personal")
                chat_sessions.setdefault(session_id, []).append(
                    {"user": user_message, "bot": personal})
                return _reply_json(personal, session_id, "personal")

        # 1b) learning loop: no deterministic route knew this one -> save it so an
        # admin can teach the bot from it (attach it as a course alias later).
        # A self-statement is conversation, not an unanswered question.
        if not self_statement:
            _record_unmatched(uid, fac_slug, original_message, "gemini")

        # 2) cache (per faculty AND per user: replies may contain the student's own data)
        _prof_now = get_or_create_profile(uid) if uid else None
        cache_key = _cache_key(fac_slug, user_message, uid) + (
            _data_version(fac_slug), data.get("lang") or "",
            (_prof_now.current_year or 0) if _prof_now else 0,
            (_prof_now.current_term or "") if _prof_now else "",
            (_prof_now.specialization or "") if _prof_now else "")
        if cache_key in response_cache:
            return _reply_json(response_cache[cache_key], session_id, "gemini")

        # 3) Gemini agent with tool access (fresh model so admin data is current)
        history = _session_history(session_id)
        gemini_history = []
        for turn in history[-10:]:
            gemini_history.append({"role": "user",  "parts": [turn["user"]]})
            gemini_history.append({"role": "model", "parts": [turn["bot"]]})

        user_id = session.get("user_id")
        profile = get_or_create_profile(user_id) if user_id else None
        _save_memory_facts(user_id, user_message)
        summary, memory_txt = _build_student_context(user_id)
        _conv_summary = _conversation_summary(user_id, session_id)
        ctx = {"db": db, "Course": Course, "Enrollment": Enrollment,
               "MemoryNote": MemoryNote,
               "profile": profile,
               "student_summary": summary,
               "student_memory": memory_txt,
               "save_fact": (lambda f: _store_fact(user_id, f)),
               "model_name": MODEL_VERSIONS[model_idx % len(MODEL_VERSIONS)],
               "api_key": API_KEYS[model_idx % max(len(API_KEYS), 1)] if API_KEYS else "",
               "system_instruction": get_system_instruction(
                   fac_slug,
                   (profile.to_dict().get("university_name") or None)
                   if profile else None,
                   lang=data.get("lang"))
               # owner's directive 2026-12-10: ordinary speech is
               # Gemini's, equipped with ALL the data it needs — the
               # retrieved FAQ/regulation context for this message rides
               # along with the student record, memory and tools.
               + (("\n\nMULTI-QUESTION PART "
                   f"{data.get('_multi_part_index')} OF "
                   f"{data.get('_multi_part_total')}: answer ONLY this part, "
                   "briefly and directly. Do not add a greeting, do not "
                   "repeat information belonging to another part, and do "
                   "not add a routine referral to student affairs.")
                  if data.get("_multi_part") else "")
               + (route_semantic.context_for(
                      user_message, fac_slug, _bot_chunks(fac_slug))
                  if fac_slug else "")
               + (("\n\nCONVERSATION SO FAR (summary of the earlier turns "
                   "of this chat — the last turns follow verbatim):\n"
                   + _conv_summary) if _conv_summary else ""),
               "faculty": fac_slug,
               "no_tools": not fac_slug,     # small talk before the faculty is known: no DB tools
               "timeout": GENAI_TIMEOUT,
               "retry": GENAI_RETRY,
               "deadline": data["_start"] + TOTAL_CHAT_BUDGET}
        attempt   = data.get("retries", 0) + 1
        cur_model = MODEL_VERSIONS[model_idx % len(MODEL_VERSIONS)]
        print(f"[chat] trying model: {cur_model} (attempt {attempt})...", flush=True)
        bot_reply = agent_brain.run_agent(user_message, gemini_history, ctx).strip()
        print(f"[chat] {cur_model} replied OK", flush=True)


        # save to DB
        user_id = session.get("user_id")
        if user_id and not _chat_log_suppressed():
            db.session.add(Chat(user_id=user_id, session_id=session_id, route="gemini",
                                user_message=user_message, bot_reply=bot_reply))
            db.session.commit()

        response_cache[cache_key] = bot_reply
        history.append({"user": user_message, "bot": bot_reply})
        return _reply_json(bot_reply, session_id, "gemini")

    except Exception as e:
        err = str(e)
        retryable = any(s in err for s in ("429", "Quota", "404", "timeout", "Timeout",
                                           "deadline", "Deadline", "503", "unavailable", "Unavailable"))
        retries = data.get("retries", 0)
        elapsed = time.time() - data.get("_start", time.time())
        if retryable and retries < len(MODEL_VERSIONS) * max(len(API_KEYS), 1) and elapsed <= TOTAL_CHAT_BUDGET:
            model_idx += 1
            print(f"[chat] error: {err} -> trying next model", flush=True)
            try:
                model = get_next_model(data.get("_faculty"))
            except Exception as e2:
                print(f"[chat] model rotation failed: {e2}", flush=True)
                return jsonify({"error": "عذراً، خدمة الذكاء الاصطناعي غير متاحة حالياً — حاول مرة أخرى بعد قليل"}), 503
            data["retries"] = retries + 1
            return _handle_chat(data)
        # non-retryable error, or rotation/budget exhausted: plain fallback once
        print(f"[chat] agent path failed ({'non-retryable' if not retryable else 'rotation exhausted'}) after {int(elapsed)}s: {err}", flush=True)
        fb = _plain_fallback(data)
        if fb is not None:
            return fb
        # Never leak the raw provider exception to the student (v13 fix: the
        # old message appended the internal error text after "التفاصيل:").
        return jsonify({"error": "عذراً، خدمة الذكاء الاصطناعي غير متاحة حالياً — حاول مرة أخرى بعد قليل"}), 503

# --- Deterministic term-grades answers (live bug 2026-12-18) ---
# «اي التقديرات بتاعتي اخر ترم» fell through to Gemini, which listed the
# CURRENT in-progress courses as incomplete; the follow-up «الترم اللي
# قبله» then got the same current courses with invented grades. Grades
# are record facts: they are answered here, from Enrollment rows only,
# and the model never phrases or completes them.
_TERM_ORDER = {"fall": 1, "spring": 2, "summer": 3}
_TERM_AR = {"fall": "الخريف (الترم الأول)", "spring": "الربيع (الترم الثاني)",
            "summer": "الصيفي"}
_YEAR_AR = {1: "الأولى", 2: "الثانية", 3: "الثالثة", 4: "الرابعة",
            5: "الخامسة", 6: "السادسة"}
_GRADE_ASK_RE = re.compile(
    r"(تقديراتي|تقديرات|درجاتي|درجات|نتيجتي|نتايجي|نتائجي|جبت ايه|جبت كام|"
    r"جايب ايه|my grades|my results|grades did i|what grades)")
_GRADE_EXCLUDE_RE = re.compile(
    r"(كويز|quiz|لو |افترض|محتاج اجيب|اجيب كام عشان|عشان اوصل|what if|"
    r"needed|need to get|حضور|غياب|attendance)")

def _enrollment_term_key(e):
    """(sort_key, group_key, label) for one enrollment's term."""
    y = getattr(e, "term_year", 0) or 0
    t = (getattr(e, "term_type", "") or "").strip().lower()
    label_txt = (getattr(e, "term", "") or "").strip()
    if y and t in _TERM_ORDER:
        return ((y, _TERM_ORDER[t]), (y, t),
                f"السنة {_YEAR_AR.get(y, y)} — فصل {_TERM_AR[t]}")
    # legacy free-text label, e.g. "Fall 2024" / "خريف 2024"
    low = label_txt.lower()
    lt = next((k for k in ("fall", "spring", "summer") if k in low), "")
    if not lt:
        lt = ("fall" if "خريف" in label_txt else
              "spring" if "ربيع" in label_txt else
              "summer" if "صيف" in label_txt else "")
    m = re.search(r"(20\d\d)", label_txt)
    yr = int(m.group(1)) if m else 0
    if lt or yr:
        return ((yr, _TERM_ORDER.get(lt, 0)), ("label", label_txt),
                label_txt or f"فصل {_TERM_AR.get(lt, lt)}")
    return ((0, 0), ("unknown", ""), "فصل غير محدد في السجل")

def _completed_term_groups(uid):
    """Completed terms with recorded grades, oldest -> newest.
    In-progress courses and grade 'I' never count as a completed term."""
    enrs = [e for e in Enrollment.query.filter_by(user_id=uid).all()
            if e.course and e.status != "in_progress"
            and (e.grade or "").upper() != "I"]
    groups = {}
    for e in enrs:
        sort_key, gkey, label = _enrollment_term_key(e)
        g = groups.setdefault(gkey, {"sort": sort_key, "label": label,
                                     "year": getattr(e, "term_year", 0) or 0,
                                     "type": (getattr(e, "term_type", "") or ""),
                                     "rows": []})
        g["rows"].append(e)
    out = sorted(groups.values(), key=lambda g: g["sort"])
    for g in out:
        g["rows"].sort(key=lambda e: e.course.code)
    return out

def _format_term_grades(group, heading):
    lines = [heading, f"الفصل: {group['label']}"]
    for e in group["rows"]:
        name_code = route_common.bidi(f"{e.course.name} ({e.course.code})")
        if (e.grade or "").upper() == "W":
            lines.append(f"- المقرر: {name_code} — الحالة: منسحب منه، "
                         "ولا توجد له درجة.")
        else:
            lines.append(f"- المقرر: {name_code} — التقدير: "
                         f"{route_common.bidi(e.grade)}")
    return "\n".join(lines)

def _parse_year_term(q):
    """Explicit (year, term_type) named in the normalized question."""
    year = 0
    for words, y in ((("اولي", "الاولي", "اولى"), 1),
                     (("تانيه", "الثانيه", "تانية"), 2),
                     (("تالته", "الثالثه", "تالتة"), 3),
                     (("رابعه", "الرابعه", "رابعة"), 4),
                     (("خامسه", "الخامسه"), 5), (("سادسه", "السادسه"), 6)):
        if re.search(r"(سنه|السنه|مستوي|المستوي|فرقه)\s+(" +
                     "|".join(words) + r")\b", q):
            year = y
            break
    if not year:
        m = re.search(r"(?:سنه|المستوي|مستوي|level|year)\s*([1-6])\b", q)
        if m:
            year = int(m.group(1))
    ttype = ""
    if re.search(r"(صيفي|الصيفي|summer)", q):
        ttype = "summer"
    elif re.search(r"(ربيع|الترم التاني|الترم الثاني|فصل تاني|فصل ثاني|"
                   r"ترم تاني|ترم ثاني|spring|second term|semester 2)", q):
        ttype = "spring"
    elif re.search(r"(خريف|الترم الاول|فصل اول|ترم اول|fall|autumn|"
                   r"first term|semester 1)", q):
        ttype = "fall"
    return year, ttype

def _term_grades_answer(uid, message, profile, session_id="default"):
    """Grades for a term / last term / previous term / all terms,
    answered deterministically from the student's record only."""
    if not uid or not profile:
        return None
    q = route_common.norm(message)
    if _GRADE_EXCLUDE_RE.search(q):
        return None
    asks_grades = bool(_GRADE_ASK_RE.search(q))
    # follow-up without the word grades: «لا قصدي الترم اللي قبله»
    prev_asked_grades = False
    if not asks_grades and re.search(
            r"(الترم اللي قبله|الترم اللي قبل|قبل الاخير|قبل الأخير)", q):
        for turn in reversed(_session_history(session_id)):
            if _GRADE_ASK_RE.search(route_common.norm(turn.get("user") or "")):
                prev_asked_grades = True
                break
    if not asks_grades and not prev_asked_grades:
        return None
    # a single named course keeps its own branch in _personal_data_answer
    fac = profile.faculty or ""
    if fac and route_lookup.find_courses(message, fac) \
            and not re.search(r"(ترم|فصل|سمستر|semester|term)", q):
        return None

    groups = _completed_term_groups(uid)
    empty_msg = ("لا توجد تقديرات مسجلة في سجلك الأكاديمي بعد. "
                 "دخّل موادك ودرجاتك من صفحة السجل الأكاديمي، وبعدها "
                 "هقدر أقولك تقديرات كل ترم من سجلك مباشرة.")
    if not groups:
        return empty_msg

    # current term: courses in progress, explicitly no grades yet
    if re.search(r"(الترم الحالي|الفصل الحالي|الترم ده|الفصل ده|"
                 r"current term|this term|this semester)", q) \
            and not re.search(r"(اخر ترم|الترم اللي قبله|قبل الاخير)", q):
        cur = [e for e in Enrollment.query.filter_by(user_id=uid).all()
               if e.course and (e.status == "in_progress"
                                or (e.grade or "").upper() == "I")]
        if not cur:
            return ("لا توجد مواد مسجلة لك في الفصل الحالي، فلا توجد "
                    "تقديرات له. آخر ترم مكتمل في سجلك هو: "
                    + groups[-1]["label"] + ".")
        lines = ["موادك المسجلة في الفصل الحالي، ولم تُسجل تقديراتها بعد:"]
        for e in sorted(cur, key=lambda x: x.course.code):
            lines.append("- المقرر: " + route_common.bidi(
                f"{e.course.name} ({e.course.code})")
                + " — التقدير: لم يُسجل بعد.")
        return "\n".join(lines)

    # previous completed term («الترم اللي قبله» / «قبل الأخير»)
    if re.search(r"(الترم اللي قبله|الترم اللي قبل|الفصل اللي قبله|"
                 r"قبل الاخير|قبل الأخير|previous term|term before)", q):
        if len(groups) < 2:
            return ("لا يوجد في سجلك ترم مكتمل قبل آخر ترم؛ المسجل عندك "
                    f"ترم مكتمل واحد فقط وهو: {groups[-1]['label']}. "
                    "لو في ترمات سابقة لسه ما دخلتهاش، دخّلها من صفحة "
                    "السجل الأكاديمي.")
        return _format_term_grades(
            groups[-2], "تقديراتك المسجلة في الترم اللي قبل آخر ترم مكتمل:")

    # last completed term
    if re.search(r"(اخر ترم|آخر ترم|اخر فصل|آخر فصل|احدث ترم|"
                 r"last term|latest term|last semester)", q):
        return _format_term_grades(
            groups[-1], "تقديراتك المسجلة في آخر ترم مكتمل:")

    # all terms
    if re.search(r"(كل الترمات|كل الفصول|جميع الترمات|كل تقديراتي|"
                 r"كل درجاتي|all terms|all my grades)", q):
        return "\n\n".join(
            _format_term_grades(g, "تقديراتك المسجلة:")
            for g in groups)

    # a named year/term
    year, ttype = _parse_year_term(q)
    if year or ttype:
        want_year = year or (getattr(profile, "current_year", 0) or 0)
        match = [g for g in groups
                 if (not want_year or g["year"] == want_year)
                 and (not ttype or g["type"] == ttype)]
        if match:
            return _format_term_grades(match[-1],
                                       "تقديراتك المسجلة في الترم المطلوب:")
        label = ""
        if want_year:
            label += f"السنة {_YEAR_AR.get(want_year, want_year)}"
        if ttype:
            label += (" — " if label else "") + f"فصل {_TERM_AR[ttype]}"
        return (f"لا توجد تقديرات مسجلة في سجلك عن {label or 'الترم المطلوب'}. "
                "الترم ده مش موجود في سجلك الحالي؛ لو خلصته فعلاً، "
                "دخّل مواده ودرجاته من صفحة السجل الأكاديمي.")

    # grades asked with no term named: the whole recorded record
    return "\n\n".join(_format_term_grades(g, "تقديراتك المسجلة:")
                        for g in groups)


def _identity_answer(uid, message, profile):
    """Identity questions («اسمي ايه؟» / «كام رقمي الجامعي؟») answered
    from the signed-in student's own profile. Checked BEFORE the query
    router in _handle_chat: «رقمي» (my number) fuzzy-matches the course
    alias «المنطق الرقمي» (Digital Logic), so the course lookup used to
    swallow «كام رقمي الجامعي؟» and answer with a course card (live
    report 2026-12-10). Short messages only, so an introduction
    («اسمي أحمد وعايز...») is never hijacked. Only recorded fields are
    stated — nothing is invented from the username."""
    if not uid or not profile:
        return None
    q = route_common.norm(message)
    if len(q.split()) > 6:
        return None
    if re.search(r"(اسمي ايه|اسمي اي|انا مين|مين انا|ما اسمي|اسمي كام|"
                 r"what'?s my name|who am i)", q):
        if (getattr(profile, "full_name", "" if "full_name" not in ("current_year",) else 0) or "").strip():
            out = f"اسمك المسجل في حسابك هو: {getattr(profile, "full_name", "" if "full_name" not in ("current_year",) else 0).strip()}."
            if (getattr(profile, "student_id", "" if "student_id" not in ("current_year",) else 0) or "").strip():
                out += f" ورقمك الجامعي: {getattr(profile, "student_id", "" if "student_id" not in ("current_year",) else 0).strip()}."
            return out
        return ("لا يوجد اسم مسجل في حسابك بعد — يمكنك إضافته من إعدادات "
                "الحساب.")
    if re.search(r"(رقمي الجامعي|رقم الطالب بتاعي|كودي الجامعي|"
                 r"رقمي كام|الرقم الجامعي بتاعي)", q):
        if (getattr(profile, "student_id", "" if "student_id" not in ("current_year",) else 0) or "").strip():
            return f"رقمك الجامعي المسجل في حسابك هو: {getattr(profile, "student_id", "" if "student_id" not in ("current_year",) else 0).strip()}."
        return ("لا يوجد رقم جامعي مسجل في حسابك بعد — يمكنك إضافته من "
                "إعدادات الحساب.")
    # «تخصصي ايه؟» is about HIM, not the faculty's departments — the
    # semantic route used to answer it with the department list even
    # after he had just told the bot his specialization (2026-12-10).
    if re.search(r"(انا في سنه كام|في سنه كام|سنتي كام|مستواي كام|"
                 r"انا سنه كام|فرقتي كام|what year am i|which year am i)", q):
        _ord = {1: "الأولى", 2: "الثانية", 3: "الثالثة", 4: "الرابعة",
                5: "الخامسة", 6: "السادسة"}
        _term_ar = {"fall": "الخريف", "spring": "الربيع",
                    "summer": "الصيفي"}
        if getattr(profile, "current_year", "" if "current_year" not in ("current_year",) else 0):
            out = (f"أنت مسجل في حسابك في السنة "
                   f"{_ord.get(getattr(profile, "current_year", "" if "current_year" not in ("current_year",) else 0), getattr(profile, "current_year", "" if "current_year" not in ("current_year",) else 0))}")
            if getattr(profile, "current_term", "" if "current_term" not in ("current_year",) else 0) in _term_ar:
                out += f"، فصل {_term_ar[getattr(profile, "current_term", "" if "current_term" not in ("current_year",) else 0)]}"
            return out + "."
        return ("لم تُسجَّل سنتك الدراسية في حسابك بعد — يمكنك إضافتها من "
                "الملف الشخصي، أو إخباري بها هنا.")
    if re.search(r"(جامعتي ايه|جامعتي اي|كليتي ايه|كليتي اي|انا في كليه ايه|"
                 r"انا في جامعه ايه)", q):
        _uni = faculties.university_name(
            faculties.university_of_faculty(profile.faculty)) \
            if profile.faculty else ""
        _fac = faculties.display_name(profile.faculty) if profile.faculty else ""
        if _fac:
            return (f"أنت مسجل في حسابك في {_fac}"
                    + (f" ب{_uni}" if _uni else "") + ".")
        return ("لم تُسجَّل كليتك في حسابك بعد — يمكنك إضافتها من "
                "الملف الشخصي.")
    if re.search(r"(مجموعتي ايه|مجموعتي اي|جروبي ايه|انا مجموعه كام|"
                 r"انا في مجموعه ايه)", q):
        if (getattr(profile, "group_name", "" if "group_name" not in ("current_year",) else 0) or "").strip():
            return f"مجموعتك المسجلة في حسابك هي: {getattr(profile, "group_name", "" if "group_name" not in ("current_year",) else 0).strip()}."
        return ("لم تُسجَّل مجموعتك في حسابك بعد — يمكنك إضافتها من "
                "الملف الشخصي، أو ستظهر تلقائياً عند ربط بيانات الجامعة.")
    if re.search(r"(معدلي كام|معدلي ايه|الجي بي ايه بتاعي|gpa بتاعي)", q):
        _enrs = Enrollment.query.filter_by(user_id=uid).all()
        if _enrs and profile.gpa:
            return (f"معدلك التراكمي المسجل في سجلك هو {profile.gpa}، "
                    f"وخلصت {profile.credit_hours_completed} ساعة معتمدة.")
        return ("لا يوجد معدل مسجل لك بعد، لأن سجلك الأكاديمي لسه فاضي "
                "في حسابك. دخّل موادك ودرجاتك من صفحة السجل الأكاديمي "
                "وهحسب لك المعدل على طول.")
    if re.search(r"(خلصت كام ساعه|ساعاتي كام|كام ساعه خلصت|"
                 r"عدد ساعاتي)", q):
        _enrs = Enrollment.query.filter_by(user_id=uid).all()
        if _enrs:
            return (f"خلصت {profile.credit_hours_completed} ساعة معتمدة "
                    f"من إجمالي {profile.total_hours} ساعة للتخرج، حسب "
                    f"المواد المسجلة في سجلك.")
        return ("لسه ما فيش مواد مسجلة في سجلك، فمش معروف خلصت كام "
                "ساعة. دخّل موادك ودرجاتك من صفحة السجل الأكاديمي "
                "وهتظهر ساعاتك هنا.")
    if re.search(r"(تخصصي ايه|تخصصي اي|قسمي ايه|قسمي اي|انا تخصصي|"
                 r"ايه تخصصي|اي تخصصي)", q):
        _spec_ar = {"ai": "الذكاء الاصطناعي",
                    "cyber_security": "الأمن السيبراني",
                    "bioinformatics": "المعلوماتية الحيوية"}
        if profile.specialization in _spec_ar:
            return (f"تخصصك المسجل في حسابك هو: "
                    f"{_spec_ar[profile.specialization]}.")
        return ("لم يُسجَّل لك تخصص في حسابك بعد — التخصص يبدأ من "
                "المستوى الثالث، ويمكنك إخباري به أو تسجيله من صفحتك.")
    return None

def _personal_data_answer(uid, message, profile):
    """Deterministic chat answers from the student's OWN recorded data —
    quiz grades (32), per-course attendance (34), his dates incl.
    'what do I have tomorrow?' (36-38). Returns reply text or None."""
    if not uid or not profile:
        return None
    identity = _identity_answer(uid, message, profile)
    if identity:
        return identity
    from datetime import date, timedelta
    q = route_common.norm(message)
    fac = profile.faculty or ""
    named = route_lookup.find_courses(message, fac) if fac else []
    named_codes = {c["code"] for c in named}

    if any(w in q for w in ("كويز", "quiz", "اختبار قصير", "امتحان قصير")):
        rows = QuizGrade.query.filter_by(user_id=uid) \
            .order_by(QuizGrade.id.desc()).all()
        if named_codes:
            rows = [r for r in rows if r.course_code in named_codes]
        if not rows:
            return ("لا توجد درجات كويزات مسجلة لك حتى الآن"
                    + (f" في مقرر {sorted(named_codes)[0]}" if named_codes else "")
                    + ". تُسجل الدرجات عند رفعها من مرشدك الأكاديمي.")
        lines = ["درجات الكويزات المسجلة لك:"]
        for r in rows[:10]:
            lines.append(f"- {route_common.bidi(r.course_code)} — {route_common.bidi(r.quiz_title)}: "
                         f"{r.score:g} من {r.max_score:g}")
        return "\n".join(lines)

    if any(w in q for w in ("غياب", "حضور", "attendance", "absen")):
        rows = _attendance_rows(uid)
        if named_codes:
            rows = [r for r in rows if r["course_code"] in named_codes]
        if not rows:
            return ("لا توجد بيانات حضور مسجلة لك"
                    + (f" في مقرر {sorted(named_codes)[0]}" if named_codes else "")
                    + " حتى الآن. بيانات الحضور تُستلم من منصة الجامعة "
                      "وتُضاف إلى سجلك تلقائياً.")
        lines = ["حضورك المسجل لكل مقرر:"]
        for r in rows:
            src = {"platform": "بيانات منصة الجامعة",
                   "trial": "إدخال تجريبي منك (غير موثّق)"}.get(r["source"], "")
            lines.append(
                f"- {route_common.bidi(r['course_code'])} ({r['session_type_label']}): حضرت "
                f"{r['sessions_attended']} من "
                f"{r['sessions_held']} جلسة ({r['rate']}%) — غياب "
                f"{r['absences']} مرة، ويتبقى لك {r['remaining_absences']} "
                f"غياب قبل النزول عن حد الـ 75% ({src})")
            if r["at_risk"]:
                lines.append("  تنبيه: نسبتك في هذا المقرر أقل من 75% — "
                             "راجع مرشدك الأكاديمي فوراً.")
            if r.get("warning_text"):
                lines.append("  " + r["warning_text"])
        return "\n".join(lines)

    # Course-grade questions («تقديري في CSC125 إيه؟») are answered from
    # the student's own enrollment record — including the honest
    # no-grade-yet case. Without this branch the question fell through
    # to the model, which could wrongly claim a real curriculum course
    # is not in the curriculum (observed in live testing 2026-12-10).
    # Hypotheticals («لو نجحت في... أقدر أسجل إيه؟») are NOT record
    # questions and keep routing normally.
    _hypothetical = any(w in q for w in (
        "لو ", "افترض", "اقدر اسجل", "ينفع اسجل", "هقدر", "هيبقي",
        "what if", "if i pass", "if i fail"))
    _grade_ask = re.search(
        r"(تقديري|درجتي|نتيجتي|جبت كام|جبت ايه|جايب كام|my grade|"
        r"what did i get)", q)
    _pass_ask = (len(q.split()) <= 6 and re.search(
        r"(نجحت|رسبت|عديت|did i pass|did i fail)", q))
    if named and not _hypothetical and (_grade_ask or _pass_ask):
        lines = []
        for c in named:
            label = route_common.bidi(f"{c['name']} ({c['code']})")
            enr = (Enrollment.query.join(Course)
                   .filter(Enrollment.user_id == uid,
                           Course.code == c["code"]).first())
            if enr is None:
                lines.append(
                    f"المقرر: {label}\n"
                    "الدرجة المسجلة: لا توجد درجة مسجلة لك في هذا المقرر "
                    "حتى الآن. المقرر موجود في منهج كليتك، لكن لم تُسجل لك "
                    "درجة فيه بعد.")
            elif enr.status == "in_progress" or enr.grade == "I":
                lines.append(
                    f"المقرر: {label}\n"
                    "الحالة: مسجل لك في الفصل الدراسي الحالي، ولم تُسجل "
                    "درجته بعد.")
            elif enr.grade == "W":
                lines.append(
                    f"المقرر: {label}\n"
                    "الحالة: مسجل في سجلك منسحباً منه (W)، ولا توجد له "
                    "درجة.")
            else:
                outcome = {"passed": "ناجح فيه",
                           "failed": "راسب فيه"}.get(enr.status, "")
                lines.append(
                    f"المقرر: {label}\n"
                    f"الدرجة المسجلة: {route_common.bidi(enr.grade)}"
                    + (f"\nالنتيجة: {outcome}" if outcome else ""))
        return "\n\n".join(lines)

    if re.search(r"(موادي ايه|موادي اي|ايه موادي|موادى|my courses)", q):
        _enrs = [e for e in Enrollment.query.filter_by(user_id=uid).all()
                 if e.course]
        if not _enrs:
            return ("لا توجد مواد مسجلة في سجلك بعد. دخّل موادك ودرجاتك "
                    "من صفحة السجل الأكاديمي، وبعدها هقدر أقولك موادك "
                    "ومعدلك وخطتك. ولو قصدك مواد ترم معين في المنهج، "
                    "قولي السنة والترم.")
        _cur = [e for e in _enrs if e.status == "in_progress"]
        _done = [e for e in _enrs if e.status != "in_progress"]
        lines = []
        if _cur:
            lines.append("موادك المسجلة في الفصل الحالي:")
            lines += [f"- {route_common.bidi(e.course.name + ' (' + e.course.code + ')')}"
                      for e in _cur]
        if _done:
            lines.append(f"ومسجل في سجلك {len(_done)} مادة من فصول "
                         f"سابقة بدرجاتها.")
        return "\n".join(lines)

    personal_ctx = any(w in q for w in ("عندي", "محاضرات", "امتحان",
                                         "مواعيدي", "جدولي"))
    wants_tomorrow = personal_ctx and any(
        w in q for w in ("بكره", "غدا", "tomorrow"))
    wants_today = personal_ctx and any(
        w in q for w in ("النهارده", "اليوم", "today"))
    wants_dates = any(w in q for w in ("مواعيدي", "امتحاناتي", "جدولي",
                                       "عندي ايه", "schedule"))
    if wants_tomorrow or wants_today or wants_dates:
        target = date.today() + timedelta(days=1 if wants_tomorrow else 0)
        items = []
        for d in _student_dates(profile, days_ahead=30):
            if d["occurs_on"] == target.isoformat():
                items.append(d)
        if wants_tomorrow or wants_today:
            label = "غداً" if wants_tomorrow else "اليوم"
            if not items:
                return (f"لا توجد لديك مواعيد أو محاضرات مسجلة {label} "
                        f"({target.isoformat()}) في بيانات كليتك الحالية.")
            lines = [f"{label} ({target.isoformat()}) لديك:"]
            for d in items:
                lines.append(f"- {route_common.bidi(d['title'])}"
                             + (f" ({route_common.bidi(d['course_code'])})" if d["course_code"] else "")
                             + (f" — {d['time_text']}" if d["time_text"] else "")
                             + (f" — {d['location']}" if d["location"] else "")
                             + (f" — {d['details']}" if d["details"] else ""))
            return "\n".join(lines)
        upcoming = _student_dates(profile, days_ahead=30)[:10]
        if not upcoming:
            return "لا توجد مواعيد مسجلة لك في بيانات كليتك الحالية."
        lines = ["أقرب مواعيدك وجدولك:"]
        for d in upcoming:
            lines.append(f"- {d['occurs_on']}: {route_common.bidi(d['title'])}"
                         + (f" — {d['time_text']}" if d["time_text"] else "")
                         + (f" — {d['location']}" if d["location"] else ""))
        return "\n".join(lines)
    return None
