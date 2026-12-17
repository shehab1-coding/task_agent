# -*- coding: utf-8 -*-
"""
Route 3 - Semantic Search (BAAI/bge-m3 by default)
===============================================================================
For everything that is not a fixed rule or a fixed course fact: the student may ask the
same thing in many different words. We cut the faculty's knowledge (knowledge.txt + the
admin-added rows) into passages, turn every passage into a vector with BGE-M3, do the same
for the question, and compare by cosine similarity. The same model must embed both sides. If the best passage is close enough we
answer with it; otherwise the caller goes on to Gemini.

Two layers, FAQ first:
  FAQ      faculties/<slug>/faq.json  - short answers, each with several QUESTIONS written the way students
           really ask (Egyptian Arabic, English). The question is matched against those questions
           (question <-> question is much closer than question <-> regulation paragraph) and the
           answer comes back in the language of the question.
  PASSAGE  knowledge.txt / knowledge_en.txt (+ admin rows) cut into passages - the older behaviour,
           used when no FAQ entry is close enough.

Env:
  EMBED_MODEL          model name/path (default BAAI/bge-m3; intfloat/multilingual-e5-small also works)
  FAQ_MIN_SCORE        cosine threshold for the FAQ layer to answer DIRECTLY (default 0.85)
  SEMANTIC_MIN_SCORE   cosine threshold for a passage to answer DIRECTLY (default 0.75)

Routing philosophy (owner's directive 2026-12-10): the rules/regulation
answer only CLEAR questions. Ordinary speech and anything ambiguous go
to Gemini — equipped with the retrieved FAQ/passages as context
(context_for below) plus the student record and tools — instead of a
canned reply matched on a shared word. Hence the high direct-answer
thresholds: a near-exact FAQ phrasing still answers instantly and
exactly; everything else is a conversation the model handles with the
data in front of it.
  EMBED_ENABLED        set to 0 to switch this route off (e.g. on a small server)
"""
import hashlib
import json
import os
import re
import threading

import faculties
from route_common import detect_lang, prefix

try:
    import numpy as np
except Exception:          # numpy missing -> route disabled, bot still works through Gemini
    np = None

MODEL_NAME = os.environ.get("EMBED_MODEL", "BAAI/bge-m3")
MIN_SCORE = float(os.environ.get("SEMANTIC_MIN_SCORE", "0.75"))
FAQ_MIN_SCORE = float(os.environ.get("FAQ_MIN_SCORE", "0.85"))
ENABLED = os.environ.get("EMBED_ENABLED", "1") != "0"
MAX_CHUNK = 450          # characters

_lock = threading.Lock()
_embedder = None         # object with .encode(list[str]) -> 2-D normalised float array
_failed = False
_model_id = MODEL_NAME   # stored with the precomputed file; vectors of another model are ignored
_embed_dim = None        # output dimension of the CURRENT embedder, learned from its first encode;
                         # cached vectors of any other dimension are invalid (they came from a
                         # different model — e.g. the shipped bge-m3 file is 1024-dim) and are dropped
_seeded = set()          # slugs whose embeddings.npz was already read
_vec_cache = {}          # sha1(text) -> vector
_chunk_cache = {}        # (slug, lang) -> (fingerprint, chunks, matrix)
_faq_cache = {}          # slug -> (fingerprint, entries, owner index per question, matrix)


class SentenceEmbedder:
    """Dense embeddings through sentence-transformers (loaded on first use).
    e5 models need "query: " / "passage: " in front of the text; other models need nothing."""
    def __init__(self, name=None):
        from sentence_transformers import SentenceTransformer
        self.name = name or MODEL_NAME
        is_e5 = "e5" in self.name.lower()
        self.query_prefix = "query: " if is_e5 else ""
        self.passage_prefix = "passage: " if is_e5 else ""
        print(f"[semantic] loading {self.name} ...", flush=True)
        self.model = SentenceTransformer(self.name)
        print("[semantic] model ready", flush=True)

    def encode(self, texts, query=False):
        pre = self.query_prefix if query else self.passage_prefix
        return np.asarray(self.model.encode([pre + t for t in texts], normalize_embeddings=True,
                                            batch_size=16, show_progress_bar=False),
                          dtype="float32")


BgeM3Embedder = SentenceEmbedder      # old name, kept so existing imports keep working


def set_embedder(obj, name=None):
    """Inject an embedder (tests, or a different backend)."""
    global _embedder, _failed, _model_id, _embed_dim
    _embedder, _failed, _model_id = obj, False, name or MODEL_NAME
    _embed_dim = None
    _vec_cache.clear()
    _chunk_cache.clear()
    _faq_cache.clear()
    _seeded.clear()


def _sha(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _npz_path(slug):
    return os.path.join(os.path.dirname(os.path.abspath(faculties.__file__)), slug, "embeddings.npz")


def _seed_from_file(slug):
    """Load faculties/<slug>/embeddings.npz (built offline by build_embeddings.py) into the vector
    cache, so the passages of the regulation never need the model at runtime."""
    if slug in _seeded or np is None:
        return
    _seeded.add(slug)
    path = _npz_path(slug)
    if not os.path.isfile(path):
        return
    try:
        with np.load(path, allow_pickle=False) as f:
            if str(f["model"]) != _model_id:
                print(f"[semantic] {path} was built with {f['model']}, not {_model_id}: ignored", flush=True)
                return
            n = 0
            for k, v in zip(f["shas"], f["vecs"]):
                _vec_cache["p:" + str(k)] = v
                n += 1
        print(f"[semantic] loaded {n} precomputed vectors for {slug}", flush=True)
    except Exception as e:
        print(f"[semantic] could not read {path}: {e}", flush=True)


def _faq_path(slug):
    return os.path.join(os.path.dirname(os.path.abspath(faculties.__file__)), slug, "faq.json")


def faq_entries(slug):
    """[{"id", "q": [questions], "ar": answer, "en": answer}] from faculties/<slug>/faq.json ([] if none)."""
    path = _faq_path(slug)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"[semantic] could not read {path}: {e}", flush=True)
        return []
    return [e for e in data if e.get("id") and e.get("q") and (e.get("ar") or e.get("en"))]


def _faq_questions(entries):
    return [(i, q.strip()) for i, e in enumerate(entries) for q in e["q"] if q.strip()]


def build_file(slug, embedder=None):
    """Embed the faculty's passages and FAQ questions and save them next to knowledge.txt. Returns the count."""
    chunks = list(dict.fromkeys(split_chunks(faculties.knowledge(slug, "ar")) +
                                split_chunks(faculties.knowledge(slug, "en"))))
    faq_q = [q for _, q in _faq_questions(faq_entries(slug))]
    texts = list(dict.fromkeys(chunks + faq_q))
    if not texts:
        raise ValueError(f"{slug}: no knowledge text to embed")
    emb = embedder or SentenceEmbedder()
    vecs = np.asarray(emb.encode(texts), dtype="float32")
    np.savez_compressed(_npz_path(slug), model=np.array(_model_id),
                        shas=np.array([_sha(c) for c in texts]), vecs=vecs)
    return len(texts)


def _get_embedder():
    global _embedder, _failed
    if np is None or _failed:
        return None
    if _embedder is not None:
        return _embedder            # an explicitly injected embedder is an explicit choice;
                                    # EMBED_ENABLED=0 only stops AUTO-loading the model below
    if not ENABLED:
        return None
    if _embedder is None:
        with _lock:
            if _embedder is None and not _failed:
                try:
                    _embedder = SentenceEmbedder()
                except Exception as e:
                    _failed = True
                    print(f"[semantic] route disabled, could not load {MODEL_NAME}: {e}", flush=True)
    return _embedder


def warmup():
    """Load the model now (call from a background thread at startup)."""
    if _get_embedder():
        for slug in [f["slug"] for f in faculties.active_list()]:
            for lang in ("ar", "en"):
                _index(slug, [], lang)   # reads embeddings.npz; embeds only passages missing from it
            _faq_index(slug)


def split_chunks(text):
    """Paragraph -> sentence-grouped passages of at most MAX_CHUNK characters."""
    chunks = []
    for para in re.split(r"\n\s*\n|\n", text or ""):
        para = para.strip()
        if len(re.findall(r"\w", para)) < 8:      # separators ("---"), page numbers, stray words
            continue
        if len(para) <= MAX_CHUNK:
            chunks.append(para)
            continue
        cur = ""
        for sent in re.split(r"(?<=[.!?؟])\s+", para):
            if cur and len(cur) + len(sent) + 1 > MAX_CHUNK:
                chunks.append(cur)
                cur = sent
            else:
                cur = (cur + " " + sent).strip()
        if cur:
            chunks.append(cur)
    return chunks


def _embed(texts, query=False):
    global _embed_dim
    keys = [("q:" if query else "p:") + _sha(t) for t in texts]
    missing = [(k, t) for k, t in zip(keys, texts) if k not in _vec_cache]
    if missing:
        emb = _get_embedder()          # the model is only needed for text we have no vector for
        vecs = np.asarray(emb.encode([t for _, t in missing], query=query), dtype="float32")
        dim = vecs.shape[1]
        if _embed_dim is None:
            _embed_dim = dim
        elif _embed_dim != dim:
            raise ValueError(f"embedder returned {dim}-dim vectors, expected {_embed_dim}")
        for (k, _), v in zip(missing, vecs):
            _vec_cache[k] = v
        # Dimension guard: the precomputed file is trusted by model NAME only, so its
        # vectors can belong to a different-dimension model than the embedder actually
        # in use (shipped bge-m3 file = 1024-dim). Mixing dimensions makes every
        # matrix @ query fail. Drop foreign-dimension vectors and re-embed the texts
        # that were requested here; cached matrices built from them are invalidated.
        stale = [k for k, v in _vec_cache.items() if v.shape[-1] != dim]
        if stale:
            for k in stale:
                del _vec_cache[k]
            _chunk_cache.clear()
            _faq_cache.clear()
            redo = [(k, t) for k, t in zip(keys, texts) if k not in _vec_cache]
            if redo:
                vecs2 = np.asarray(emb.encode([t for _, t in redo], query=query), dtype="float32")
                for (k, _), v in zip(redo, vecs2):
                    _vec_cache[k] = v
    return np.stack([_vec_cache[k] for k in keys])


def _drop_vector_state():
    """Forget every cached vector/matrix (used when a built matrix turns out to be
    dimension-incompatible with the current embedder's query vectors)."""
    _vec_cache.clear()
    _chunk_cache.clear()
    _faq_cache.clear()


def _index(slug, extra, lang="ar"):
    _seed_from_file(slug)
    chunks = split_chunks(faculties.knowledge(slug, lang)) + [c for c in (extra or []) if c.strip()]
    if not chunks:
        return None
    fp = hashlib.sha1("\n".join(chunks).encode("utf-8")).hexdigest()
    hit = _chunk_cache.get((slug, lang))
    if hit and hit[0] == fp:
        return hit[1], hit[2]
    matrix = _embed(chunks)
    _chunk_cache[(slug, lang)] = (fp, chunks, matrix)
    return chunks, matrix


def search(message, slug, extra_chunks=None, top_k=1):
    """[(score, passage)] best first, or [] when the route is unavailable."""
    if not slug or not message.strip() or _get_embedder() is None:
        return []
    idx = _index(slug, extra_chunks, detect_lang(message))   # Arabic question -> Arabic text, else English
    if not idx:
        return []
    chunks, matrix = idx
    q = _embed([message.strip()], query=True)[0]
    if matrix.shape[1] != q.shape[0]:
        # matrix was built from foreign-dimension cached vectors: drop and rebuild once
        _drop_vector_state()
        idx = _index(slug, extra_chunks, detect_lang(message))
        if not idx:
            return []
        chunks, matrix = idx
        q = _embed([message.strip()], query=True)[0]
    scores = matrix @ q
    order = np.argsort(-scores)[:top_k]
    return [(float(scores[i]), chunks[i]) for i in order]


def _faq_index(slug):
    _seed_from_file(slug)
    entries = faq_entries(slug)
    pairs = _faq_questions(entries)
    if not pairs:
        return None
    fp = hashlib.sha1("\n".join(q for _, q in pairs).encode("utf-8")).hexdigest()
    hit = _faq_cache.get(slug)
    if hit and hit[0] == fp:
        return hit[1], hit[2], hit[3]
    matrix = _embed([q for _, q in pairs])
    owners = [i for i, _ in pairs]
    _faq_cache[slug] = (fp, entries, owners, matrix)
    return entries, owners, matrix


def search_faq(message, slug, top_k=1):
    """[(score, entry, matched_question)] best entry first (one row per entry), [] when unavailable."""
    if not slug or not message.strip() or _get_embedder() is None:
        return []
    idx = _faq_index(slug)
    if not idx:
        return []
    entries, owners, matrix = idx
    q = _embed([message.strip()], query=True)[0]
    if matrix.shape[1] != q.shape[0]:
        # matrix was built from foreign-dimension cached vectors: drop and rebuild once
        _drop_vector_state()
        idx = _faq_index(slug)
        if not idx:
            return []
        entries, owners, matrix = idx
        q = _embed([message.strip()], query=True)[0]
    scores = matrix @ q
    pairs = _faq_questions(entries)
    best = {}
    for row, sc in enumerate(scores):
        o = owners[row]
        if o not in best or sc > best[o][0]:
            best[o] = (float(sc), entries[o], pairs[row][1])
    return sorted(best.values(), key=lambda t: -t[0])[:top_k]


def decide(message, slug, extra_chunks=None):
    """The semantic route's decision: {"kind": "faq"|"passage", "id", "score", "reply"} or None (-> Gemini).
    FAQ layer first (threshold FAQ_MIN_SCORE), then the regulation passages (threshold MIN_SCORE)."""
    lang = detect_lang(message)
    try:
        faq = search_faq(message, slug)
        if faq:
            score, entry, matched = faq[0]
            print(f"[semantic] best FAQ {entry['id']} {score:.3f} (min {FAQ_MIN_SCORE}) via: {matched}", flush=True)
            if score >= FAQ_MIN_SCORE:
                text = entry.get("en" if lang == "en" else "ar") or entry.get("ar") or entry.get("en")
                return {"kind": "faq", "id": entry["id"], "score": score, "reply": prefix(lang) + text}
        hits = search(message, slug, extra_chunks)
    except Exception as e:
        print(f"[semantic] search failed: {type(e).__name__}: {e}", flush=True)
        return None
    if not hits:
        return None
    score, passage = hits[0]
    print(f"[semantic] best passage score {score:.3f} (min {MIN_SCORE})", flush=True)
    if score < MIN_SCORE:
        return None
    return {"kind": "passage", "id": None, "score": score, "reply": prefix(lang) + passage}


def answer(message, slug, extra_chunks=None):
    """Reply text when the FAQ or a passage is close enough, else None (-> Gemini)."""
    hit = decide(message, slug, extra_chunks)
    return hit["reply"] if hit else None


def context_for(message, slug, extra_chunks=None,
                faq_floor=0.45, passage_floor=0.40):
    """Retrieved faculty data for Gemini's prompt: the closest curated FAQ
    answers and regulation passages for THIS message, above a low
    relevance floor. The model answers ordinary/ambiguous speech itself,
    but regulation facts in front of it come from the faculty's own data,
    never from the model's memory. Returns "" when nothing is relevant
    or retrieval is unavailable."""
    if not slug or not (message or "").strip():
        return ""
    lang = detect_lang(message)
    parts = []
    try:
        for score, entry, _matched in search_faq(message, slug, top_k=2):
            if score < faq_floor:
                continue
            text = entry.get("en" if lang == "en" else "ar") \
                or entry.get("ar") or entry.get("en")
            if text:
                parts.append(f"[FAQ {entry.get('id', '')} {score:.2f}] {text}")
        for score, passage in search(message, slug, extra_chunks, top_k=3):
            if score < passage_floor:
                continue
            parts.append(f"[regulation {score:.2f}] {passage}")
    except Exception as e:
        print(f"[semantic] context_for failed: {type(e).__name__}: {e}",
              flush=True)
        return ""
    if not parts:
        return ""
    return ("\n=== RETRIEVED FACULTY DATA FOR THIS MESSAGE ===\n"
            "Use ONLY the data above and below for faculty/regulation "
            "facts and numbers. If a regulation fact the student asks "
            "about is not in the provided data, say it is not available "
            "to you and point him to student affairs or his advisor — "
            "never invent a number or a rule. General scientific "
            "concepts (what a topic means, differences between concepts, "
            "study guidance) may be explained from your own knowledge; "
            "published course-content passages above are the faculty's "
            "own material and take priority for course content.\n"
            + "\n".join(parts) + "\n")


def explain(message, slug, extra_chunks=None, top_k=3):
    """For try_semantic / eval_semantic: the best FAQ entries and passages with their scores + the decision."""
    return {"faq": search_faq(message, slug, top_k),
            "passages": search(message, slug, extra_chunks, top_k),
            "decision": decide(message, slug, extra_chunks)}


# --- semantic intent detection (safety net behind keyword rules) ------------
# A course-fact question phrased without any expected keyword used to fall
# to the model, which could invent the fact (live bug 2026-12-11:
# "الايجنت بيقفل اي؟" -> "مش بتقفل حاجة"). When a course IS named but no
# keyword matched, compare the message's MEANING against example phrasings
# per fact type; only a confident match is answered from curriculum data.
INTENT_MIN_SCORE = float(os.environ.get("INTENT_MIN_SCORE", "0.55"))
_INTENT_EXAMPLES = {
    "blocks": ["المادة دي بتقفل ايه",
               "ايه المواد اللي مش هعرف اسجلها من غير المادة دي",
               "لو ماخدتش المادة دي هتأثر على ايه",
               "what courses depend on this course"],
    "prereq": ["ايه متطلبات المادة دي",
               "لازم اخد ايه قبل المادة دي",
               "what are the prerequisites of this course"],
    "hours": ["المادة دي كام ساعة معتمدة",
              "how many credit hours is this course"],
    "term": ["المادة دي بتتدرس في انهي ترم ومستوى",
             "when is this course taught"],
    "program": ["المادة دي اجبارية ولا اختيارية وتبع انهي تخصص",
                "is this course required or elective"],
}


def intent_for(message):
    """(intent, score) for a course-fact question, or (None, best_score).
    Never raises: no embedder -> (None, 0.0), caller falls through."""
    try:
        names, examples = [], []
        for intent, phrases in _INTENT_EXAMPLES.items():
            for p in phrases:
                names.append(intent)
                examples.append(p)
        vecs = _embed(examples)
        q = _embed([message], query=True)[0]
        scores = vecs @ q
        best = int(scores.argmax())
        score = float(scores[best])
        print(f"[intent] best {names[best]} {score:.3f} (min {INTENT_MIN_SCORE})",
              flush=True)
        if score >= INTENT_MIN_SCORE:
            return names[best], score
        return None, score
    except Exception as e:
        print(f"[intent] failed: {type(e).__name__}: {e}", flush=True)
        return None, 0.0
