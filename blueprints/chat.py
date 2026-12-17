# -*- coding: utf-8 -*-
"""Chat brain wiring: Gemini setup, routing layers, conversation
context/memory, /chat + /get_chats — Blueprint extracted from app.py
(2026-12-11, split stage 4).
"""
import hashlib
import os
import re
import time

from flask import (Blueprint, has_request_context, jsonify, request,
                   session)
from google import genai
from google.genai import types as genai_types

import agent_brain
import faculties
import query_router
import route_common
import route_lookup
import route_semantic
from helpers import (CLARIFY_REPLY, _attendance_rows, _bot_chunks,
                     _is_gibberish, _names_a_course, _smalltalk_reply,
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

GENERAL_INSTRUCTION = """You are a friendly academic advisor chatbot. The student has not told you their faculty yet, and you do NOT know which university they belong to — never name or assume any specific university.
Chat naturally and briefly in the student's language (Egyptian Arabic when they write Arabic).
Do NOT state any fact about this student's courses, credit hours, regulations, registration or grades: you do not know their faculty. General scientific concepts (what machine learning is, differences between concepts, study guidance) you MAY explain from your own knowledge.
If they ask about those things, ask which faculty they are in.
If the student's message is unclear or unintelligible, do NOT guess a topic and do NOT answer a question they did not ask: politely ask them to clarify what they mean (in their language, e.g. "قصدك إيه؟ ممكن توضح سؤالك؟").
No markdown, no bullet points, no lists. Sound like a normal person chatting on WhatsApp."""

def get_system_instruction(faculty_slug=None, university_name=None):
    if not faculty_slug:
        return GENERAL_INSTRUCTION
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
    return f"""You are a friendly human academic advisor for {uni_name}, currently helping a student of {fac_name}.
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
3. Ordinary conversation, feelings, study advice and general guidance: reply naturally and warmly like a human advisor. General scientific concepts (what machine learning is, how a concept works, differences between concepts) you MAY explain from your own knowledge, and published course-content passages provided to you are the faculty's own material for course content — prefer them. But faculty/regulation facts and numbers (hours, prerequisites, deadlines, registration rules, fees) come ONLY from the provided data — if a regulation fact is not in the data given to you, say it is not available to you and point the student to student affairs or his academic advisor. Never invent a number, a rule, a course or a deadline.
4. DO NOT use any markdown formatting (no asterisks **, no hash #). DO NOT use bullet points or numbered lists.
5. DO NOT output any code or JSON. Speak exactly like a normal person chatting on WhatsApp.
6. If the student shares their academic data (credit hours, GPA, attendance), calculate their eligibility naturally in conversation and prefix with "📊 (تحليل البيانات): ".
7. Respond in the same language the student uses (Arabic or English), and be extremely empathetic and warm.
8. FORMATTING with English course names/codes inside Arabic replies: never embed several English names in one Arabic sentence (it renders scrambled). Put each fact on its own line with a short Arabic label, e.g. «المقرر: <English name> (<code>)» then «عدد الساعات: 3» then «المتطلب السابق: <code> — <English name>», and list multiple courses one per line. This labelled-lines format is the one exception to rule 4's no-lists rule.
9. Short follow-ups («طب والتانية؟», «والمادة دي؟») refer to the conversation above: resolve them from the history and answer directly. Only when a message is truly unintelligible even with the history, politely ask the student to clarify (e.g. "قصدك إيه؟ ممكن توضح سؤالك؟"). Never ask for clarification when the history makes the meaning clear."""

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

def visitor_reply(message, faculty_slug, history=None):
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
            get_system_instruction(faculty_slug)
            + route_semantic.context_for(message, faculty_slug,
                                         _bot_chunks(faculty_slug))
            + "\n=== VISITOR MODE ===\nYou are answering a public visitor "
              "asking about this faculty and admission. You have NO student "
              "record and must never invent or reveal personal data. If he "
              "asks about his own grades/plan, tell him to sign in as a "
              "student. Faculty facts come only from the provided data; "
              "general scientific concepts may be explained normally.")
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
    out = {"specialization": p.specialization or "undecided"}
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
    grades_txt = ", ".join(f"{e.course.code}={e.grade}" for e in enrs if e.course) or "no grades yet"
    summary = (f"faculty={faculties.display_name(profile.faculty) or 'unknown'}; "
               f"specialization={profile.specialization}; GPA={profile.gpa}; "
               f"hours={profile.credit_hours_completed}/{profile.total_hours}; level={profile.level}; "
               f"attendance={profile.attendance_rate}%; semesters_completed={profile.derived_semesters_completed()}; "
               f"training={'done' if profile.training_done else 'not done'}; grades: {grades_txt}")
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
                system_instruction=(get_system_instruction(data.get("_faculty"))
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
        if uid:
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

ROUTE_LABELS = {"registration": "قواعد التسجيل", "lookup": "بيانات المادة",
                "personal": "بياناتك المسجلة",
                "semantic": "اللايحة", "gemini": "Gemini"}

def _reply_json(reply, session_id, route):
    out = {"reply": reply, "session_id": session_id, "route": route}
    if SHOW_ROUTE and route in ROUTE_LABELS:
        out["route_label"] = ROUTE_LABELS[route]
    return jsonify(out)

def _log_chat(user_message, bot_reply, session_id, route=""):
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

def _handle_chat(data):
    global model, model_idx
    try:
        user_message = data.get("message", "").strip()
        session_id   = data.get("session_id", "default")
        data.setdefault("_start", time.time())
        if not user_message:
            return jsonify({"error": "No message provided"}), 400

        # 0z) live-round issue 1: greetings / small talk get a warm short
        # reply BEFORE the gibberish gate — «السلام عليكم» is conversation,
        # not keyboard mash.
        smalltalk = _smalltalk_reply(user_message)
        if smalltalk:
            _log_chat(user_message, smalltalk, session_id, "greeting")
            chat_sessions.setdefault(session_id, []).append(
                {"user": user_message, "bot": smalltalk})
            return _reply_json(smalltalk, session_id, "greeting")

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
        cache_key = _cache_key(fac_slug, user_message, uid) + (_data_version(fac_slug),)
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
                   if profile else None)
               # owner's directive 2026-12-10: ordinary speech is
               # Gemini's, equipped with ALL the data it needs — the
               # retrieved FAQ/regulation context for this message rides
               # along with the student record, memory and tools.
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
        if user_id:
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
        if (profile.full_name or "").strip():
            out = f"اسمك المسجل في حسابك هو: {profile.full_name.strip()}."
            if (profile.student_id or "").strip():
                out += f" ورقمك الجامعي: {profile.student_id.strip()}."
            return out
        return ("لا يوجد اسم مسجل في حسابك بعد — يمكنك إضافته من إعدادات "
                "الحساب.")
    if re.search(r"(رقمي الجامعي|رقم الطالب بتاعي|كودي الجامعي|"
                 r"رقمي كام|الرقم الجامعي بتاعي)", q):
        if (profile.student_id or "").strip():
            return f"رقمك الجامعي المسجل في حسابك هو: {profile.student_id.strip()}."
        return ("لا يوجد رقم جامعي مسجل في حسابك بعد — يمكنك إضافته من "
                "إعدادات الحساب.")
    # «تخصصي ايه؟» is about HIM, not the faculty's departments — the
    # semantic route used to answer it with the department list even
    # after he had just told the bot his specialization (2026-12-10).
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
