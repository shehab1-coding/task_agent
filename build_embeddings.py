# -*- coding: utf-8 -*-
"""
Optional: build the regulation embeddings offline (faster server start).
Recommended with BAAI/bge-m3: the model is heavy, so embedding the passages on your own PC
once makes the server start faster.

    python build_embeddings.py            # every active faculty
    python build_embeddings.py cs_ai      # one faculty

Needs sentence-transformers + the model named by EMBED_MODEL (run it on your own PC).
Writes faculties/<slug>/embeddings.npz - upload that file with the project. Re-run it whenever
knowledge.txt changes (passages that are not in the file are embedded by the server at run time,
so a stale file is slower, never wrong).
"""
import sys

import faculties
import route_semantic


def main(argv):
    slugs = argv or [f["slug"] for f in faculties.active_list()]
    if not slugs:
        sys.exit("no active faculties found")
    emb = route_semantic.SentenceEmbedder()
    for slug in slugs:
        n = route_semantic.build_file(slug, emb)
        print(f"{slug}: {n} passages -> {route_semantic._npz_path(slug)}")


if __name__ == "__main__":
    main(sys.argv[1:])
