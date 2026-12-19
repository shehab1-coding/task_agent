# -*- coding: utf-8 -*-
"""
Phase 3 - Agent Brain (Gemini function calling)
===============================================
Wires Gemini to the deterministic Python tools from agent_tools.py.

Flow: the user's message goes to Gemini together with tool declarations.
If Gemini decides it needs student data or a calculation, it returns function
calls; we execute them locally (they read the logged-in student's record from
the DB - never invented data), send the results back, and Gemini writes the
final professional reply. Loop is capped to avoid runaway calls.

app.py calls run_agent() from _handle_chat(). Everything the tools need is
passed through `ctx` so this module never imports app (no circular imports).
"""

import time

# google.genai is the supported SDK; google.generativeai is deprecated
# (migrated 2026-12-10, post-judging review).
from google import genai
from google.genai import types

import agent_tools


def _function_calls(response):
    """Tool calls from a response (google.genai exposes them directly)."""
    try:
        return [fc for fc in (response.function_calls or [])
                if getattr(fc, "name", "")]
    except Exception:
        return []


def _split_memory_footer(text):
    """Split the model's reply into (visible reply, facts to remember).
    The model is instructed to end every reply with:
        [[MEMORY]]
        one short fact per line, or NONE
        [[/MEMORY]]
    The footer is never shown to the student."""
    if not text or "[[MEMORY]]" not in text:
        return text, []
    head, _, tail = text.partition("[[MEMORY]]")
    block, _, _ = tail.partition("[[/MEMORY]]")
    facts = []
    for line in block.strip().splitlines():
        f = line.strip().lstrip("-•* ").strip()
        if f and f.upper() != "NONE":
            facts.append(f[:300])
    return head.strip(), facts[:5]


def _final_text(response):
    try:
        parts = response.candidates[0].content.parts
    except Exception:
        return ""
    return "".join(getattr(p, "text", "") or "" for p in parts).strip()


# ─── Tool declarations shown to Gemini ────────────────────────────────────────
AGENT_TOOLS = [
    {
        "name": "get_student_progress",
        "description": "Get the logged-in student's real academic record: completed hours, GPA, level, passed/failed/in-progress courses, training status.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "check_graduation_eligibility",
        "description": "Check whether the logged-in student can graduate now: per-requirement results (hours, GPA, attendance, duration, training, graduation project) and overall verdict.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "check_course_eligibility",
        "description": "Check if the logged-in student can register a specific course now (prerequisites, already passed, graduation-project 70% rule).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "course_code": {"type": "STRING", "description": "Official course code, e.g. CSC222 or AI216"},
            },
            "required": ["course_code"],
        },
    },
    {
        "name": "plan_next_semester",
        "description": "Suggest courses for the student's next semester: respects the official load cap (18h / 21h if GPA>=3 / 15h or 12h on probation / 9h summer), max 7 courses, prerequisites, and puts failed-course retakes first.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "semester_type": {"type": "STRING",
                                  "description": "fall, spring or summer",
                                  "enum": ["fall", "spring", "summer"]},
            },
        },
    },
    {
        "name": "simulate_gpa",
        "description": "What-if projection: given planned grades for courses, compute the projected GPA/hours/level. Retakes follow the official rule (latest grade counts, capped at B = 3.0).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "planned_grades": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "course_code": {"type": "STRING"},
                            "grade": {"type": "STRING",
                                      "description": "A+, A, A-, B+, B, B-, C+, C, C-, D+, D, D-, F"},
                        },
                        "required": ["course_code", "grade"],
                    },
                },
            },
            "required": ["planned_grades"],
        },
    },
    {
        "name": "remember_fact",
        "description": "Save a durable fact about the student (goal, preference, constraint, plan for future semesters) so it is remembered in future chats. Use it when the student states something worth remembering; do not ask permission.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "fact": {"type": "STRING", "description": "short fact in the student's own words (Arabic is fine)"},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "grades_needed_for_target_gpa",
        "description": "Compute the average grade points the student needs over the next N credit hours to reach a target GPA, and whether it is possible.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_gpa": {"type": "NUMBER"},
                "planned_hours": {"type": "INTEGER"},
            },
            "required": ["target_gpa", "planned_hours"],
        },
    },
]


def _execute_tool(name, args, ctx):
    """Run one declared tool against the student's real data."""
    db, Course, Enrollment, profile = ctx["db"], ctx["Course"], ctx["Enrollment"], ctx["profile"]
    try:
        if name == "get_student_progress":
            return agent_tools.get_student_progress(db, Enrollment, profile)
        if name == "check_graduation_eligibility":
            return agent_tools.check_graduation_eligibility(db, Enrollment, profile)
        if name == "check_course_eligibility":
            return agent_tools.check_course_eligibility(db, Course, Enrollment, profile,
                                                        args.get("course_code", ""))
        if name == "plan_next_semester":
            return agent_tools.plan_next_semester(db, Course, Enrollment, profile,
                                                  args.get("semester_type", "fall"))
        if name == "simulate_gpa":
            return agent_tools.simulate_gpa(db, Course, Enrollment, profile,
                                            args.get("planned_grades", []))
        if name == "grades_needed_for_target_gpa":
            return agent_tools.grades_needed_for_target_gpa(db, Enrollment, profile,
                                                            float(args.get("target_gpa", 2.0)),
                                                            int(args.get("planned_hours", 18)))
        if name == "remember_fact":
            if not profile:
                return {"error": "no profile"}
            fact = str(args.get("fact", "")).strip()[:300]
            if not fact:
                return {"error": "empty fact"}
            MemoryNote = ctx["MemoryNote"]
            exists = (db.session.query(MemoryNote)
                      .filter_by(user_id=profile.user_id, fact=fact).first())
            if not exists:
                db.session.add(MemoryNote(user_id=profile.user_id, fact=fact))
                db.session.commit()
            return {"saved": True}
        return {"error": f"unknown tool: {name}"}
    except Exception as e:  # never let a tool crash the chat
        return {"error": f"{type(e).__name__}: {e}"}


AGENT_INSTRUCTIONS = """
=== AGENT TOOLS (IMPORTANT) ===
You have tools that read THIS student's real academic record from the database
and run official calculations. Rules:
1. When the student asks about their own data (their GPA, hours, level,
   grades, graduation status, what to register, what-if scenarios), you MUST
   call the matching tool instead of guessing or asking them to retype data.
2. Use the student's real numbers from the tool result in your reply.
3. When the student shares new grades or updates their data, still call the
   tools to see the updated record before analyzing.
4. The student's registered current_year/current_term (in the snapshot and
   the record tool) are authoritative for which year he is in; "level" only
   reflects completed hours entered so far and is the lowest for a new
   empty record — never call him a first-year from it. If current_year is
   0/not recorded, ask instead of assuming.
   The student's current record snapshot (STUDENT RECORD NOW) is provided below.
   For simple questions about their GPA, hours or level, answer directly
   from the snapshot WITHOUT calling tools, to save requests. Call a tool only
   for calculations (planning, what-if simulation, eligibility checks) or when
   the snapshot looks stale.
   GRADES ARE NEVER YOURS TO WRITE: never state, copy or invent a grade for
   any course or term. The only real grades are those listed under
   recorded_grades_by_term in the snapshot, each under its own term;
   current-term courses have NO grade yet. If asked about grades that are
   not listed there, say that term/course is not in his record and ask him
   to enter it. Never attach a grade from one course or term to another.
5. Keep the reply style rules above (prefixes, no markdown, formal and
   concise tone). No endearments, religious or emotional phrases, and no
   greeting unless the student greeted first. Never use «معاكي دايماً»,
   «يسعدني أرد عليكي في أي حاجة», «يا حبيبتي» or «جزاك الله خيراً على
   سؤالك», and never comment on appearance or clothing. Topics wholly
   outside study/university life (clothing, fashion, relationships,
   entertainment) are not answered: briefly and formally apologise that
   you are an academic advisor and can help with study, regulations,
   courses and the study plan. Useful ordinary questions related to
   study, university life, specialization, study skills, career future,
   or general scientific concepts may still be answered naturally,
   briefly and formally, even when they are not in the regulation.
   If the message contains more than one question, answer EVERY question
   in it, each under its own short heading in order — never answer only
   the last one and never drop a question. At most one brief greeting for
   the whole reply, and never repeat the same fact between parts.
6. STUDENT MEMORY (if present below) lists facts the student told you in past
   chats - treat them as true and use them naturally in your reply.
7. MEMORY EXTRACTION (REQUIRED, every reply): at the very end of EVERY reply,
   append exactly this block:
   [[MEMORY]]
   one short durable fact per line, in the student's own words, or NONE
   [[/MEMORY]]
   Save durable personal facts only: goals, plans, preferences, constraints,
   struggles (e.g. "بفكر أخد ماجستير بعد التخرج", "بتلخبط في الخوارزميات",
   "مش بعرف أذاكر الصبح"). Do NOT save questions, greetings, small talk,
   grades (already in the record), or one-off requests - write NONE then.
   Never mention this block to the student.
"""


def run_agent(user_message, history, ctx, max_rounds=3):
    """
    One chat turn with tool access.
    history: gemini-format history list (user/model parts), as built in app.py.
    ctx: {"db","Course","Enrollment","profile","model_name","api_key","system_instruction"}
    Returns the reply text.
    """
    client = genai.Client(api_key=ctx["api_key"])
    no_tools = bool(ctx.get("no_tools"))
    tools = None if no_tools else [types.Tool(function_declarations=[
        types.FunctionDeclaration(name=t["name"], description=t["description"],
                                  parameters=t["parameters"])
        for t in AGENT_TOOLS
    ])]
    system_instruction = ctx["system_instruction"] + ("" if no_tools else "\n" + AGENT_INSTRUCTIONS)
    if not no_tools and ctx.get("student_summary"):
        system_instruction += ("\n=== STUDENT RECORD NOW (pre-fetched, saves tool calls) ===\n"
                               + ctx["student_summary"])
    if not no_tools and ctx.get("student_memory"):
        system_instruction += ("\n=== STUDENT MEMORY (facts from past chats) ===\n"
                               + ctx["student_memory"])
    timeout = ctx.get("timeout", 120)
    deadline = ctx.get("deadline")

    def _check_deadline():
        remaining = (deadline - time.time()) if deadline else timeout
        if remaining <= 5:
            raise TimeoutError("chat time budget exceeded (timeout)")
        return min(timeout, remaining)

    # history arrives as [{"role": "user"/"model", "parts": ["text"]}]
    hist = [types.Content(role=h["role"],
                          parts=[types.Part(text=p) for p in h["parts"]])
            for h in (history or [])]
    chat = client.chats.create(
        model=ctx["model_name"],
        config=types.GenerateContentConfig(
            system_instruction=system_instruction, tools=tools,
            http_options=types.HttpOptions(
                timeout=int(_check_deadline() * 1000),
                retry_options=ctx.get("retry"))),
        history=hist)

    print(f"[brain] sending to {ctx['model_name']} (timeout {timeout}s)...", flush=True)
    try:
        response = chat.send_message(user_message)
    except Exception as e:
        print(f"[brain] error from {ctx['model_name']}: {e}", flush=True)
        raise

    for round_no in range(1, max_rounds + 1):
        fcs = _function_calls(response)
        if not fcs:
            break
        print(f"[brain] round {round_no}: running tools {[fc.name for fc in fcs]}", flush=True)
        replies = []
        for fc in fcs:
            result = _execute_tool(fc.name, dict(fc.args or {}), ctx)
            replies.append(types.Part.from_function_response(
                name=fc.name, response={"result": result}))
        try:
            _check_deadline()
            response = chat.send_message(replies)
        except Exception as e:
            print(f"[brain] error in tool round {round_no} ({ctx['model_name']}): {e}", flush=True)
            raise

    text = _final_text(response)
    if text:
        reply, facts = _split_memory_footer(text)
        save_fact = ctx.get("save_fact")
        if save_fact and facts:
            for f in facts:
                save_fact(f)
        return reply
    pending = len(_function_calls(response))
    print(f"[brain] no final text from {ctx['model_name']}: loop ended "
          f"({pending} tool call(s) still pending)", flush=True)
    raise RuntimeError(f"model returned no final text (Unavailable): "
                       f"ended with {pending} pending tool call(s)")
