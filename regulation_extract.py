# -*- coding: utf-8 -*-
"""
Regulation value extraction (v17, review note 20)
=================================================
One replaceable function — extract() — reads a faculty's regulation text
and pulls out the structured values the calculations run on, through the
app's model path (Gemini). Everything else in the feature (draft storage,
review, publish) is deterministic code in app.py; this module is the ONLY
place that talks to the model for extraction, so swapping the model later
means changing this file only.

Honesty rules (hard):
- No API key configured -> ModelNotConfigured. Callers must surface that
  honestly; values are NEVER faked, defaulted, or copied from another
  faculty.
- A field the model cannot find in the text, or finds only with low
  confidence, comes back as value=None + needs_review=True ("يحتاج
  مراجعة"). It is left EMPTY for the faculty admin to see — never guessed.
- Values are type/range validated here; anything implausible is dropped
  to None + needs_review rather than passed through.
"""

import json
import os
import re


class ModelNotConfigured(Exception):
    """Raised when no model API key is configured for extraction."""


# ─── The structured fields, in review-screen order ───────────────────────────
# config_path: where the value lands inside faculties/<slug>/config.json
# "rules" on publish (tuple of keys). kind: int | float | bool.
FIELD_SPECS = [
    {"key": "total_hours",            "label_ar": "إجمالي ساعات التخرج",                 "kind": "int",   "min": 1,   "max": 400,  "config_path": ("total_hours",)},
    {"key": "min_gpa",                "label_ar": "الحد الأدنى للمعدل التراكمي للتخرج",  "kind": "float", "min": 0.0, "max": 4.0,  "config_path": ("min_gpa",)},
    {"key": "min_attendance",         "label_ar": "الحد الأدنى لنسبة الحضور (%)",        "kind": "float", "min": 1,   "max": 100,  "config_path": ("min_attendance",)},
    {"key": "max_semesters",          "label_ar": "أقصى مدة للدراسة (فصول دراسية)",      "kind": "int",   "min": 1,   "max": 40,   "config_path": ("max_semesters",)},
    {"key": "high_gpa_threshold",     "label_ar": "حد المعدل المرتفع لسقف الساعات",      "kind": "float", "min": 0.0, "max": 4.0,  "config_path": ("registration", "high_gpa_threshold")},
    {"key": "high_gpa_max_hours",     "label_ar": "سقف الساعات للمعدل المرتفع",          "kind": "int",   "min": 1,   "max": 60,   "config_path": ("registration", "high_gpa_max_hours")},
    {"key": "regular_max_hours",      "label_ar": "سقف الساعات العادي",                  "kind": "int",   "min": 1,   "max": 60,   "config_path": ("registration", "regular_max_hours")},
    {"key": "probation_max_hours",    "label_ar": "سقف ساعات الإنذار الأكاديمي",         "kind": "int",   "min": 1,   "max": 60,   "config_path": ("registration", "probation_max_hours")},
    {"key": "severe_probation_max_hours", "label_ar": "سقف ساعات الإنذار الشديد",        "kind": "int",   "min": 1,   "max": 60,   "config_path": ("registration", "severe_probation_max_hours")},
    {"key": "summer_max_hours",       "label_ar": "سقف ساعات الفصل الصيفي",              "kind": "int",   "min": 0,   "max": 30,   "config_path": ("registration", "summer_max_hours")},
    {"key": "max_courses",            "label_ar": "أقصى عدد مقررات في الفصل",            "kind": "int",   "min": 1,   "max": 20,   "config_path": ("registration", "max_courses")},
    {"key": "training_unlock_hours",  "label_ar": "ساعات إتاحة التدريب الميداني",        "kind": "int",   "min": 0,   "max": 400,  "config_path": ("training_unlock_hours",)},
    {"key": "project_unlock_hours",   "label_ar": "ساعات إتاحة مشروع التخرج",            "kind": "int",   "min": 0,   "max": 400,  "config_path": ("project_unlock_hours",)},
    {"key": "retake_latest_counts",   "label_ar": "عند الإعادة تُحتسب الدرجة الأحدث",     "kind": "bool",  "min": None, "max": None, "config_path": ("retake", "latest_counts")},
    {"key": "retake_max_points",      "label_ar": "سقف نقاط درجة الإعادة (من 4.0)",       "kind": "float", "min": 0.0, "max": 4.0,  "config_path": ("retake", "max_points")},
]

FIELD_KEYS = [f["key"] for f in FIELD_SPECS]
_SPEC_BY_KEY = {f["key"]: f for f in FIELD_SPECS}


def model_available():
    """True when at least one model API key is configured in the env."""
    keys = os.environ.get("GEMINI_API_KEYS", "") or os.environ.get("GEMINI_API_KEY", "")
    return any(k.strip() for k in keys.split(","))


def _api_key():
    keys = os.environ.get("GEMINI_API_KEYS", "") or os.environ.get("GEMINI_API_KEY", "")
    for k in keys.split(","):
        if k.strip():
            return k.strip()
    return ""


def _model_name():
    return (os.environ.get("REGULATION_EXTRACT_MODEL")
            or os.environ.get("GEMINI_MODEL")
            or "gemini-3.5-flash-lite")


_PROMPT = """You extract structured academic-regulation values from a faculty's
official regulation text. Answer with ONE JSON object only — no markdown,
no commentary.

Schema:
{
  "values": {
    "<field>": {"value": <number|boolean|null>, "confidence": "high"|"low"}
  },
  "prerequisites": [{"course": "ABC123", "prerequisites": ["ABC100", "..."]}]
}

Fields to extract (use EXACTLY these keys):
- total_hours: total credit hours required for graduation (integer)
- min_gpa: minimum cumulative GPA required to graduate, on a 4.0 scale
- min_attendance: minimum attendance percentage required (number, e.g. 75)
- max_semesters: maximum number of semesters of study allowed (integer)
- high_gpa_threshold: GPA at/above which the highest registration cap applies
- high_gpa_max_hours: max credit hours per semester for students at/above that GPA (integer)
- regular_max_hours: max credit hours per semester for a regular student (integer)
- probation_max_hours: max credit hours per semester under academic probation (integer)
- severe_probation_max_hours: max credit hours under severe probation (integer)
- summer_max_hours: max credit hours in the summer semester (integer)
- max_courses: maximum number of courses per semester (integer)
- training_unlock_hours: completed credit hours after which field training becomes available (integer hours; if the text states only a percentage, return null)
- project_unlock_hours: completed credit hours after which the graduation project may be registered (integer hours; if the text states only a percentage, return null)
- retake_latest_counts: true if, on repeating a course, the LATEST grade is the one counted
- retake_max_points: on a retake, the grade is capped at this many points on a 4.0 scale (e.g. 3.0 for a B cap); null if no cap is stated

Rules:
- Extract ONLY what the text explicitly states. If a field is not stated,
  or you are not sure, return {"value": null, "confidence": "low"}.
- NEVER invent, round, convert, or borrow values from other regulations.
- "confidence": "high" only when the value is stated unambiguously.
- prerequisites: include ONLY if the text contains a curriculum /
  prerequisite table or explicit prerequisite statements. Course codes
  exactly as written. Otherwise return an empty list.

REGULATION TEXT:
\"\"\"
{text}
\"\"\"
"""


def _validate(spec, raw_value, confidence):
    """-> (value, needs_review). Anything missing, low-confidence, of the
    wrong type, or out of range becomes (None, True): flagged, left empty."""
    if raw_value is None or confidence != "high":
        return None, True
    kind = spec["kind"]
    try:
        if kind == "int":
            if isinstance(raw_value, bool):
                return None, True
            value = int(raw_value)
            if float(raw_value) != float(value):
                return None, True
        elif kind == "float":
            if isinstance(raw_value, bool):
                return None, True
            value = float(raw_value)
        elif kind == "bool":
            if not isinstance(raw_value, bool):
                return None, True
            value = raw_value
        else:
            return None, True
    except (TypeError, ValueError):
        return None, True
    if spec["min"] is not None and not (spec["min"] <= value <= spec["max"]):
        return None, True
    return value, False


def _sanity_flags(values):
    """Cross-field sanity: the hour caps must descend high >= regular >=
    probation >= severe. If the extracted set violates that, flag every
    involved value for review instead of silently keeping a wrong set."""
    chain = ["high_gpa_max_hours", "regular_max_hours",
             "probation_max_hours", "severe_probation_max_hours"]
    present = [(k, values[k]["value"]) for k in chain
               if values.get(k, {}).get("value") is not None]
    vals = [v for _, v in present]
    if vals != sorted(vals, reverse=True):
        for k, _ in present:
            values[k] = {"value": None, "needs_review": True}
    return values


def _parse_response(text):
    """Parse the model's JSON reply into validated values + prerequisites."""
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        raise ValueError("model reply was not JSON")
    data = json.loads(m.group(0))
    raw_values = data.get("values") or {}
    values = {}
    for spec in FIELD_SPECS:
        entry = raw_values.get(spec["key"]) or {}
        if not isinstance(entry, dict):
            entry = {"value": entry, "confidence": "low"}
        value, needs_review = _validate(spec, entry.get("value"),
                                        entry.get("confidence"))
        values[spec["key"]] = {"value": value, "needs_review": needs_review}
    values = _sanity_flags(values)
    prereqs = []
    for item in data.get("prerequisites") or []:
        if not isinstance(item, dict):
            continue
        course = str(item.get("course") or "").strip().upper()
        pres = [str(p).strip().upper() for p in (item.get("prerequisites") or [])
                if str(p).strip()]
        if course:
            prereqs.append({"course": course, "prerequisites": pres})
    return {"values": values, "prerequisites": prereqs}


def extract(text):
    """THE replaceable extraction entry point.

    Returns {"values": {key: {"value": ..., "needs_review": bool}},
             "prerequisites": [{"course": code, "prerequisites": [codes]}]}.
    Raises ModelNotConfigured when no model key is configured, and
    ValueError when the model reply cannot be used."""
    key = _api_key()
    if not key:
        raise ModelNotConfigured(
            "استخراج الأرقام والقواعد يحتاج نموذجاً مُعدّاً على الخادم "
            "(مفتاح النموذج غير موجود في هذا التشغيل).")
    from google import genai
    client = genai.Client(api_key=key)
    prompt = _PROMPT.replace("{text}", (text or "")[:60000])
    resp = client.models.generate_content(model=_model_name(),
                                          contents=prompt)
    return _parse_response(getattr(resp, "text", "") or "")
