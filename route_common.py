# -*- coding: utf-8 -*-
"""Shared helpers for the three question routes (text normalisation, reply prefix)."""
import re

import faculties

# The small tag printed in front of route answers. Empty = no tag (the "who answered" label under
# the reply, SHOW_ROUTE in app.py, is separate).
PREFIX = ""
PREFIX_EN = ""

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")

# Questions about the student's own record belong to the agent (tools + DB), not to a
# generic rule/knowledge answer.
_PERSONAL = re.compile(
    r"(معدلي|ساعاتي|درجاتي|موادي|مستواي|my (gpa|grades|hours|level|courses|record)|"
    r"اقدر اتخرج|هتخرج|can i graduate|ينفع اتخرج|خطه? الترم|خطتي|plan my|"
    # live-round issue 1: identity questions belong to the student's own
    # record too — the semantic route must not guess at them.
    r"اسمي ايه|اسمي اي|انا مين|مين انا|ما اسمي|رقمي الجامعي)")


def detect_lang(text):
    """\"ar\" when the message has any Arabic letter, else \"en\" (course names stay English inside Arabic questions)."""
    return "ar" if re.search(r"[\u0600-\u06FF]", text or "") else "en"


def prefix(lang):
    return PREFIX_EN if lang == "en" else PREFIX


def bidi(text):
    """Wrap a Latin run (English course name/code) in Unicode bidi isolates
    (FSI…PDI) so it cannot scramble the Arabic around it in any renderer
    (live bug 2026-12-12: the AI216 card rendered as one unreadable mixed
    paragraph). Invisible characters; the visible text is unchanged."""
    return "\u2068" + str(text) + "\u2069"


def norm_digits(text):
    return (text or "").translate(_AR_DIGITS)


def norm(text):
    """Lowercase, Arabic letter variants unified, Arabic digits -> latin."""
    return faculties.normalize(norm_digits(text))


def is_personal(text):
    return bool(_PERSONAL.search(norm(text)))


# A message is "about the faculty" when it touches courses, hours, registration, grades, regulations...
# Small talk ("عامل ايه", "thanks") is not: it is answered without asking for the faculty first.
_ACADEMIC = re.compile(
    r"(ماده|مواد|مقرر|منهج|ساعه|ساعات|كريديت|ترم|فصل دراسي|سمستر|تسجيل|اسجل|سجل|معدل|درجه|درجات|تقدير|"
    r"لايحه|قانون|شروط|متطلب|تخرج|اتخرج|مستوي|سنه اولي|سنه تانيه|سنه تالته|سنه رابعه|فرقه|تخصص|قسم|"
    r"امتحان|غياب|حضور|انذار|فصلوني|رسوب|رسبت|نجحت|مشروع|تدريب|جدول|دكتور|محاضر|معمل|صيفي|"
    r"عبء|اسحب|حذف ماده|اضافه ماده|تحويل|"
    r"gpa|credit|hours?|course|courses|prerequisite|prereq|semester|term|register|registration|regulation|"
    r"graduat|grade|grades|exam|attendance|warning|probation|level|major|department|curriculum|"
    r"syllabus|elective|training|project|lecture|schedule|transcript|enroll)")


def is_academic(text):
    """True when the message is about the faculty (courses, hours, rules, record...)."""
    t = norm(text)
    return bool(_ACADEMIC.search(t) or re.search(r"(?<![a-z0-9])[a-z]{2,4}(?:\s*-?\s*\d{3}|\d{2}[a-z]?)(?![a-z0-9])", t))
