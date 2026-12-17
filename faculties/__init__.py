# -*- coding: utf-8 -*-
"""
Faculty registry
================
Each faculty lives in its own folder: faculties/<slug>/config.json (+ knowledge.txt).
Adding a faculty = adding a folder. No code changes needed (see faculties/README.md).

A faculty is "active" (has data) only if its config says status=active AND it has a
non-empty knowledge.txt. Faculties listed in known_names.json, or with a folder but no
data, are recognised by name but answered with a "no data available" message.
"""

import json
import os
import re

_BASE = os.path.dirname(os.path.abspath(__file__))

_faculties = {}      # slug -> dict
_universities = {}   # university slug -> {slug, name_ar, name_en, faculties:[slugs]}
_faculty_university = {}  # faculty slug -> university slug
_knowledge = {}      # slug -> text (main file, knowledge.txt)
_knowledge_en = {}   # slug -> English text (optional knowledge_en.txt)
_alias_index = []    # [(alias_words_tuple, slug)] sorted longest first

_PREFIXES = ("وبال", "وال", "بال", "فال", "كال", "لل", "ال", "و", "ب", "ل", "ف", "ك")


def normalize(text):
    """Lowercase + unify Arabic letter variants + drop diacritics/tatweel."""
    text = (text or "").lower()
    text = re.sub(r"[\u064b-\u065f\u0640]", "", text)
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه")):
        text = text.replace(a, b)
    return text


def _tokens(text):
    return re.findall(r"[a-z0-9\u0621-\u064a]+", normalize(text))


def _strip_al(word):
    return word[2:] if word.startswith("ال") and len(word) > 4 else word


def _variants(token):
    out = {token, _strip_al(token)}
    for p in _PREFIXES:
        if token.startswith(p) and len(token) - len(p) >= 3:
            rest = token[len(p):]
            out.add(rest)
            out.add(_strip_al(rest))
    return out


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load(base_dir=None):
    """(Re)load every faculty from disk. Safe to call more than once."""
    root = os.path.join(base_dir, "faculties") if base_dir else _BASE
    _faculties.clear()
    _knowledge.clear()
    _knowledge_en.clear()
    _universities.clear()
    _faculty_university.clear()

    # 0) university registry (faculties/universities.json): each faculty
    # belongs to exactly one university. Missing file -> one default
    # university ("sphinx") owning every faculty, as before this layer existed.
    try:
        ureg = _read_json(os.path.join(root, "universities.json"))
    except Exception:
        ureg = {}
    for uslug, uinfo in (ureg or {}).items():
        _universities[uslug] = {
            "slug": uslug,
            "name_ar": uinfo.get("name_ar", uslug),
            "name_en": uinfo.get("name_en", uslug),
            "faculties": list(uinfo.get("faculties", [])),
        }
        for fslug in uinfo.get("faculties", []):
            _faculty_university[fslug] = uslug

    # 1) names we recognise but have no data for
    try:
        known = _read_json(os.path.join(root, "known_names.json"))
    except Exception as e:
        print(f"[faculties] could not read known_names.json: {e}", flush=True)
        known = {}
    for slug, info in known.items():
        _faculties[slug] = {
            "slug": slug, "status": "no_data",
            "name_ar": info.get("name_ar", slug), "name_en": info.get("name_en", slug),
            "aliases": info.get("aliases", []), "rules": {}, "university": "",
        }

    # 2) faculty folders (override known names of the same slug)
    for entry in sorted(os.listdir(root)):
        folder = os.path.join(root, entry)
        cfg_path = os.path.join(folder, "config.json")
        if entry.startswith("_") or not os.path.isfile(cfg_path):
            continue
        try:
            cfg = _read_json(cfg_path)
        except Exception as e:
            print(f"[faculties] bad config in {entry}: {e}", flush=True)
            continue
        slug = cfg.get("slug") or entry
        text = ""
        kpath = os.path.join(folder, "knowledge.txt")
        if os.path.isfile(kpath):
            with open(kpath, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read().strip()
        text_en = ""
        epath = os.path.join(folder, "knowledge_en.txt")
        if os.path.isfile(epath):
            with open(epath, "r", encoding="utf-8", errors="ignore") as f:
                text_en = f.read().strip()
        status = cfg.get("status", "no_data")
        if status == "active" and not text:
            print(f"[faculties] {slug}: status=active but knowledge.txt is missing/empty "
                  f"-> treated as no data", flush=True)
            status = "no_data"
        _faculties[slug] = {
            "slug": slug, "status": status,
            "name_ar": cfg.get("name_ar", slug), "name_en": cfg.get("name_en", slug),
            "aliases": cfg.get("aliases", []), "rules": cfg.get("rules", {}),
            "university": cfg.get("university", ""),
        }
        if status == "active":
            _knowledge[slug] = text
            if text_en:
                _knowledge_en[slug] = text_en

    # attach the owning university to every faculty (config "university"
    # wins, then the registry, then the default university)
    if not _universities:
        _universities["sphinx"] = {"slug": "sphinx", "name_ar": "جامعة سفنكس",
                                    "name_en": "Sphinx University",
                                    "faculties": sorted(_faculties)}
    for slug, fac in _faculties.items():
        uni = fac.get("university") or _faculty_university.get(slug)
        if not uni:
            uni = "sphinx" if "sphinx" in _universities else next(iter(_universities))
            _faculty_university[slug] = uni
        fac["university"] = uni
        u = _universities.get(uni)
        if u and slug not in u["faculties"]:
            u["faculties"].append(slug)

    # alias index, longest phrase first so "طب اسنان" beats any shorter alias
    _alias_index.clear()
    for slug, fac in _faculties.items():
        names = list(fac["aliases"]) + [fac["name_ar"], fac["name_en"]]
        for alias in names:
            words = tuple(_strip_al(w) for w in _tokens(alias) if w not in ("كليه", "faculty", "of"))
            if words:
                _alias_index.append((words, slug))
    _alias_index.sort(key=lambda it: (-len(it[0]), -sum(len(w) for w in it[0])))


def get(slug):
    return _faculties.get(slug)


def all_known():
    """Every faculty the system knows (folder faculties + known_names.json),
    as [{slug, name_ar, name_en, status}] sorted by slug."""
    return [{"slug": f["slug"], "name_ar": f["name_ar"],
             "name_en": f["name_en"], "status": f["status"],
             "university": f.get("university", "")}
            for f in sorted(_faculties.values(), key=lambda f: f["slug"])]


def has_data(slug):
    return bool(slug) and _faculties.get(slug, {}).get("status") == "active"


def _demo_visible():
    """Demo content (demo_* faculties / the demo university) is public only
    in demo/dev runs. In production (APP_ENV=production, SEED_DEMO off) it
    must never surface in public lists — the production-hygiene purge in
    app.py covers demo ACCOUNTS, this covers the file-registry content."""
    return os.environ.get("SEED_DEMO", "0") == "1" or \
        os.environ.get("APP_ENV", "") != "production"


def active_list():
    facs = [f for f in _faculties.values() if f["status"] == "active"]
    if not _demo_visible():
        facs = [f for f in facs if not f["slug"].startswith("demo_")]
    return facs


def knowledge(slug, lang=None):
    """Main knowledge text; with lang="en" the English file when the faculty has one."""
    if lang == "en" and _knowledge_en.get(slug):
        return _knowledge_en[slug]
    return _knowledge.get(slug, "")


def rules(slug):
    return (_faculties.get(slug) or {}).get("rules", {})


# System defaults for academic rules a faculty has not configured yet.
# These are the Sphinx CS values from curriculum.py, kept ONLY as documented
# defaults: a faculty's own config.json "rules" always win, and onboarding a
# faculty (regulation upload -> publish) writes its real values there.
# Calculations must read academic_rules(slug), never curriculum constants
# directly — otherwise every faculty silently gets CS numbers
# (post-judging review 2026-12-10: demo_business config says 120 total
# hours, calculations used 138).
_RULE_DEFAULTS = {
    "total_hours": 138,
    "min_gpa": 2.0,
    "min_attendance": 75,
    "max_semesters": 16,
    "training_unlock_hours": 63,
    "grad_project_unlock_hours": 97,
    "specialization_unlock_hours": 0,
    "retake_max_points": 3.0,
    "grade_points": {
        "A+": 4.0, "A": 3.7, "A-": 3.4, "B+": 3.2, "B": 3.0, "B-": 2.8,
        "C+": 2.6, "C": 2.4, "C-": 2.2, "D+": 2.0, "D": 1.5, "D-": 1.0,
        "F": 0.0, "ABS": 0.0, "FF": 0.0,
    },
    "level_thresholds": [[98, "senior"], [63, "junior"],
                         [30, "sophomore"], [0, "freshman"]],
    "registration": {
        "high_gpa_threshold": 3.0,
        "high_gpa_max_hours": 21,
        "regular_max_hours": 18,
        "probation_max_hours": 15,
        "severe_probation_max_hours": 12,
        "summer_max_hours": 9,
        "max_courses": 7,
    },
}


def academic_rules(slug):
    """Complete academic rules for one faculty: its config.json values over
    the documented system defaults. level_thresholds come back as
    [(threshold, name), ...] sorted high-first."""
    cfg = rules(slug) or {}
    merged = dict(_RULE_DEFAULTS)
    for key, value in cfg.items():
        if key == "registration" and isinstance(value, dict):
            reg = dict(_RULE_DEFAULTS["registration"])
            reg.update(value)
            merged["registration"] = reg
        elif value is not None:
            merged[key] = value
    merged["level_thresholds"] = sorted(
        ((int(t), str(n)) for t, n in merged["level_thresholds"]),
        key=lambda x: -x[0])
    return merged


def display_name(slug):
    f = _faculties.get(slug)
    return f["name_ar"] if f else (slug or "")


def detect(text):
    """Return the slug of the faculty mentioned in `text`, or None.
    Handles Arabic prefixes (بكلية / للحاسبات / الاسنان ...) and spelling variants."""
    toks = _tokens(text)
    if not toks:
        return None
    cands = [_variants(t) for t in toks]
    for words, slug in _alias_index:
        n = len(words)
        for i in range(len(cands) - n + 1):
            if all(words[j] in cands[i + j] for j in range(n)):
                return slug
    return None


# ─── canned replies (Egyptian Arabic, same tone as the rest of the bot) ──────
def ask_faculty_message():
    names = "، ".join(f["name_ar"] for f in active_list())
    msg = "قبل الإجابة، يرجى تحديد الكلية التي تنتمي إليها."
    if names:
        msg += f"\nالكليات المتاحة حاليا: {names}."
    msg += "\nاكتبلي اسم كليتك وأكمل معاك على طول."
    return msg


def no_data_message(slug=None):
    name = display_name(slug) if slug else ""
    head = f"للأسف مفيش داتا متوفرة حاليا عن {name}." if name else "للأسف مفيش داتا متوفرة حاليا للكلية دي."
    names = "، ".join(f["name_ar"] for f in active_list())
    tail = f"\nالمتاح دلوقتي: {names}. وهنضيف باقي الكليات قريب." if names else ""
    return "(من اللائحة): " + head + tail


load()


# ─── Universities ────────────────────────────────────────────────────────────
def universities():
    """All universities with their faculties: [{slug, name_ar, name_en,
    faculties: [faculty dicts]}]."""
    out = []
    for uslug, u in sorted(_universities.items()):
        out.append({"slug": uslug, "name_ar": u["name_ar"],
                    "name_en": u["name_en"],
                    "faculties": [_faculties[s] for s in u["faculties"]
                                  if s in _faculties]})
    return out


def university(uslug):
    return _universities.get(uslug)


def university_name(uslug):
    u = _universities.get(uslug or "")
    return u["name_ar"] if u else (uslug or "")


def university_of_faculty(faculty_slug):
    """The university slug that owns a faculty ('' when unknown)."""
    return _faculty_university.get(faculty_slug or "", "")


def faculties_of_university(uslug):
    u = _universities.get(uslug or "")
    return list(u["faculties"]) if u else []
