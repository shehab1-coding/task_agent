# Smart Academic Advisor

**Live demo:** https://smartacademicadvisor.tech
**Repository:** https://github.com/shehab1-coding/task_agent

Smart Academic Advisor is an AI-powered academic advising platform for university students. It answers questions about courses, prerequisites, credit-hour limits, registration rules and university regulations in Arabic or English, and gives each student a personal dashboard with their academic record, graduation plan and early warnings.

The chatbot does not guess: every question is routed first to deterministic rules and exact curriculum data, then to semantic search over the faculty regulations, and only then to a Gemini agent with the retrieved context. Each reply shows where the answer came from.

## Features

- **AI academic chatbot** — asks about courses, prerequisites, credit-hour caps by GPA, summer registration and regulations, in Arabic or English, with follow-up questions understood from context.
- **Question routing** — registration rules → exact course lookup → semantic search over regulations (BAAI/bge-m3 embeddings) → Gemini agent with database tools.
- **Student dashboard** — academic record, course map, "what-if" simulation, graduation plan semester by semester to 138 credit hours, and early warnings (probation risk, failed prerequisite-blocking courses, overload, delay risk).
- **Advisor and admin panels** — scoped permissions per faculty/advisor, analytics (most-asked questions, course failures, projected demand, students at risk), and an audit log.
- **Accounts and security** — hashed passwords, email verification codes, login lockout after repeated failures, session invalidation on password change, CSRF protection and role-based access checks on the server.
- **CSV transcript import** — upload a transcript CSV and the record, GPA and plan update automatically.
- **Multi-faculty data** — each faculty is a folder under `faculties/` with its curriculum, regulations and FAQ; new faculties can be added without code changes.
- **University platform connection** — optional API sync and signed launch so a university platform can push student data and let students enter with their university account.

## Tech Stack

- **Backend:** Python, Flask, Flask-SQLAlchemy, Werkzeug, Gunicorn
- **Database:** SQLite locally, PostgreSQL in production
- **AI:** Google Gemini (`google-genai`), BAAI/bge-m3 embeddings via sentence-transformers, NumPy
- **Frontend:** HTML, CSS and JavaScript templates served by Flask
- **Deployment:** Docker / docker-compose, Caddy, Procfile for PaaS hosts

## Getting Started

```bash
git clone https://github.com/shehab1-coding/task_agent.git
cd task_agent
pip install -r requirements.txt
```

Set your Gemini API key as an environment variable:

```powershell
# Windows PowerShell
setx GEMINI_API_KEYS "your-key-here"
```

```bash
# Linux / macOS
export GEMINI_API_KEYS="your-key-here"
```

Then run:

```bash
python app.py
```

Open http://127.0.0.1:5000 and create a new account. The database is created automatically in the `instance/` folder on first run. No data or keys are included in this repository.

Demo accounts with fictional, regulation-compliant data are seeded automatically on a fresh non-production run (see `HOW-TO-RUN.txt`). The demo paths work without a Gemini key.

## Project Structure

```text
app.py                  Flask application entry point
query_router.py         Routes every chat question (rules → lookup → semantic → Gemini)
route_registration.py   Credit-hour caps, summer cap, max courses
route_lookup.py         Exact course facts and level/semester course lists
route_semantic.py       Embedding search over FAQ and regulation passages
agent_brain.py          Gemini agent and its tools
models.py               Database models
blueprints/             Chat, student, admin, advisor and platform routes
faculties/              Per-faculty curriculum, regulations and FAQ data
templates/  static/     Web interface
tests/                  Unit tests
```

## Adding a Faculty

Copy `faculties/_template` to `faculties/<name>`, edit `config.json`, put the faculty regulations in `knowledge.txt` (and `knowledge_en.txt` for English), add its curriculum and FAQ, then restart the server. See `faculties/README.md`.

## Tests

```bash
python3 -I -m unittest discover -s tests -t .
```

## Chatbot Routing Details

Question routing (3 routes, then Gemini): `query_router.py` sends every chat message through, in order:

1. `route_registration.py` — rule table (credit-hour cap by GPA, summer cap, max courses); also answers "ينفع اخد 24 ساعه؟" / "ممكن اخد 6 مواد؟" with yes/no; numbers come from `faculties/<slug>/config.json` → `rules.registration`.
2. `route_lookup.py` — exact facts about a course (hours, level/semester, prerequisites) and the course list of a level+semester ("مواد سنة اولى ترم اول"), read from `faculties/<slug>/curriculum.json`. Courses are found by code, English name or an Arabic/colloquial alias from `faculties/<slug>/course_aliases.json` ("الداتابيز").
3. `route_semantic.py` — BAAI/bge-m3 embeddings, two layers: FAQ (`faculties/<slug>/faq.json`, questions written like students ask, in Egyptian Arabic + English, with a short answer in both languages) and passages (`knowledge.txt` Arabic / `knowledge_en.txt` English + admin rows).

If nothing matches, the Gemini agent answers with its DB tools. Follow-ups like "والصيفي؟" / "طب ومتطلباتها؟" are joined to the previous registration/course question.

Environment: `EMBED_MODEL` (default `BAAI/bge-m3`; `intfloat/multilingual-e5-small` also works), `FAQ_MIN_SCORE` (default 0.85) and `SEMANTIC_MIN_SCORE` (default 0.75) — deliberately high: only near-exact clear regulation questions get a canned reply; everything else goes to Gemini with the retrieved FAQ/passages as context, so a loose match can no longer hijack ordinary speech. `EMBED_ENABLED=0` turns route 3 off. BGE-M3 needs 2–3 GB of RAM (about 2 GB download); e5-small is ~470 MB if the server is small.

Tune and measure (needs sentence-transformers):

```bash
python eval_semantic.py            # accuracy, threshold sweep, suggestion
python try_semantic.py "سؤال"      # best FAQ entries / passages for any question
python build_embeddings.py         # precompute embeddings; re-run after editing knowledge or FAQ
```

Each bot reply shows a small "who answered" tag (قواعد التسجيل / بيانات المادة / اللايحة / Gemini). Hide it for everyone with `SHOW_ROUTE=0`; the route is always saved in `chat.route` for review.

The answer follows the language of the question: any Arabic letter → Arabic reply, otherwise English. Keep `knowledge.txt` and `knowledge_en.txt` in the same order with the same facts, and rebuild embeddings after editing either one.
