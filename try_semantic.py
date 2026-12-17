# -*- coding: utf-8 -*-
"""
Try the semantic route on real questions before trusting it.

    python try_semantic.py "الحد الاقصى للغياب كام" "ينفع اسجل صيفي؟"
    python try_semantic.py --file questions.txt            # one question per line
    python try_semantic.py --faculty cs_ai --top 3 --file questions.txt
    EMBED_MODEL=intfloat/multilingual-e5-small python try_semantic.py ...   # compare with another model

For each question it prints the best FAQ entries and regulation passages with their cosine score, and
whether the bot would answer from the FAQ / a passage or send the question on to Gemini.
For a proper measurement with expected answers use eval_semantic.py.
Needs: pip install sentence-transformers numpy
"""
import argparse
import sys

import route_semantic


def run(questions, slug, top_k=2, embedder=None, out=print):
    if embedder is not None:
        route_semantic.set_embedder(embedder, getattr(embedder, "name", None))
    for q in questions:
        info = route_semantic.explain(q, slug, top_k=top_k)
        if not info["faq"] and not info["passages"]:
            out(f"\n? {q}\n   (route unavailable: model not loaded or no knowledge text)")
            continue
        d = info["decision"]
        verdict = f"-> {d['kind'].upper()}" if d else "-> GEMINI"
        out(f"\n? {q}\n   {verdict}   (FAQ threshold {route_semantic.FAQ_MIN_SCORE}, passage threshold {route_semantic.MIN_SCORE})")
        for score, entry, matched in info["faq"]:
            out(f"   FAQ     {score:.3f}  {entry['id']}   (matched: {matched})")
        for score, passage in info["passages"]:
            out(f"   passage {score:.3f}  {passage[:100]}{'...' if len(passage) > 100 else ''}")


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("questions", nargs="*")
    ap.add_argument("--file", help="text file, one question per line")
    ap.add_argument("--faculty", default="cs_ai")
    ap.add_argument("--top", type=int, default=2)
    a = ap.parse_args(argv)
    qs = list(a.questions)
    if a.file:
        with open(a.file, encoding="utf-8") as f:
            qs += [l.strip() for l in f if l.strip()]
    if not qs:
        sys.exit("give some questions or --file")
    run(qs, a.faculty, a.top, embedder=route_semantic.SentenceEmbedder())


if __name__ == "__main__":
    main(sys.argv[1:])
