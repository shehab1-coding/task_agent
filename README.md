# Chatbot
Question routing (3 routes, then Gemini)
----------------------------------------
query_router.py sends every chat message through, in order:
 1. route_registration.py  rule table (credit-hour cap by GPA, summer cap, max courses); also answers
                           "ينفع اخد 24 ساعه؟" / "ممكن اخد 6 مواد؟" with yes/no; numbers come from
                           faculties/<slug>/config.json -> rules.registration
 2. route_lookup.py        exact facts about a course (hours, level/semester, prerequisites) and the course
                           list of a level+semester ("مواد سنة اولى ترم اول"), read from
                           faculties/<slug>/curriculum.json. Courses are found by code, English name or an
                           Arabic/colloquial alias from faculties/<slug>/course_aliases.json ("الداتابيز")
 3. route_semantic.py      BAAI/bge-m3 embeddings, two layers:
                             FAQ      faculties/<slug>/faq.json: questions written like students ask
                                      (Egyptian Arabic + English) with a short answer in both languages
                             passages knowledge.txt (Arabic) / knowledge_en.txt (English) + admin rows
 -> nothing matched: the Gemini agent answers (with its DB tools).
Follow-ups: "والصيفي؟" / "طب ومتطلباتها؟" are joined to the previous registration/course question
(app.py passes the session history to the router).

Env: EMBED_MODEL (default BAAI/bge-m3, intfloat/multilingual-e5-small also works),
FAQ_MIN_SCORE (default 0.85) and SEMANTIC_MIN_SCORE (default 0.75) - deliberately HIGH since
2026-12-10: only near-exact clear regulation questions get a canned reply; everything else goes
to Gemini WITH the retrieved FAQ/passages as context (route_semantic.context_for), so a loose
match can no longer hijack ordinary speech. Tune with eval_semantic.py on your own PC;
eval_semantic.py on your own PC; EMBED_ENABLED=0 turns route 3 off.
BGE-M3 needs 2-3 GB of RAM (about 2 GB download). e5-small is ~470 MB if the server is small.

Tune and measure (needs sentence-transformers, run on your PC):
  python eval_semantic.py                 tests/eval_questions.json -> accuracy, threshold sweep, suggestion
  python try_semantic.py "سؤال" ...       see the best FAQ entries / passages for any question
  python build_embeddings.py              precompute faculties/<slug>/embeddings.npz (passages + FAQ questions);
                                          re-run after changing knowledge*.txt or faq.json
Keep adding real student questions to tests/eval_questions.json ("expect": an FAQ id, or "none" when the
question must go to Gemini). Add colloquial questions to faq.json whenever a real question missed.
Tests: python3 -I -m unittest discover -s tests -t .

"Who answered" label
--------------------
Each bot reply shows a small tag (قواعد التسجيل / بيانات المادة / اللايحة / Gemini).
Hide it for everyone: set the environment variable SHOW_ROUTE=0 (no code change).
The route is always saved in chat.route, so you can still review it in the database.


Languages
---------
The answer follows the language of the question: any Arabic letter -> Arabic reply, otherwise English.
Routes 1 and 2 have both wordings built in. Route 3 returns a passage of the regulation as written, so it
needs one text per language: faculties/<slug>/knowledge.txt (Arabic) and faculties/<slug>/knowledge_en.txt (English).
If a faculty has no knowledge_en.txt, English questions are answered from knowledge.txt.
Keep the two files in the same order and with the same facts; rebuild embeddings after editing either one.
