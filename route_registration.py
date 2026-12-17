# -*- coding: utf-8 -*-
"""
Route 1 - Registration Rules
============================
Deterministic answers for questions whose answer is a fixed rule of the registration
system: the credit-hour cap by GPA, the cap in the summer semester, the max number of
courses. No LLM, no embeddings: a rule table read from faculties/<slug>/config.json
(rules.registration) so every faculty brings its own numbers.

answer(message, slug, student=None) -> reply text, or None when this is not a
registration-rules question (or the faculty has no rule table / the GPA is unknown).
`student` is {"gpa": float, "hours": int} for a logged-in student, else None.
"""
import re

import faculties
from route_common import detect_lang, norm, prefix

# --- intent detection ---------------------------------------------------------------
_LOAD = re.compile(
    r"(كام ساعه|عدد الساعات|الساعات (ال)?(مسموح|اقصي|اقصى|المسموحه)|"
    r"(احد|اقصي|اقصى|اكتر|اكبر) (عدد )?(ساعات|ساعه)|اسجل كام|اقدر اسجل كام|"
    r"سجل كام ساعه|حد (التسجيل|الساعات)|"
    r"(max|maximum) (credit )?hours|how many (credit )?hours|credit (hour )?(load|limit|cap)|"
    r"hours (can|may) i (take|register)|register (for )?how many)")
# "ينفع اخد 24 ساعه" / "ممكن اسجل 21 ساعه" / "can i take 24 hours": asks whether a number of hours is allowed
_REQ_HOURS = re.compile(r"(\d{1,2})\s*(?:ساعه|ساعات|credit|hours?)")
_REQ_COURSES = re.compile(r"(\d{1,2})\s*(?:مواد|ماده|مقررات|مقرر|courses|subjects)")
_ASK_ALLOWED = re.compile(r"(ينفع|ممكن|يجوز|مسموح|اقدر|اخد|اخذ|اسجل|سجل|ادرس|can i|may i|allowed|possible|take|register)")
_MORE_THAN = re.compile(r"(اكتر من|اكثر من|زياده عن|اكبر من|more than|above|over)")
_COURSES = re.compile(r"(كام ماده|كام مقرر|عدد المواد|عدد المقررات|اسجل كام ماده|how many (courses|subjects)|max(imum)? courses)")
_SUMMER = re.compile(r"(صيفي|صيف|summer)")
_GPA_WORD = r"(?:gpa|g\.p\.a|جي ?بي ?اي|معدل(?:ي)?(?: التراكمي)?|تراكمي(?:ي)?|cgpa)"
_NUM = r"([0-4](?:\.\d{1,2})?)"
_GPA_NUM = [
    re.compile(_GPA_WORD + r"\D{0,12}?" + _NUM + r"(?!\d)"),
    re.compile(_NUM + r"(?!\d)\s*" + _GPA_WORD),
]
_BARE_DECIMAL = re.compile(r"(?<![\d.])([0-3]\.\d{1,2}|4\.0{1,2})(?![\d.])")


def _extract_gpa(text):
    for rx in _GPA_NUM:
        m = rx.search(text)
        if m:
            return float(m.group(1))
    m = _BARE_DECIMAL.search(text)
    return float(m.group(1)) if m else None


def _h(n):
    """Arabic counted noun: 3-10 -> ساعات, otherwise ساعة."""
    return f"{n} ساعات" if 3 <= n <= 10 else f"{n} ساعة"


def cap_for(reg, gpa, hours_done, summer):
    """(max_hours, tier_label_ar) for a GPA under the faculty's table, or None if the table is empty."""
    if summer:
        return reg.get("summer_max_hours") or None, "الترم الصيفي"
    if not hours_done:           # new student, no CGPA yet
        return reg.get("regular_max_hours") or None, "طالب جديد لسه معندوش معدل تراكمي"
    if gpa > reg.get("high_gpa_threshold", 3.0):
        return reg.get("high_gpa_max_hours") or None, f"معدل يزيد عن {reg.get('high_gpa_threshold', 3.0)}"
    if gpa >= 2.0:
        return reg.get("regular_max_hours") or None, "معدل من 2.0 لـ 3.0"
    if gpa >= 1.0:
        return reg.get("probation_max_hours") or None, "تحت الإنذار الأكاديمي (من 1.0 لـ 2.0)"
    return reg.get("severe_probation_max_hours") or None, "معدل أقل من 1.0"


def _table_en(reg):
    thr = reg.get("high_gpa_threshold", 3.0)
    t = (f"- GPA above {thr}: up to {reg.get('high_gpa_max_hours')} hours (with approval)\n"
         f"- GPA 2.0 to {thr}: up to {reg.get('regular_max_hours')} hours\n"
         f"- GPA 1.0 to 2.0 (probation): up to {reg.get('probation_max_hours')} hours\n"
         f"- GPA below 1.0: up to {reg.get('severe_probation_max_hours')} hours\n"
         f"- Summer semester: up to {reg.get('summer_max_hours')} hours")
    if reg.get("max_courses"):
        t += f"\n- Whatever the GPA: at most {reg['max_courses']} courses per semester"
    return t


def _table(reg):
    t = (f"- معدل يزيد عن {reg.get('high_gpa_threshold', 3.0)}: لحد {reg.get('high_gpa_max_hours')} ساعة (بموافقة)\n"
         f"- معدل من 2.0 لـ 3.0: لحد {reg.get('regular_max_hours')} ساعة\n"
         f"- معدل من 1.0 لـ 2.0 (إنذار): لحد {reg.get('probation_max_hours')} ساعة\n"
         f"- معدل أقل من 1.0: لحد {reg.get('severe_probation_max_hours')} ساعة\n"
         f"- الترم الصيفي: لحد {reg.get('summer_max_hours')} ساعات")
    if reg.get("max_courses"):
        t += f"\n- ومهما كان المعدل: أقصى {reg['max_courses']} مواد في الترم"
    return t


def answer(message, slug, student=None):
    reg = (faculties.rules(slug) or {}).get("registration") or {}
    if not reg or not reg.get("regular_max_hours"):
        return None                      # this faculty has no rule table yet -> next route
    lang = detect_lang(message)
    en = lang == "en"
    pre = prefix(lang)
    text = norm(message)
    # Total graduation hours is a regulation/FAQ fact, not a per-term
    # registration cap («كام ساعة التخرج؟» must not get the cap table).
    if re.search(r"(تخرج|اتخرج|graduat)", text) and \
            re.search(r"(ساعه|ساعات|hours?)", text) and not re.search(
                r"(ترم|فصل|اسجل|تسجيل|مسموح|semester|register)", text):
        return None
    req_h = _REQ_HOURS.search(text)
    req_c = _REQ_COURSES.search(text)
    asks_allowed = bool(_ASK_ALLOWED.search(text))
    wants_courses = bool(_COURSES.search(text)) or bool(req_c and asks_allowed and not req_h)
    mentions_hours = bool(re.search(r"(ساعه|ساعات|hours?)", text))
    wants_load = (bool(_LOAD.search(text)) or bool(req_h and asks_allowed)) and not (wants_courses and not mentions_hours)
    requested_h = int(req_h.group(1)) if req_h and asks_allowed else None
    requested_c = int(req_c.group(1)) if req_c and asks_allowed else None
    if not (wants_load or wants_courses):
        return None
    summer = bool(_SUMMER.search(text))

    # only-courses question: the course cap is independent of GPA
    if wants_courses and not wants_load and reg.get("max_courses"):
        if requested_c is not None:
            mc = reg["max_courses"]
            ok = requested_c <= mc
            if en:
                return pre + (f"Yes, {requested_c} courses is within the limit (maximum {mc} courses per semester, and your hours are still capped by your GPA)." if ok
                              else f"No, the maximum is {mc} courses per semester, so {requested_c} is too many.")
            return pre + (f"أيوه، {requested_c} مواد في الحد المسموح (أقصى حد {mc} مواد في الترم، وساعاتك لسه محكومة بمعدلك)." if ok
                          else f"لا، أقصى عدد مواد في الترم {mc} مواد، يعني {requested_c} مواد أكتر من المسموح.")
        if en:
            return pre + f"The maximum number of courses per semester is {reg['max_courses']}, in addition to the hour limit set by your GPA."
        return pre + f"أقصى عدد مواد تسجله في الترم الواحد هو {reg['max_courses']} مواد، بالإضافة لحد الساعات اللي بيتحدد حسب معدلك."

    if summer:
        cap, tier = cap_for(reg, 0, 1, True)
        if cap and requested_h is not None:
            ok = requested_h <= cap
            if en:
                return pre + (f"Yes, {requested_h} hours fits the summer limit ({cap} hours)." if ok
                              else f"No, the summer limit is {cap} hours, so {requested_h} is too many.")
            return pre + (f"أيوه، {_h(requested_h)} في حدود الترم الصيفي (أقصى حد {cap} ساعات)." if ok
                          else f"لا، أقصى حد في الترم الصيفي {cap} ساعات، يعني {_h(requested_h)} أكتر من المسموح.")
        if cap:
            if en:
                more = f" and at most {reg['max_courses']} courses." if reg.get("max_courses") else "."
                return pre + f"In the summer semester the maximum is {cap} hours{more}"
            extra = f" وأقصى عدد مواد {reg['max_courses']}." if reg.get("max_courses") else "."
            return pre + f"في الترم الصيفي أقصى حد للتسجيل {cap} ساعات{extra}"

    gpa = _extract_gpa(text)
    hours_done = 1                       # a GPA typed by the student implies a student with grades
    source = "typed"
    if gpa is None and student:
        gpa, hours_done, source = student.get("gpa"), student.get("hours") or 0, "profile"
    if gpa is None and requested_h is not None:
        top = max(reg.get("high_gpa_max_hours") or 0, reg.get("regular_max_hours") or 0)
        if requested_h > top:       # above even the best tier: no GPA needed to answer
            if en:
                return pre + f"No - the highest limit for any GPA is {top} hours (GPA above {reg.get('high_gpa_threshold', 3.0)}, with approval), so {requested_h} hours is not allowed."
            return pre + f"لا، أعلى حد ممكن في الترم {top} ساعة (لمعدل يزيد عن {reg.get('high_gpa_threshold', 3.0)} وبموافقة)، يعني {_h(requested_h)} مش مسموحة."
    if gpa is None:
        # no GPA anywhere: give the whole table instead of guessing
        if en:
            return pre + "The number of credit hours you can register per semester depends on your cumulative GPA:\n" + _table_en(reg)
        return pre + "حد الساعات اللي تقدر تسجلها في الترم بيتحدد بمعدلك التراكمي:\n" + _table(reg)

    summer_flag = False
    cap, tier = cap_for(reg, gpa, hours_done, False)
    if not cap:
        return None
    cmp_en = cmp_ar = ""
    if requested_h is not None:
        hi = reg.get("high_gpa_max_hours")
        reg_cap = reg.get("regular_max_hours")
        if requested_h <= cap:
            needs = cap == hi and hi != reg_cap and requested_h > reg_cap
            cmp_en = f" So {requested_h} hours is allowed" + (" (with approval)." if needs else ".")
            cmp_ar = f" يعني {_h(requested_h)} مسموحة" + (" (بموافقة)." if needs else ".")
        else:
            cmp_en = f" So {requested_h} hours is more than your limit."
            cmp_ar = f" يعني {_h(requested_h)} أكتر من المسموح ليك."
    if en:
        who = f"With a GPA of {gpa}" if source == "typed" else f"With your current GPA ({gpa})"
        flag = " (academic probation)" if 1.0 <= gpa < 2.0 else ""
        msg = f"{who}{flag} you can register up to {cap} hours per semester"
        if cap == reg.get("high_gpa_max_hours") and cap != reg.get("regular_max_hours"):
            msg += " (going above the regular limit needs approval)"
        if reg.get("max_courses"):
            msg += f", and at most {reg['max_courses']} courses"
        return pre + msg + "." + cmp_en
    who = f"بمعدل {gpa}" if source == "typed" else f"معدلك الحالي ({gpa})"
    flag = " (إنذار أكاديمي)" if 1.0 <= gpa < 2.0 and not summer_flag else ""
    msg = f"{who}{flag} تقدر تسجل لحد {cap} ساعة في الترم"
    if cap == reg.get("high_gpa_max_hours") and cap != reg.get("regular_max_hours"):
        msg += " (الزيادة عن الحد العادي بتحتاج موافقة)"
    if reg.get("max_courses"):
        msg += f"، وأقصى عدد مواد {reg['max_courses']} مواد"
    return pre + msg + "." + cmp_ar
