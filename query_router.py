# -*- coding: utf-8 -*-
"""
Query router - three routes before Gemini
=========================================
 1. Registration Rules   (route_registration)  rule-table answers (hours cap by GPA, ...)
 2. Exact Course Lookup  (route_lookup)        fixed facts about one course / the courses of a level+semester
 3. Semantic Search      (route_semantic)      FAQ (colloquial questions) + regulation passages, BGE-M3
 -> nothing matched: returns None and the caller sends the question to the Gemini agent.

Each route returns None when it is not sure, so a wrong guess costs one extra step, never a
wrong answer. Questions about the student's own record skip the generic semantic route and go
to the agent (it has the DB tools).

Follow-ups: a short message such as "والصيفي؟" or "طب ومتطلباتها؟" has no meaning alone. When the
previous question was a registration or course question, the follow-up is joined to it and routed
again ("history" = the session's list of {"user", "bot"} turns).
"""
import re

import faculties
import route_lookup
import route_registration
import route_semantic
from route_common import detect_lang, is_personal, norm, prefix

_FOLLOWUP = re.compile(r"^(و|طب|طيب|ولو|وكمان|يعني|وبالنسبه|وفي|ولا|لا|لأ|مش كده|what about|how about|and |also )|"
                       r"(ساعاتها|ساعاته|متطلباتها|متطلباته|بتتدرس|فيها|بتاعتها|"
                       # pronoun/correction references to the course above:
                       # "لا هيا بتقفل مواد" must join the previous course,
                       # never reach the model alone (live bug 2026-12-11)
                       r"(هيا|هي|دي|ده) (بتقفل|بيقفل|تقفل|بتفتح|بيفتح)|"
                       r"^(هيا|هي|دي|ده) )")
_MAX_FOLLOWUP_WORDS = 7


def _total_hours_answer(message, slug):
    """Clear total-graduation-hours fact from the faculty's own rules.
    Deterministic so neither the per-term cap table nor a loose FAQ
    overlap (graduation project) can capture the question."""
    text = norm(message)
    if not (re.search(r"(تخرج|اتخرج|graduat)", text)
            and re.search(r"(ساعه|ساعات|hours?)", text)):
        return None
    if re.search(r"(مشروع|project|ترم|فصل|اسجل|تسجيل|مسموح|semester|register)", text):
        return None
    total = faculties.academic_rules(slug).get("total_hours")
    if not total:
        return None
    lang = detect_lang(message)
    if lang == "en":
        return prefix(lang) + f"The total number of credit hours required for graduation is {total}."
    return prefix(lang) + f"إجمالي الساعات المعتمدة المطلوبة للتخرج {total} ساعة."


def _route_once(message, slug, student, extra_chunks):
    total = _total_hours_answer(message, slug)
    if total:
        return {"route": "semantic", "reply": total, "kind": "faq",
                "id": "total_hours", "score": 1.0}
    # a message that names a specific course ("كام ساعة مادة CSC124") or asks for the courses of a
    # semester is a course fact, not a load-cap question, even though both use "كام ساعة / كام مادة"
    ordered = [("registration", lambda: route_registration.answer(message, slug, student)),
               ("lookup", lambda: route_lookup.answer(
                   message, slug,
                   student_spec=(student or {}).get("specialization")))]
    if route_lookup.find_courses(message, slug) or route_lookup.is_listing(message, slug):
        ordered.reverse()
    for name, fn in ordered:
        reply = fn()
        if reply:
            return {"route": name, "reply": reply}
    if not is_personal(message):
        hit = route_semantic.decide(message, slug, extra_chunks)
        if hit:
            return {"route": "semantic", "reply": hit["reply"], "kind": hit["kind"],
                    "id": hit["id"], "score": hit["score"]}
    return None


def _last_user_message(history):
    for turn in reversed(history or []):
        text = (turn.get("user") or "").strip() if isinstance(turn, dict) else str(turn).strip()
        if text:
            return text
    return None


def _join_with_previous(prev, message, slug):
    """Message to route again for a follow-up, or None if the previous turn was not routable."""
    courses = route_lookup.find_courses(prev, slug)
    if courses and not route_lookup.find_courses(message, slug):
        return " ".join(c["code"] for c in courses[:2]) + " " + message      # "طب ومتطلباتها؟" -> CSC124 ...
    if route_lookup.is_listing(prev, slug):
        # A follow-up naming a NEW level/semester replaces the old one.
        # Joining the texts verbatim («اي مواد سنه اولى» + «و تانيه؟»)
        # made the listing parser take the FIRST level it saw and repeat
        # year one (live report 2026-12-10).
        new_level = route_lookup.followup_level(message)
        new_sem = route_lookup.followup_semester(message)
        if new_level:
            joined = f"مواد سنة {route_lookup._ORD_WORD[new_level]}"
            if new_sem:
                joined += f" ترم {route_lookup._ORD_WORD[new_sem]}"
            return joined
        if new_sem:
            prev_level = route_lookup.listing_level_of(prev)
            if prev_level:
                return (f"مواد سنة {route_lookup._ORD_WORD[prev_level]} "
                        f"ترم {route_lookup._ORD_WORD[new_sem]}")
        return prev + " " + message
    if route_registration.answer(prev, slug):
        return prev + " " + message                                         # "والصيفي؟" -> اسجل كام ساعه والصيفي
    return None


def route(message, slug, student=None, extra_chunks=None, history=None):
    """Returns {"route": name, "reply": text, ...} or None."""
    first = _route_once(message, slug, student, extra_chunks)
    if first:
        return first
    words = len(norm(message).split())
    if history and words <= _MAX_FOLLOWUP_WORDS and _FOLLOWUP.search(norm(message)):
        prev = _last_user_message(history)
        joined = _join_with_previous(prev, message, slug) if prev else None
        if joined:
            again = _route_once(joined, slug, student, extra_chunks)
            if again and again["route"] in ("registration", "lookup"):
                again["followup"] = True
                return again
    return None
