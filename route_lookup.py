# -*- coding: utf-8 -*-
"""
Route 2 - Exact Course Lookup
=============================
Fixed facts about a specific course: credit hours, level/semester, prerequisites,
programs, elective or not. Read straight from faculties/<slug>/curriculum.json,
so no LLM, no embeddings and no database are involved: the answer is exact.

answer(message, slug) -> reply text, or None when the message does not name a known
course, asks something personal ("can I register it?" needs the student's record),
or asks about a fact this route does not hold.
"""
import json
import os
import re
from difflib import SequenceMatcher

import faculties
from route_common import bidi, detect_lang, norm, prefix

_ROOT = os.path.dirname(os.path.abspath(faculties.__file__))
_cache = {}      # slug -> {"courses": [...], "by_code": {}, "names": [(norm_name, course)], "programs": {}}

# elective codes carry 2 digits (AIE42, BIOE44) and remedial/university
# codes a trailing letter (BAS00E, GENU02A) — all must be findable by code;
# a match only counts when the code exists in the faculty catalog.
_CODE_RX = re.compile(r"(?<![a-z0-9])([a-z]{2,4})\s*-?\s*(\d{2,3}[a-z]?)(?![a-z0-9])")

_ASK_HOURS = re.compile(r"(ساعات|ساعه|ساعتها|credit|hours?|كريديت)")
_ASK_TERM = re.compile(r"(ترم|فصل|semester|term|مستوي|level|سنه|year|بتتدرس|بيتدرس|موجوده? في|موجوده? ف|"
                       r"اي ترم|انهي ترم|امتي|when|which semester)")
_ASK_PREREQ = re.compile(r"(متطلب|prereq|pre-req|شرط|قبلها|قبل ما|لازم اخد|اخد.*الاول|requirement)")
_ASK_PROGRAM = re.compile(r"(تخصص|program|track|قسم|اختياري|elective|اجباري|mandatory|required)")
_ASK_NAME = re.compile(r"(اسم|معني|يعني اي|what is|ايه هي|ايه هو|بيدرس|about|وصف)")
# asks what a course BLOCKS / unlocks (the reverse direction: courses for
# which THIS course is a prerequisite). Without this, "الايجنت بيقفل اي؟"
# fell to the model, which invented "مش بتقفل حاجة" — wrong academic info
# that can mislead registration (live bug 2026-12-11). Deterministic only.
_ASK_BLOCKS = re.compile(
    r"(بيقفل|بتقفل|تقفل|يفتح|تفتح|بيفتح|بتفتح|قافله|قافل|"
    r"متطلب (?:سابق )?(?:ل|لايه|لأيه|لاي)|شرط (?:ل|لايه)|"
    # same question in other student phrasings (probed 2026-12-11 after the
    # first fix): «المواد اللي بعد الايجنت؟», «اللي واقفة/معتمدة على…»,
    # «لو سقطت فيها إيه اللي هيتأجل؟» — dependents are a fixed fact in
    # every phrasing, so none of these may fall through to the model.
    r"المواد اللي بعد|اللي بعدها|واقفه? علي|معتمده? علي|مبنيه? علي|"
    r"هيتاجل|يتاجل|هيقف|ايه اللي هيقف|من غيرها|من غيره|"
    r"مش ه(?:عرف|قدر) (?:اسجل|اخد)|"
    r"blocks?|unlocks?|prerequisite for|required for|opens?|depend)")
# needs the student's own record -> not a fixed fact (agent/tools handle it)
_PERSONAL_ELIG = re.compile(r"(اقدر اسجل|ينفع اسجل|اسجل|can i (take|register|enroll)|eligible|"
                            r"نجحت|رسبت|عديت|passed|failed|درجتي|تقديري|نتيجتي|"
                            r"جبت كام|جايب كام|my grade)")
# asks WHO teaches the course — an attribute the curriculum data does NOT hold
# (review note 4). Without this guard, "مين دكتور مادة CSC125؟" is <=4 tokens,
# counts as a "short" question and gets the full course card: a confident
# answer to a different question. Answer honestly instead.
_ASK_INSTRUCTOR = re.compile(
    r"(دكتور|محاضر|معيد|مين بيدرس|مين يدرس|من يدرس|استاذ الماده|"
    r"instructor|lecturer|professor|who teaches)")


def _flat(text):
    # punctuation glued to a course name («…الايجنت؟») must not break the
    # alias match — probed 2026-12-11: the same question without «؟»
    # matched, with it the course vanished and the model answered.
    return re.sub(r"\s+", " ", re.sub(r"[()؟?.,!،؛:]", " ", text)).strip()


def _name_rx(n):
    # "معمل الفيزياء" is a lab, not the Physics course -> never match a course alias after "معمل"
    return re.compile(r"(?<![a-z0-9])(?<!معمل )(?<!معمل ال)" + re.escape(n) + r"(?![a-z0-9])")


def _load(slug):
    if slug in _cache:
        return _cache[slug]
    path = os.path.join(_ROOT, slug, "curriculum.json")
    if not os.path.isfile(path):
        _cache[slug] = None
        return None
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    courses = data.get("courses", [])
    by_code = {c["code"].upper(): c for c in courses}
    names, seen_pairs = [], set()

    def add(raw, c):
        n = _flat(norm(raw))
        if len(n) >= (4 if raw is c["name"] else 3) and (n, c["code"]) not in seen_pairs:
            seen_pairs.add((n, c["code"]))
            names.append((n, c, _name_rx(n), tuple(n.split())))

    for c in courses:
        add(c["name"], c)
    # colloquial / Arabic names students really use: faculties/<slug>/course_aliases.json
    apath = os.path.join(_ROOT, slug, "course_aliases.json")
    if os.path.isfile(apath):
        with open(apath, encoding="utf-8") as f:
            for code, aliases in json.load(f).items():
                c = by_code.get(code.upper())
                for a in (aliases if c else []):
                    add(a, c)
    names.sort(key=lambda it: -len(it[0]))          # longest name wins ("English remedial" > "English")
    _cache[slug] = {"courses": courses, "by_code": by_code, "names": names,
                    "programs": data.get("programs", {})}
    return _cache[slug]


def reload():
    _cache.clear()


def find_courses(message, slug):
    """Courses named in the message by code, by full English name, or by an alias (Arabic/colloquial)."""
    cur = _load(slug)
    if not cur:
        return []
    text = norm(message)
    found, seen, matched = [], set(), []
    for m in _CODE_RX.finditer(text):
        code = (m.group(1) + m.group(2)).upper()
        if code in cur["by_code"] and code not in seen:
            seen.add(code)
            found.append(cur["by_code"][code])
    flat = _flat(text)
    for n, c, rx, _toks in cur["names"]:
        if c["code"] in seen or any(f["name"] == c["name"] for f in found):
            continue
        if rx.search(flat):
            # a longer name already matched and contains this one -> skip the shorter one
            if any(n in m and n != m for m in matched):
                continue
            seen.add(c["code"])
            found.append(c)
            matched.append(n)
    if not found:
        # nothing matched exactly (no code, no name, no alias): one careful fuzzy
        # guess is allowed — never an addition to, or override of, an exact match
        fuzzy = _fuzzy_find(flat, cur)
        if fuzzy:
            found.append(fuzzy)
    return found


# --- fuzzy fallback (only when exact matching found nothing) ----------------------------
# Students type transliterations with shifting spellings ("كالكولوز", "داتابيس").
# A fuzzy guess is accepted only when it is a CLEAR winner: a high similarity bar
# plus a clear margin over the runner-up course, so a near-tie between two courses
# (or an unrelated sentence) resolves to "no course" instead of a wrong answer.
_FUZZY_MIN = 0.82          # phrase-level similarity bar
_FUZZY_MIN_TOKEN = 0.84    # single-token matches are riskier -> higher bar
_FUZZY_MARGIN = 0.07
_FUZZY_STOP = {"ماده", "مواد", "مقرر", "كام", "ساعه", "ساعات", "عايز", "عاوز", "ايه",
               "يعني", "متطلبات", "بتتدرس", "امتي", "فين", "ازاي", "انهي", "ترم",
               "سنه", "مستوي", "the", "is", "what", "how", "many", "credit",
               "hours", "hour", "course", "does", "do", "of", "in",
               # conversational words are never course references: «ماشي
               # تسلم» fuzzy-matched «ماشين» (AI216 alias token) and the
               # bot answered thanks with course data (live bug
               # 2026-12-12). None of these is a course alias token.
               "ماشي", "تمام", "تسلم", "شكرا", "متشكر", "مشكور", "حلو",
               "جميل", "كويس", "عظيم", "رائع", "ممتاز", "خلاص", "فهمت",
               "وصلت", "حاضر", "طيب", "اوكي", "الله", "ينور", "سلام",
               "اهلا", "مرحبا", "هلا", "هاي", "باي", "الحال", "جدا",
               "اوي", "قوي", "كده", "فعلا", "بجد", "والله", "احسنت",
               "برافو", "thanks", "thank", "ok", "okay", "nice", "great",
               "good", "cool",
               # regulation vocabulary is never a course reference:
               # «التقدير اللي بيتحسب بعد الإعادة» fuzzy-matched the
               # Database alias (live bug 2026-12-18)
               "التقدير", "تقدير", "الاعاده", "اعاده", "اعيد", "بيتحسب",
               "تتحسب", "يحتسب", "المعدل", "التراكمي", "اقصي", "عدد"}


def _fuzzy_find(flat, cur):
    if "معمل" in flat:                       # a lab is not the course itself (see _name_rx)
        return None
    if _parse_listing(flat):                 # "مواد سنة اولى ترم اول" is a listing, not a course name
        return None
    tokens = [t for t in flat.split() if t]
    if not tokens:
        return None
    if all(t in _FUZZY_STOP for t in tokens):
        return None                      # pure small talk («ماشي تسلم»)
    phrases = set()
    for i in range(len(tokens)):
        for j in range(i + 1, min(i + 4, len(tokens) + 1)):
            phrases.add(" ".join(tokens[i:j]))
    singles = [t for t in set(tokens) if len(t) >= 4 and t not in _FUZZY_STOP]
    if not phrases:
        return None

    def _close(a, b):
        return a and b and a[0] == b[0] and abs(len(a) - len(b)) <= 2

    best = {}                                # code -> (score, via_single_token, course)
    for n, c, _rx, ntoks in cur["names"]:
        # cheap filter: some name token must look vaguely like some message token
        if not any(_close(p, t) for p in tokens for t in ntoks):
            continue
        score, via_single = 0.0, False
        for p in phrases:
            if all(w in _FUZZY_STOP for w in p.split()):
                continue                 # «ماشي تسلم» is not a course name
            if " " not in p and len(p) < 5 and p != n:
                # a short single word only counts when it IS the alias:
                # «ماشي» (4) is a prefix of «ماشين» (5) at ratio 0.889 —
                # exactly the false-positive class that answered thanks
                # with AI216 data (live bug 2026-12-12). Real 4-letter
                # typos score below the bar anyway (one diff in 4 = 0.75).
                continue
            if abs(len(p) - len(n)) <= max(3, len(n) // 2):
                r = SequenceMatcher(None, p, n).ratio()
                if r > score:
                    score, via_single = r, False
        for p in singles:
            for t in ntoks:
                if len(p) < 5 and p != t:
                    continue             # see phrase guard above
                if _close(p, t):
                    r = SequenceMatcher(None, p, t).ratio()
                    if r > score:
                        score, via_single = r, True
        if score:
            cur_best = best.get(c["code"])
            if cur_best is None or score > cur_best[0]:
                best[c["code"]] = (score, via_single, c)
    if not best:
        return None
    ranked = sorted(best.values(), key=lambda v: -v[0])
    top_score, top_single, top_course = ranked[0]
    bar = _FUZZY_MIN_TOKEN if top_single else _FUZZY_MIN
    if top_score < bar:
        return None
    if len(ranked) > 1 and top_score - ranked[1][0] < _FUZZY_MARGIN:
        return None                          # near-tie between two courses: stay silent
    return top_course


_ORD = {1: "الأول", 2: "التاني", 3: "التالت", 4: "الرابع"}
_ORD_FORMAL = {1: "الأول", 2: "الثاني", 3: "الثالث", 4: "الرابع"}


def _label(c):
    """English course label, bidi-isolated for embedding in Arabic text."""
    return bidi(f"{c['name']} ({c['code']})")


def _dependents(c, cur):
    """Courses for which c is a prerequisite (what c blocks/unlocks)."""
    return [x for x in cur["courses"]
            if c["code"] in (x.get("prerequisites") or [])]


def _describe(c, cur, text, short=False, en=False, force_wants=None):
    """Structured card: one labelled line per fact (formal academic Arabic),
    English names/codes bidi-isolated. The old single sentence mixing Arabic
    with English names rendered scrambled/unreadable (live bug 2026-12-12,
    AI216). Only the facts asked for are shown; the whole card when no
    specific fact is named. Empty fields are omitted, never printed blank."""
    wants = list(force_wants or [])
    if _ASK_BLOCKS.search(text): wants.append("blocks")
    if _ASK_HOURS.search(text):  wants.append("hours")
    if _ASK_TERM.search(text):   wants.append("term")
    # "هي متطلب لايه؟" asks the reverse direction — not her own prereqs
    if _ASK_PREREQ.search(text) and "blocks" not in wants:
        wants.append("prereq")
    if _ASK_PROGRAM.search(text): wants.append("program")
    if not wants and not _ASK_NAME.search(text) and not short:
        return None                                   # no recognisable fixed-fact question
    full = not wants
    lines = [f"Course: {_label(c)}" if en else f"المقرر: {_label(c)}"]
    if full or "hours" in wants:
        lines.append(f"Credit hours: {c['credit_hours']}" if en
                     else f"عدد الساعات: {c['credit_hours']}")
    if full or "term" in wants:
        if en:
            lines.append(f"Level and semester: Level {c['level']}, "
                         f"Semester {c['semester']}")
        else:
            lines.append("المستوى والفصل: المستوى "
                         f"{_ORD_FORMAL.get(c['level'], c['level'])}، الفصل "
                         f"{_ORD_FORMAL.get(c['semester'], c['semester'])}")
    if full or "prereq" in wants:
        ps = c.get("prerequisites") or []
        if not ps:
            lines.append("Prerequisite: none" if en
                         else "المتطلب السابق: لا يوجد")
        elif len(ps) == 1:
            p = ps[0]
            name = cur["by_code"][p]["name"] if p in cur["by_code"] else ""
            lines.append(("Prerequisite: " if en else "المتطلب السابق: ")
                         + bidi(f"{p} — {name}" if name else p))
        else:
            lines.append("Prerequisites:" if en else "المتطلبات السابقة:")
            for p in ps:
                name = cur["by_code"][p]["name"] if p in cur["by_code"] else ""
                lines.append("- " + bidi(f"{p} — {name}" if name else p))
    if full or "program" in wants:
        progs = [cur["programs"].get(p, p) for p in c.get("programs", [])]
        if en:
            lines.append("Type: " + ("elective" if c.get("is_elective")
                                     else "required"))
            if progs:
                lines.append("Programs: " + ", ".join(bidi(p) for p in progs))
        else:
            lines.append("نوع المقرر: " + ("اختياري" if c.get("is_elective")
                                           else "إجباري"))
            if progs:
                lines.append("التخصصات: " + "، ".join(bidi(p) for p in progs))
    deps = _dependents(c, cur)
    if "blocks" in wants or (full and deps):
        if not deps:
            lines.append("Unlocks: no other course" if en
                         else "يفتح المقررات: لا يفتح مقررات أخرى")
        else:
            lines.append("Unlocks:" if en else "يفتح المقررات:")
            lines += ["- " + _label(d) for d in deps]
    return "\n".join(lines)


# --- "what courses are in level X, semester Y" ------------------------------------------
_LEVEL_RX = [
    re.compile(r"(?:مستوي|level|سنه|فرقه|year)\s*(?:ال)?\s*(\d|اول[يه]?|تاني[ه]?|ثاني[ه]?|تالت[ه]?|ثالث[ه]?|رابع[ه]?|"
               r"first|second|third|fourth|1st|2nd|3rd|4th)(?![a-z])"),
    re.compile(r"(?<![a-z0-9ا-ي])(اول[يه]?|تاني[ه]?|ثاني[ه]?|تالت[ه]?|ثالث[ه]?|رابع[ه]?)\s*(?:سنه|فرقه|مستوي)"),
]
_SEM_RX = re.compile(r"(?:ترم|فصل(?: دراسي)?|semester|term)\s*(?:ال)?\s*([12]|اول[يه]?|تاني[ه]?|ثاني[ه]?|first|second|1st|2nd)(?![a-z0-9])")
_LIST_WORD = re.compile(r"(مواد|ماده|مقررات|منهج|courses|subjects|curriculum|syllabus)")
_NOT_LISTING = re.compile(r"(فاضل|باقي|متبقي|هسجل|سجلت|نجحت|رسبت|my |خطتي|معدلي)")
_PROG_RX = [("ai", re.compile(r"(ذكاء|ايه اي|(?<![a-z])ai(?![a-z])|artificial)")),
            ("bioinformatics", re.compile(r"(بيو|معلوماتيه حيويه|bioinform)")),
            ("cyber_security", re.compile(r"(سيبراني|(?<![a-z])امن(?![a-z])|cyber|security)"))]


def _ordinal(tok):
    tok = tok.strip()
    for key, v in (("اول", 1), ("first", 1), ("1", 1), ("تان", 2), ("ثان", 2), ("second", 2), ("2", 2),
                   ("تالت", 3), ("ثالث", 3), ("third", 3), ("3", 3), ("رابع", 4), ("fourth", 4), ("4", 4)):
        if tok.startswith(key):
            return v
    return None


_THIS_TERM_RX = re.compile(r"(الترم (ده|دا|الحالي)|الفصل (ده|الحالي)|this (semester|term))")
_NEXT_TERM_RX = re.compile(r"(الترم (الجاي|القادم|اللي جاي)|next (semester|term))")
_THIS_YEAR_RX = re.compile(r"((السنه|سنه) (دي|الحاليه)|this year)")
_TERM_SEM = {"fall": 1, "spring": 2}


def _parse_listing(text, student_year=0, student_term=""):
    """(level, [semesters], program) when the message asks for the courses
    of a level/semester. A term named WITHOUT a year («مواد الترم التاني»)
    means the student's OWN registered year (current_year from signup) —
    never level 1 by default (live bug 2026-12-18: a third-year student
    with an empty record was told she is in level 1 because the level
    derived from completed hours is freshman). level is None when neither
    the message nor the profile names a year; the caller then asks."""
    if not _LIST_WORD.search(text):
        return None
    level = None
    for rx in _LEVEL_RX:
        m = rx.search(text)
        if m:
            level = _ordinal(m.group(1))
            break
    m = _SEM_RX.search(text)
    sems = [_ordinal(m.group(1))] if m else None
    if level is None and (sems or _THIS_TERM_RX.search(text)
                          or _NEXT_TERM_RX.search(text)
                          or _THIS_YEAR_RX.search(text)):
        level = student_year if 1 <= (student_year or 0) <= 6 else None
        if sems is None:
            if _THIS_TERM_RX.search(text):
                sem = _TERM_SEM.get(student_term or "")
                sems = [sem] if sem else [1, 2]
            elif _NEXT_TERM_RX.search(text):
                if student_term == "fall":
                    sems = [2]
                elif student_term in ("spring", "summer"):
                    sems = [1]
                    if level:
                        level += 1
                else:
                    sems = [1, 2]
            else:
                sems = [1, 2]
        return level, sems, next((k for k, rx in _PROG_RX if rx.search(text)), None)
    if level is None:
        return None
    return level, sems or [1, 2], next(
        (k for k, rx in _PROG_RX if rx.search(text)), None)


_BARE_LEVEL_RX = re.compile(
    # «طب والتانية» / «والتالتة»: the ordinal may carry the conjunction
    # and the definite article glued to it (live report 2026-12-10).
    r"(?<![a-z0-9ا-ي])(?:و)?(?:ال)?(اول[يه]?|تاني[ه]?|ثاني[ه]?|تالت[ه]?|"
    r"ثالث[ه]?|رابع[ه]?)(?![a-z0-9ا-ي])")
_ORD_WORD = {1: "اولى", 2: "تانية", 3: "تالتة", 4: "رابعة"}


def followup_level(text):
    """Level named by a short follow-up («و تانيه؟» -> 2), or None.
    A bare ordinal counts here: after a listing question, «و تانيه؟»
    can only mean the second year."""
    text = norm(text)
    for rx in _LEVEL_RX:
        m = rx.search(text)
        if m:
            return _ordinal(m.group(1))
    m = _BARE_LEVEL_RX.search(text)
    return _ordinal(m.group(1)) if m else None


def followup_semester(text):
    """Semester named by a short follow-up («والترم التاني؟» -> 2), or None."""
    m = _SEM_RX.search(norm(text))
    return _ordinal(m.group(1)) if m else None


def listing_level_of(text, student_year=0, student_term=""):
    """Level of a listing question («مواد سنة أولى» -> 1; «مواد الترم
    التاني» -> the student's registered year), or None."""
    parsed = _parse_listing(norm(text), student_year, student_term)
    return parsed[0] if parsed else None


def is_listing(message, slug, student=None):
    cur = _load(slug)
    text = norm(message)
    student = student or {}
    return bool(cur and not _NOT_LISTING.search(text)
                and _parse_listing(text, student.get("current_year") or 0,
                                   student.get("current_term") or "")
                and not find_courses(message, slug))


def _listing_reply(cur, level, sems, prog, en):
    progs = cur["programs"]
    if level > 4:
        return (("The curriculum here covers levels 1 to 4; tell me which "
                 "level you mean.") if en else
                "المنهج هنا من المستوى الأول للرابع؛ قولي أنهي مستوى تقصده.")
    if level >= 3 and not prog:
        names = (", " if en else "، ").join(bidi(p) for p in progs.values())
        return ((f"Level {level} depends on the specialization ({names}). Tell me which one and I will list its courses."
                 ) if en else
                f"مواد المستوى {_ORD[level]} بتختلف حسب التخصص ({names}). قولي أنهي تخصص وأنا أجيبلك مواده.")
    blocks = []
    for sem in sems:
        rows, names_seen, has_elective = [], set(), False
        for c in cur["courses"]:
            if c["level"] != level or c["semester"] != sem or (prog and prog not in c.get("programs", [])):
                continue
            if c.get("is_elective") and not c["code"].startswith("GEN"):
                has_elective = has_elective or not c["code"].startswith("BAS")
                continue
            if c["name"] in names_seen:
                continue
            names_seen.add(c["name"])
            rows.append(c)
        if not rows:
            continue
        total = sum(c["credit_hours"] for c in rows)
        if en:
            head = f"Level {level}, Semester {sem}" + (f" ({bidi(progs.get(prog, prog))})" if prog else "")
            lines = [f"- {_label(c)}: {c['credit_hours']} hours" for c in rows]
            tail = "\n(+ elective courses for the specialization are chosen separately)" if has_elective else ""
            if level <= 2:
                head += f" - {total} hours in total"
        else:
            head = f"المستوى {_ORD[level]}، الترم {_ORD[sem]}" + (f" ({bidi(progs.get(prog, prog))})" if prog else "")
            lines = [f"- {_label(c)}: {c['credit_hours']} ساعة" for c in rows]
            tail = "\n(+ مواد اختيارية حسب التخصص بتتسجل لوحدها)" if has_elective else ""
            if level <= 2:
                head += f" - إجمالي {total} ساعة"
        blocks.append(head + ":\n" + "\n".join(lines) + tail)
    return "\n\n".join(blocks) or None


def answer(message, slug, student_spec=None, student_year=0,
           student_term=""):
    if not slug:
        return None
    cur = _load(slug)
    if not cur:
        return None
    text = norm(message)
    # «لو رسبت في AI314 إيه اللي هيتأجل؟» mentions failing (personal) but
    # asks a fixed curriculum fact — dependents win over the personal bail.
    if _PERSONAL_ELIG.search(text) and not _ASK_BLOCKS.search(text):
        return None
    courses = find_courses(message, slug)
    if not courses and not _NOT_LISTING.search(text):
        parsed = _parse_listing(text, student_year, student_term)
        if parsed:
            lang = detect_lang(message)
            if not parsed[0]:
                # «مواد الترم التاني» with no year named and none on the
                # profile: ask — never assume level 1.
                if lang == "en":
                    return prefix(lang) + ("Which year do you mean? Tell me "
                                           "the year (for example: third "
                                           "year, second semester) and I "
                                           "will list its courses.")
                return prefix(lang) + ("تقصد مواد أنهي سنة؟ قولي السنة "
                                       "(مثلاً: سنة تالتة ترم تاني) وأنا "
                                       "أجيبلك موادها. ولو سجلت سنتك في "
                                       "حسابك هعرفها على طول.")
            # item 18: a student with a recorded specialization gets HIS
            # specialization's courses by default — other specializations
            # only when he names one explicitly.
            prog = parsed[2] or (student_spec if student_spec in
                                 cur.get("programs", {}) else None)
            reply = _listing_reply(cur, parsed[0], parsed[1], prog, lang == "en")
            return prefix(lang) + reply if reply else None
    if not courses or len(courses) > 4:
        return None
    lang = detect_lang(message)
    if _ASK_INSTRUCTOR.search(text):
        # the data holds no instructor assignments — say so plainly instead
        # of returning the course card (review note 4)
        c = courses[0]
        if lang == "en":
            return prefix(lang) + (
                f"Course: {_label(c)}\n"
                "The system currently has no instructor information for "
                "this course. Instructor assignments are provided by the "
                "faculty administration; please ask Student Affairs or "
                "your academic advisor.")
        return prefix(lang) + (
            f"المقرر: {_label(c)}\n"
            "لا تتوفر في بيانات النظام الحالية معلومات عن عضو هيئة التدريس "
            "المسؤول عن هذا المقرر. بيانات أعضاء هيئة التدريس تُستلم من "
            "إدارة الكلية عند إتاحتها، ويمكنك الاستفسار عنها من شؤون "
            "الطلاب أو مرشدك الأكاديمي.")
    short = len(text.split()) <= 4          # just a course name/code -> show the whole card
    lines = [_describe(c, cur, text, short, lang == "en") for c in courses]
    if any(l is None for l in lines):
        # course named but no keyword matched: semantic intent safety net
        # before the question can reach the model (2026-12-11)
        import route_semantic
        intent, _score = route_semantic.intent_for(message)
        if not intent:
            return None
        lines = [_describe(c, cur, text, short, lang == "en",
                           force_wants=[intent]) for c in courses]
        if any(l is None for l in lines):
            return None
    return prefix(lang) + ("\n\n".join(lines) if len(lines) > 1 else lines[0])
