# -*- coding: utf-8 -*-
"""
Measure the semantic route on real-looking questions and choose its thresholds.

    python eval_semantic.py                         # tests/eval_questions.json, BAAI/bge-m3
    EMBED_MODEL=intfloat/multilingual-e5-small python eval_semantic.py     # compare models
    python eval_semantic.py --file my_questions.json --faculty cs_ai

questions file: [{"q": "...", "expect": "faq_id" | ["faq_id", ...] | "none"}]
  expect = an FAQ id (or several acceptable ids)  -> the FAQ layer should answer with it
  expect = "none"                                 -> the question is NOT in the regulation, it must go on to Gemini

Prints every question with the best FAQ entry and its score, then a threshold sweep for FAQ_MIN_SCORE
and the highest passage score seen on the "none" questions (so SEMANTIC_MIN_SCORE can be put above it).
Add real student questions to the file over time: that is how the thresholds stay honest.
Needs: pip install sentence-transformers numpy   (run it on your own PC, the model is ~2 GB)
"""
import argparse
import json
import os
import sys

import route_semantic

HERE = os.path.dirname(os.path.abspath(__file__))


def _ids(expect):
    return [] if expect == "none" else ([expect] if isinstance(expect, str) else list(expect))


def evaluate(items, slug, embedder=None, out=print, sweep=(0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9)):
    if embedder is not None:
        route_semantic.set_embedder(embedder, getattr(embedder, "name", None))
    rows = []
    for it in items:
        faq = route_semantic.search_faq(it["q"], slug, 3)
        pas = route_semantic.search(it["q"], slug, None, 1)
        rows.append({"q": it["q"], "ids": _ids(it["expect"]),
                     "faq": [(round(s, 3), e["id"]) for s, e, _ in faq],
                     "pas": round(pas[0][0], 3) if pas else None})
    out(f"\nmodel: {route_semantic._model_id}   questions: {len(rows)}\n")
    for r in rows:
        top = r["faq"][0] if r["faq"] else (0.0, "-")
        if r["ids"]:
            mark = "OK " if top[1] in r["ids"] else "BAD"
        else:
            mark = "-- "
        out(f"{mark} {top[0]:.3f} {top[1]:<24} passage {r['pas']}   {r['q']}   (expect {r['ids'] or 'none'})")
    pos = [r for r in rows if r["ids"]]
    neg = [r for r in rows if not r["ids"]]
    top1 = sum(1 for r in pos if r["faq"] and r["faq"][0][1] in r["ids"])
    top3 = sum(1 for r in pos if any(i in r["ids"] for _, i in r["faq"]))
    out(f"\nFAQ ranking on the {len(pos)} in-regulation questions: top-1 {top1}/{len(pos)}, top-3 {top3}/{len(pos)}")
    out(f"\nFAQ_MIN_SCORE sweep   (positives: right/wrong/sent-on, negatives: wrongly-answered)")
    best = None
    for t in sweep:
        right = sum(1 for r in pos if r["faq"] and r["faq"][0][0] >= t and r["faq"][0][1] in r["ids"])
        wrong = sum(1 for r in pos if r["faq"] and r["faq"][0][0] >= t and r["faq"][0][1] not in r["ids"])
        sent = len(pos) - right - wrong
        fa = sum(1 for r in neg if r["faq"] and r["faq"][0][0] >= t)
        out(f"  {t:.2f}: right {right:>3}  wrong {wrong:>2}  to-Gemini {sent:>3}   | negatives answered by mistake: {fa}/{len(neg)}")
        if wrong == 0 and fa == 0 and (best is None or right > best[1]):
            best = (t, right)
    out(f"  -> suggested FAQ_MIN_SCORE: {best[0] if best else 'none gives 0 mistakes - add more FAQ questions or raise the bar'}")
    if neg:
        mx = max((r["pas"] or 0) for r in neg)
        out(f"\nhighest passage score on the out-of-regulation questions: {mx:.3f}  -> keep SEMANTIC_MIN_SCORE above it "
            f"(now {route_semantic.MIN_SCORE})")
    return rows


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=os.path.join(HERE, "tests", "eval_questions.json"))
    ap.add_argument("--faculty", default="cs_ai")
    a = ap.parse_args(argv)
    with open(a.file, encoding="utf-8") as f:
        items = json.load(f)
    evaluate(items, a.faculty, embedder=route_semantic.SentenceEmbedder())


if __name__ == "__main__":
    main(sys.argv[1:])
