# -*- coding: utf-8 -*-
"""
Sphinx University - Faculty of Computers and Artificial Intelligence
Structured curriculum data (Phase 1: data preparation).

Source: official Student Guide (دليل الطالب), Faculty of Computers and AI,
Sphinx University - study plan tables pp. 47-69, grading table p. 36.

Codes, names, credit hours and prerequisites are the OFFICIAL ones from the
guide. "programs" lists which programs each course belongs to:
ai / bioinformatics / cyber_security (levels 1-2 are common to all).
"""

# Level thresholds in cumulative completed credit hours (Student Guide p. 33):
# freshman (100) < 30, sophomore (200) 30-62, junior (300) 63-97, senior (400) 98+
LEVEL_THRESHOLDS = [(98, "senior"), (63, "junior"), (30, "sophomore"), (0, "freshman")]

TOTAL_GRADUATION_HOURS = 138

# Official grading scale (Student Guide p. 36).
# Pass requires >= 50% overall AND >= 30% of the final written exam.
GRADE_POINTS = {
    "A+": 4.0, "A": 3.7, "A-": 3.4,
    "B+": 3.2, "B": 3.0, "B-": 2.8,
    "C+": 2.6, "C": 2.4, "C-": 2.2,
    "D+": 2.0, "D": 1.5, "D-": 1.0,
    "F": 0.0,    # below 50%
    "ABS": 0.0,  # absent from final exam without accepted excuse
    "FF": 0.0,   # debarred (disciplinary)
}
# W = withdrawn, I = incomplete, P = pass (pass/fail courses): recorded but no GPA points
NON_PASSING = {"F", "ABS", "FF", "W", "I"}
PASSING_GRADES = set(GRADE_POINTS) - {"F", "ABS", "FF"} | {"P"}
ALL_GRADES = set(GRADE_POINTS) | {"W", "I", "P"}

# Retake rule (p. 37 & p. 44): on a retake (after F or to improve GPA) the latest
# grade counts in the CGPA, capped at the highest B (83%) = 3.0 points.
RETAKE_MAX_POINTS = GRADE_POINTS["B"]

# Registration load caps (Student Guide pp. 39-40):
# CGPA >= 3.0 (or graduating this semester) -> up to 21h; 2.0 <= CGPA < 3.0 -> up to 18h;
# probation: CGPA < 2.0 and > 1.0 -> up to 15h; CGPA < 1.0 -> up to 12h.
# Summer -> max 9h. Max 7 courses per semester. Min 9h in fall/spring.
REGULAR_MAX_HOURS = 18
HIGH_GPA_MAX_HOURS = 21
PROBATION_MAX_HOURS = 15        # 1.0 <= CGPA < 2.0
SEVERE_PROBATION_MAX_HOURS = 12 # CGPA < 1.0
SUMMER_MAX_HOURS = 9
MAX_COURSES_PER_SEMESTER = 7

# Training (p. 45): 6 weeks, pass/fail, not counted in hours/GPA; allowed after
# 47% of hours (~65) or after completing level 2 (63h).
TRAINING_UNLOCK_HOURS = 63

# Graduation project (p. 38): two consecutive semesters, pass >= 50%;
# registration allowed after passing 70% of required hours (~97h) + its course prereq.
GRAD_PROJECT_UNLOCK_HOURS = 97

ALL_PROGRAMS = ("ai", "bioinformatics", "cyber_security")
SPECIALIZATIONS = {
    "undecided":      "لم يحدد بعد / Undecided",
    "ai":             "Artificial Intelligence",
    "bioinformatics": "Bioinformatics",
    "cyber_security": "Cyber Security",
}

# (code, name, credit_hours, level, semester, is_elective, programs, [prereq codes])
# semester: the plan semester it appears in (1 = fall, 2 = spring)
COURSES = [
    # ─── Level 1, Semester 1 (all programs, 18h) ─────────────────────────────
    ("GEN002", "English (1)",                          2, 1, 1, False, ALL_PROGRAMS, []),
    ("BAS112", "Calculus",                             3, 1, 1, False, ALL_PROGRAMS, []),
    ("BAS113", "Linear Algebra",                       3, 1, 1, False, ALL_PROGRAMS, []),
    ("BAS114", "Physics",                              3, 1, 1, False, ALL_PROGRAMS, []),
    ("GEN001", "Information Technology",               2, 1, 1, False, ALL_PROGRAMS, []),
    ("CSC115", "Introduction to Computer Systems",     2, 1, 1, False, ALL_PROGRAMS, []),
    ("BAS116", "Basic Electricity & Electronics",      3, 1, 1, False, ALL_PROGRAMS, []),
    ("BAS00E", "English (Remedial)",                   0, 1, 1, True,  ALL_PROGRAMS, []),

    # ─── Level 1, Semester 2 (all programs, 17h) ─────────────────────────────
    ("GEN101", "English (2)",                          2, 1, 2, False, ALL_PROGRAMS, ["GEN002"]),
    ("BAS123", "Probability and Statistics",           3, 1, 2, False, ALL_PROGRAMS, ["BAS113"]),
    ("CSC124", "Structural Programming",               3, 1, 2, False, ALL_PROGRAMS, ["CSC115"]),
    ("CSC125", "Database Management Systems",          3, 1, 2, False, ALL_PROGRAMS, []),
    ("BAS126", "Discrete Structures",                  3, 1, 2, False, ALL_PROGRAMS, ["BAS113"]),
    ("AI127",  "Introduction to Artificial Intelligence", 3, 1, 2, False, ALL_PROGRAMS, []),
    ("BAS00M", "Mathematics (Remedial)",               0, 1, 2, True,  ALL_PROGRAMS, []),

    # ─── Level 2, Semester 1 (all programs, 17h) ─────────────────────────────
    ("CSC222", "Algorithms and Data Structure",        2, 2, 1, False, ALL_PROGRAMS, ["BAS113"]),
    ("BAS221", "Modeling and Simulation",              3, 2, 1, False, ALL_PROGRAMS, ["CSC124"]),
    ("CSC214", "Computer Networks and Data Communication", 3, 2, 1, False, ALL_PROGRAMS, ["CSC115"]),
    ("CSC223", "Computer Architecture",                3, 2, 1, False, ALL_PROGRAMS, ["CSC115"]),
    ("AI216",  "Machine Learning and Pattern Recognition", 3, 2, 1, False, ALL_PROGRAMS, ["AI127"]),
    ("AI215",  "Digital Logic Design",                 3, 2, 1, False, ALL_PROGRAMS, ["BAS116"]),

    # ─── Level 2, Semester 2 (all programs, 17h) ─────────────────────────────
    ("CSC213", "Data Mining and Exploration",          3, 2, 2, False, ALL_PROGRAMS, ["CSC222"]),
    ("GENU01", "University Elective Course 1",         2, 2, 2, True,  ALL_PROGRAMS, []),
    ("AI224",  "Artificial Intelligence Programming Languages", 3, 2, 2, False, ALL_PROGRAMS, ["AI127"]),
    ("AI225",  "Processing Formal and Natural Languages", 3, 2, 2, False, ALL_PROGRAMS, ["AI216"]),
    ("CSC227", "Work-based Professional Project",      6, 2, 2, False, ALL_PROGRAMS, ["CSC124", "CSC125"]),

    # ─── Level 3, Semester 1 ─────────────────────────────────────────────────
    ("CSC313", "Computer Graphics and Vision",         3, 3, 1, False, ("ai",), ["BAS113"]),
    ("BAS212", "Operations Research",                  2, 3, 1, False, ALL_PROGRAMS, ["BAS123"]),
    ("CSC322", "Cloud Architecture and Computing",     3, 3, 1, False, ALL_PROGRAMS, ["CSC223"]),
    ("GEN211", "Intellectual Property",                2, 3, 1, False, ("ai", "bioinformatics", "cyber_security"), []),
    ("AI314",  "Agent Based Systems",                  3, 3, 1, False, ("ai", "cyber_security"), ["BAS221"]),
    ("AI315",  "Computational Cognitive Science",      3, 3, 1, False, ("ai", "cyber_security"), ["BAS221"]),
    ("CSC312", "Computer Security and Cryptography",   3, 3, 1, False, ("cyber_security",), ["CSC214", "GEN211"]),
    ("BIO314", "Introduction to Bioinformatics",       2, 3, 1, False, ("bioinformatics",), []),
    ("BIO312", "Biological Database",                  3, 3, 1, False, ("bioinformatics",), ["CSC125"]),
    ("BIO315", "Molecular and Cell Biology",           3, 3, 1, False, ("bioinformatics",), []),
    ("GENU02", "University Elective Course 2",         2, 3, 1, True,  ("bioinformatics", "cyber_security"), []),

    # ─── Level 3, Semester 2 ─────────────────────────────────────────────────
    ("AI324",  "Automated Reasoning",                  3, 3, 2, False, ("ai", "cyber_security"), ["AI314"]),
    ("AI325",  "Human Computer Interaction",           3, 3, 2, False, ("ai", "cyber_security"), ["AI225"]),
    ("AI326",  "Embedded Systems and Automation",      3, 3, 2, False, ("ai", "cyber_security"), ["AI314"]),
    ("AI323",  "Computational Neuroscience",           2, 3, 2, False, ALL_PROGRAMS, ["AI216"]),
    ("CSC311", "Big Data Analytics",                   3, 3, 2, False, ALL_PROGRAMS, ["CSC125", "CSC322"]),
    ("BIO321", "Basic and Population Genetics",        2, 3, 2, False, ("bioinformatics",), ["BIO315"]),
    ("BIO322", "Biochemistry",                         3, 3, 2, False, ("bioinformatics",), ["BIO312"]),
    ("BIO325", "Computational Biology",                3, 3, 2, False, ("bioinformatics",), ["BIO315"]),
    # AI L3 S2 includes University Elective Course 2 (own code GENU02A; GENU02 is L3 S1 for bioinformatics/cyber_security)
    ("GENU02A", "University Elective Course 2",         2, 3, 2, True,  ("ai",), []),

    # ─── Level 4, Semester 1 ─────────────────────────────────────────────────
    ("AI411",  "Principles and Design of IoT Systems", 3, 4, 1, False, ("ai",), ["AI326", "AI216"]),
    ("AI412",  "Theory of Automata and Formal Languages", 3, 4, 1, False, ("ai",), ["AI225"]),
    ("AI413",  "Interactive Systems Design",           3, 4, 1, False, ("ai",), ["AI225"]),
    ("AI414",  "Cyber-Physical Systems",               3, 4, 1, False, ("ai", "cyber_security"), ["AI326", "CSC312"]),
    ("AI415",  "Graduation Project in AI (I)",         3, 4, 1, False, ("ai",), ["CSC227"]),
    ("SEC411", "Foundations of Cyber Security",        3, 4, 1, False, ("cyber_security",), ["CSC312"]),
    ("SEC412", "Cyber Incident Response and Computer Network Forensics", 3, 4, 1, False, ("cyber_security",), ["CSC312"]),
    ("SEC413", "Network Visualization and Vulnerability Detection", 2, 4, 1, False, ("cyber_security",), ["CSC312"]),
    ("SEC415", "Graduation Project in Cyber Security (I)", 3, 4, 1, False, ("cyber_security",), ["CSC227"]),
    ("BIO411", "Genetic Engineering",                  3, 4, 1, False, ("bioinformatics",), ["BIO321"]),
    ("BIO413", "Biological Sequence Analysis",         3, 4, 1, False, ("bioinformatics",), ["BIO315"]),
    ("BIO414", "Genomics and Proteomics",              3, 4, 1, False, ("bioinformatics",), ["BIO315"]),
    ("BIO324", "Bioinformatics Programming",           3, 4, 1, False, ("bioinformatics",), ["CSC124"]),
    ("BIO415", "Graduation Project in Bioinformatics (I)", 3, 4, 1, False, ("bioinformatics",), ["CSC227"]),

    # ─── Level 4, Semester 2 ─────────────────────────────────────────────────
    ("AI421",  "Data Center Virtualization",           2, 4, 2, False, ("ai",), ["CSC322"]),
    ("AI422",  "Embedded and Real Time Operating Systems", 3, 4, 2, False, ("ai",), ["AI326"]),
    ("AI423",  "Wireless Sensor Protocols and Programming", 3, 4, 2, False, ("ai",), ["AI314", "AI412"]),
    ("AI424",  "Deep Learning",                        3, 4, 2, False, ("ai", "bioinformatics"), ["AI216"]),
    ("AI425",  "Graduation Project in AI (II)",        3, 4, 2, False, ("ai",), ["AI415"]),
    ("SEC421", "Secure Systems Architecture",          3, 4, 2, False, ("cyber_security",), ["SEC411"]),
    ("SEC422", "Cyber Security Risk Management",       3, 4, 2, False, ("cyber_security",), ["SEC411"]),
    ("SEC423", "Verification of Formal Reactive Systems", 3, 4, 2, False, ("cyber_security",), ["SEC413"]),
    ("SEC424", "Digital Forensics",                    3, 4, 2, False, ("cyber_security",), ["SEC412"]),
    ("SEC425", "Graduation Project in Cyber Security (II)", 3, 4, 2, False, ("cyber_security",), ["SEC415"]),
    ("BIO421", "Basic Modeling in Biotechnology",      3, 4, 2, False, ("bioinformatics",), ["AI215", "BIO411"]),
    ("BIO423", "Biometrics",                           3, 4, 2, False, ("bioinformatics",), ["BIO315"]),
    ("BIO422", "Computational Gene Finding and Genome Assembly", 3, 4, 2, False, ("bioinformatics",), ["BIO414"]),
    ("BIO425", "Graduation Project in Bioinformatics (II)", 3, 4, 2, False, ("bioinformatics",), ["BIO415"]),

    # ─── Elective pools (student picks 3 courses = 9h from their program's pool) ──
    # AI pool
    ("AIE31",  "Fog Computing",                        3, 4, 1, True, ("ai", "cyber_security"), ["CSC322"]),
    ("AIE32",  "Virtual Environment",                  3, 4, 1, True, ("ai",), ["AI411"]),
    ("AIE431", "Cloud Storage Infrastructure",         3, 4, 1, True, ("ai",), ["CSC322"]),
    ("AIE42",  "Software Architecture and Interoperability", 3, 4, 1, True, ("ai",), ["CSC223"]),
    ("AIE44",  "Cloud Strategy Planning and Management", 3, 4, 1, True, ("ai",), ["CSC322"]),
    ("AIE45",  "New Trends in IoT",                    3, 4, 1, True, ("ai",), ["CSC322"]),
    ("AIE46",  "New Trends in AI",                     3, 4, 1, True, ("ai",), ["CSC322"]),
    # Bioinformatics pool (CSC312 and AI315 above are also in this pool)
    ("BIOE31", "Methods and Applications of Molecular Modeling", 3, 4, 1, True, ("bioinformatics",), ["BIO411"]),
    ("BIOE42", "Multicellular Life",                   3, 4, 1, True, ("bioinformatics",), ["BIO414"]),
    ("BIOE44", "Recombinant DNA Techniques",           3, 4, 1, True, ("bioinformatics",), ["BIO414"]),
    ("BIOE46", "New Trends in Bioinformatics",         3, 4, 1, True, ("bioinformatics",), ["BIO414"]),
    # Cyber Security pool
    ("SECE32", "Ethical Hacking",                      3, 4, 1, True, ("cyber_security",), ["SEC412"]),
    ("SECE43", "Virtualization and Cloud Security",    3, 4, 1, True, ("cyber_security",), ["CSC322"]),
    ("SECE44", "Cyber Criminology",                    3, 4, 1, True, ("cyber_security",), ["SEC411"]),
    ("SECE45", "Enterprise Security and Information Assurance", 3, 4, 1, True, ("cyber_security",), ["CSC312"]),
    ("SECE46", "Systems Administration and Network Services", 3, 4, 1, True, ("cyber_security",), ["CSC214"]),
    ("SECE47", "Cyber Intelligence",                   3, 4, 1, True, ("cyber_security",), ["SEC412"]),
    ("SEC48",  "New Trends on Cyber Security",         3, 4, 1, True, ("cyber_security",), ["SEC412"]),
]

# Pool memberships beyond a course's "home" table (CSC312 + AI315 are Bio pool
# electives; SEC422 is an AI pool elective). Planning treats is_elective pool
# courses as choices; a student needs 3 pool courses (9h) from their program.
EXTRA_POOL_MEMBERSHIP = {
    "CSC312": ("bioinformatics",),  # elective option for bioinformatics
    "AI315":  ("bioinformatics",),  # elective option for bioinformatics
    "SEC422": ("ai",),              # elective option for AI
}
