# -*- coding: utf-8 -*-
"""Plumbing tests for the 3-route router. Run:  python3 -I -m unittest discover -s tests -t .
The semantic route uses a tiny fake embedder here (no model download); real BGE-M3 quality
has to be tuned separately on real student questions."""
import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

import query_router
import route_lookup
import route_registration
import route_semantic

SLUG = "cs_ai"


STOP = {"the", "is", "a", "of", "and", "to", "in", "does", "do", "how", "when", "are", "for", "on", "or", "by", "that"}


class FakeEmbedder:
    """Hashed word-unigram vectors, L2-normalised."""
    def encode(self, texts, query=False):
        out = np.zeros((len(texts), 512), dtype="float32")
        for i, t in enumerate(texts):
            for w in t.lower().replace(".", " ").replace("?", " ").replace(":", " ").split():
                if w in STOP:
                    continue
                out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % 512] += 1
        n = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.where(n == 0, 1, n)


class Registration(unittest.TestCase):
    def test_gpa_tiers(self):
        for q, hrs in [("اسجل كام ساعه لو معدلي 3.4", 21), ("معدلي ٣.٢ اقدر اسجل كام ساعه", 21)]:
            self.assertIn(f"لحد {hrs} ساعة", route_registration.answer(q, SLUG) or "", q)
        for q, hrs in [("max hours with GPA 2.5", 18), ("how many credit hours with 1.5 gpa", 15),
                       ("how many credit hours with 0.8 gpa", 12)]:
            self.assertIn(f"up to {hrs} hours", route_registration.answer(q, SLUG) or "", q)

    def test_summer_and_courses(self):
        self.assertIn("9 ساعات", route_registration.answer("كام ساعه في الصيفي", SLUG))
        self.assertIn("7 مواد", route_registration.answer("اسجل كام ماده؟", SLUG))

    def test_profile_gpa_and_table(self):
        self.assertIn("15 ساعة", route_registration.answer("اسجل كام ساعه", SLUG, {"gpa": 1.4, "hours": 50}))
        self.assertIn("21 ساعة", route_registration.answer("اسجل كام ساعه", SLUG))   # table

    def test_not_registration(self):
        self.assertIsNone(route_registration.answer("هل في ترم صيفي", SLUG))
        self.assertIsNone(route_registration.answer("max hours", "dentistry"))        # no rule table


class Lookup(unittest.TestCase):
    def test_facts(self):
        a = route_lookup.answer("كام ساعة مادة CSC124؟", SLUG)
        self.assertIn("عدد الساعات: 3", a)
        self.assertNotIn("المتطلب السابق", a)                       # only what was asked
        self.assertIn("CSC115", route_lookup.answer("what are the prerequisites of CSC 124", SLUG))
        self.assertIn("المستوى والفصل: المستوى الأول، الفصل الأول", route_lookup.answer("Calculus في انهي ترم؟", SLUG))
        self.assertIn("GEN002", route_lookup.answer("English (2) كام ساعه ومتطلباتها", SLUG))

    def test_english_question_english_reply(self):
        a = route_lookup.answer("how many credit hours is CSC124", SLUG)
        self.assertIn("Credit hours: 3", a)
        self.assertNotIn("عدد", a)
        b = route_registration.answer("how many hours in the summer", SLUG)
        self.assertIn("9 hours", b)

    def test_personal_or_unknown_goes_on(self):
        self.assertIsNone(route_lookup.answer("ينفع اسجل CSC124", SLUG))
        self.assertIsNone(route_lookup.answer("الجو حلو النهارده", SLUG))
        self.assertIsNone(route_lookup.answer("كام ساعه ZZZ999", SLUG))


class Semantic(unittest.TestCase):
    def setUp(self):
        route_semantic.set_embedder(FakeEmbedder())
        route_semantic.MIN_SCORE = 0.3

    def test_match_and_miss(self):
        a = route_semantic.answer("مدة الفصل الصيفي 8 أسابيع", SLUG)
        self.assertIn("8 أسابيع", a or "")
        self.assertIsNone(route_semantic.answer("zebra pizza volcano", SLUG))

    def test_english_question_uses_english_text(self):
        a = route_semantic.answer("how long does the summer semester last", SLUG)
        self.assertIn("8 weeks", a or "")

    def test_admin_chunks_are_searchable(self):
        a = route_semantic.answer("when is the registration deadline", SLUG,
                                  ["registration deadline: 15 September"])
        self.assertIn("15 September", a or "")


class CountingEmbedder(FakeEmbedder):
    def __init__(self):
        self.texts = 0

    def encode(self, texts, query=False):
        self.texts += len(texts)
        return super().encode(texts, query)


class Precomputed(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.orig = route_semantic._npz_path
        route_semantic._npz_path = lambda slug: os.path.join(self.tmp, slug + ".npz")
        route_semantic.MIN_SCORE = 0.3

    def tearDown(self):
        route_semantic._npz_path = self.orig

    def test_file_replaces_runtime_embedding_of_the_regulation(self):
        route_semantic.set_embedder(FakeEmbedder(), "fake-v1")
        n = route_semantic.build_file(SLUG, FakeEmbedder())
        self.assertGreater(n, 10)
        # "server start": fresh caches, a counting model
        emb = CountingEmbedder()
        route_semantic.set_embedder(emb, "fake-v1")
        self.assertIn("8 أسابيع", route_semantic.answer("مدة الفصل الصيفي 8 أسابيع", SLUG))
        self.assertEqual(emb.texts, 1)              # only the student's question was embedded
        # an admin row is not in the file -> embedded at run time (1 row + 1 question)
        route_semantic.answer("when is the registration deadline", SLUG, ["registration deadline: 15 September"])
        self.assertEqual(emb.texts, 3)

    def test_file_from_another_model_is_ignored(self):
        route_semantic.set_embedder(FakeEmbedder(), "fake-v1")
        route_semantic.build_file(SLUG, FakeEmbedder())
        emb = CountingEmbedder()
        route_semantic.set_embedder(emb, "fake-v2")
        route_semantic.answer("مدة الفصل الصيفي 8 أسابيع", SLUG)
        self.assertGreater(emb.texts, 10)           # had to embed the whole regulation again


class Router(unittest.TestCase):
    def setUp(self):
        route_semantic.set_embedder(FakeEmbedder())
        route_semantic.MIN_SCORE = 0.3

    def test_order(self):
        self.assertEqual(query_router.route("max hours with GPA 2.5", SLUG)["route"], "registration")
        self.assertEqual(query_router.route("كام ساعة مادة CSC124؟", SLUG)["route"], "lookup")
        self.assertEqual(query_router.route("مدة الفصل الصيفي 8 أسابيع", SLUG)["route"], "semantic")
        self.assertIsNone(query_router.route("zebra pizza volcano", SLUG))

    def test_personal_skips_semantic(self):
        self.assertIsNone(query_router.route("what is my gpa and my grades", SLUG))


class ColloquialLookup(unittest.TestCase):
    def test_arabic_and_colloquial_course_names(self):
        self.assertIn("CSC125", route_lookup.answer("المادة بتاعة الداتابيز ساعاتها كام", SLUG))
        self.assertIn("AI127", route_lookup.answer("الباترن ريكوجنيشن عايزه ايه قبلها", SLUG))
        self.assertIn("BAS113", route_lookup.answer("الجبر الخطي بتتدرس امتى", SLUG))
        self.assertIn("BIO312", route_lookup.answer("متطلبات بيولوجيكال داتابيز", SLUG))   # longer alias beats "داتابيز"
        self.assertIn("المقرر: \u2068Biological Database", route_lookup.answer("متطلبات بيولوجيكال داتابيز", SLUG))   # one card, not two
        self.assertIn("AI415", route_lookup.answer("كام ساعه مشروع التخرج الذكاء الاصطناعي 1", SLUG))

    def test_lab_or_faculty_names_are_not_courses(self):
        self.assertIsNone(route_lookup.answer("كام ساعه معمل الفيزياء", SLUG))
        self.assertIsNone(route_lookup.answer("كام ساعه في كلية الحاسبات والذكاء الاصطناعي", SLUG))

    def test_semester_listing(self):
        a = route_lookup.answer("ايه مواد سنة اولى ترم اول", SLUG)
        self.assertIn("إجمالي 18 ساعة", a)
        self.assertIn("GEN002", a)
        self.assertNotIn("GEN101", a)
        b = route_lookup.answer("what courses are in level 2 semester 1", SLUG)
        self.assertIn("17 hours in total", b)
        c = route_lookup.answer("مواد سنة تالتة", SLUG)                 # level 3 needs the specialization
        self.assertIn("بتختلف حسب التخصص", c)
        d = route_lookup.answer("مواد الفرقة الرابعة امن سيبراني ترم تاني", SLUG)
        self.assertIn("SEC421", d)
        self.assertNotIn("AI425", d)

    def test_listing_is_not_confused_with_personal_or_course_questions(self):
        self.assertIsNone(route_lookup.answer("ايه المواد اللي فاضلالي في الترم الاول سنة اولى", SLUG))
        self.assertIn("BAS112", route_lookup.answer("كام ساعه calculus ترم اول سنة اولى", SLUG))   # a course -> course card
        self.assertEqual(query_router.route("كام ماده في سنة اولى ترم اول", SLUG)["route"], "lookup")


class RegistrationAllowed(unittest.TestCase):
    def test_is_this_many_hours_allowed(self):
        self.assertIn("أعلى حد ممكن", route_registration.answer("ينفع اخد 24 ساعه الترم ده", SLUG))
        a = route_registration.answer("ينفع اخد 24 ساعه الترم ده", SLUG, {"gpa": 3.4, "hours": 60})
        self.assertIn("أكتر من المسموح", a)
        self.assertIn("20 ساعة مسموحة", route_registration.answer("ممكن اسجل 20 ساعه ومعدلي 3.5", SLUG))
        self.assertIn("لا", route_registration.answer("ينفع اسجل 12 ساعه في الصيفي", SLUG))
        self.assertIn("is not allowed", route_registration.answer("can i take 30 hours", SLUG))

    def test_how_many_courses(self):
        self.assertIn("أيوه", route_registration.answer("ممكن اخد 6 مواد؟", SLUG))
        self.assertIn("لا", route_registration.answer("ممكن اخد 9 مواد؟", SLUG))


class FollowUps(unittest.TestCase):
    def setUp(self):
        route_semantic.set_embedder(FakeEmbedder())
        route_semantic.MIN_SCORE = 0.3

    def test_summer_follow_up(self):
        r = query_router.route("والصيفي؟", SLUG, history=[{"user": "اسجل كام ساعه", "bot": "..."}])
        self.assertEqual(r["route"], "registration")
        self.assertIn("9 ساعات", r["reply"])
        self.assertTrue(r.get("followup"))

    def test_course_follow_up(self):
        r = query_router.route("طب ومتطلباتها؟", SLUG, history=[{"user": "كام ساعة مادة CSC124؟", "bot": "..."}])
        self.assertEqual(r["route"], "lookup")
        self.assertIn("CSC115", r["reply"])

    def test_no_follow_up_after_chit_chat_or_without_history(self):
        r = query_router.route("والصيفي؟", SLUG, history=[{"user": "السلام عليكم", "bot": "اهلا"}])
        self.assertFalse(r and r.get("followup"))
        r = query_router.route("والصيفي؟", SLUG)
        self.assertFalse(r and r.get("followup"))


class Faq(unittest.TestCase):
    def setUp(self):
        route_semantic.set_embedder(FakeEmbedder())
        route_semantic.MIN_SCORE = 0.3
        route_semantic.FAQ_MIN_SCORE = 0.5

    def tearDown(self):
        route_semantic.FAQ_MIN_SCORE = 0.70

    def test_faq_answer_in_the_language_of_the_question(self):
        d = route_semantic.decide("نسبة الحضور المطلوبة كام", SLUG)
        self.assertEqual((d["kind"], d["id"]), ("faq", "attendance"))
        self.assertIn("75%", d["reply"])
        e = route_semantic.decide("what is the required attendance", SLUG)
        self.assertEqual(e["id"], "attendance")
        self.assertIn("mandatory", e["reply"])
        self.assertNotIn("إلزامي", e["reply"])

    def test_below_threshold_falls_back_to_passages_then_gemini(self):
        route_semantic.FAQ_MIN_SCORE = 0.99
        d = route_semantic.decide("مدة الفصل الصيفي 8 أسابيع", SLUG)
        self.assertEqual(d["kind"], "passage")
        self.assertIsNone(route_semantic.decide("zebra pizza volcano", SLUG))

    def test_faq_file_is_consistent(self):
        entries = route_semantic.faq_entries(SLUG)
        ids = [e["id"] for e in entries]
        self.assertEqual(len(ids), len(set(ids)))
        for e in entries:
            self.assertGreaterEqual(len(e["q"]), 3, e["id"])
            self.assertTrue(e["ar"].strip() and e["en"].strip(), e["id"])
        import json
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval_questions.json"), encoding="utf-8") as f:
            items = json.load(f)
        for it in items:
            exp = it["expect"]
            for i in ([] if exp == "none" else ([exp] if isinstance(exp, str) else exp)):
                self.assertIn(i, ids, it["q"])

    def test_eval_script_runs(self):
        import json
        import eval_semantic
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval_questions.json"), encoding="utf-8") as f:
            items = json.load(f)
        lines = []
        rows = eval_semantic.evaluate(items, SLUG, embedder=FakeEmbedder(), out=lines.append)
        self.assertEqual(len(rows), len(items))
        self.assertTrue(any("FAQ_MIN_SCORE sweep" in l for l in lines))

    def test_precomputed_file_covers_faq_questions(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        orig = route_semantic._npz_path
        route_semantic._npz_path = lambda slug: os.path.join(tmp, slug + ".npz")
        try:
            route_semantic.set_embedder(FakeEmbedder(), "fake-v1")
            route_semantic.build_file(SLUG, FakeEmbedder())
            emb = CountingEmbedder()
            route_semantic.set_embedder(emb, "fake-v1")
            self.assertEqual(route_semantic.decide("نسبة الحضور المطلوبة كام", SLUG)["id"], "attendance")
            self.assertEqual(emb.texts, 1)              # FAQ questions + passages came from the file
        finally:
            route_semantic._npz_path = orig


if __name__ == "__main__":
    unittest.main()
