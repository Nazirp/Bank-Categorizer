"""
ml_categorizer.py — assign every transaction a category and sub-category
with free, local machine-learning models. No keyword lists.

Pipeline for each distinct merchant (e.g. "EDEKA 5510" and "EDEKA 5484"
both become the merchant key "edeka"):

  1. Memory     — a merchant you corrected in the UI, or one the language
                  model already labelled, is reused instantly.
  2. Similarity — a merchant whose name embedding is very close to one in
                  memory inherits its label.
  3. Local LLM  — a small instruction-tuned model (Qwen2.5 3B by default)
                  reads the statement line, recognizes the merchant from
                  its own knowledge (Edeka = supermarket, Flix = coach
                  company, Lime = e-scooters) and picks the best
                  "Category > Sub-category" from taxonomy.json. Its answer
                  is snapped to a real taxonomy entry and saved to memory.
  4. Zero-shot  — if the LLM is switched off or unavailable, a multilingual
                  sentence-embedding model compares the merchant name with
                  each sub-category description and picks the closest.

Money coming in (negative amounts) is always placed under
"Payments & Credits".

Everything runs on this machine. Models are downloaded once from Hugging
Face into ~/.cache/huggingface and then work offline.

Settings (environment variables):
  CATEGORIZER_LLM=off              skip step 3 (fast, far less accurate)
  CATEGORIZER_LLM_MODEL=<hf id>    default Qwen/Qwen2.5-3B-Instruct
                                   (Qwen/Qwen2.5-1.5B-Instruct is lighter)
  CATEGORIZER_EMBED_MODEL=<hf id>  default paraphrase-multilingual-MiniLM-L12-v2
"""

import json
import os
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TAXONOMY_PATH = ROOT / "taxonomy.json"
MEMORY_PATH = ROOT / "data" / "merchant_memory.json"

EMBED_MODEL = os.environ.get(
    "CATEGORIZER_EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
LLM_MODEL = os.environ.get("CATEGORIZER_LLM_MODEL", "Qwen/Qwen2.5-3B-Instruct")
LLM_ENABLED = os.environ.get("CATEGORIZER_LLM", "on").lower() not in {"off", "0", "false", "no"}

CREDIT_CATEGORY = "Payments & Credits"
FALLBACK = ("Other", "Uncategorized")

SIMILAR_THRESHOLD = 0.92    # cosine similarity to reuse a remembered merchant
ZERO_SHOT_THRESHOLD = 0.25  # below this the embedding guess is "Other > Uncategorized"
LLM_BATCH = 8

# Legal-form noise that says nothing about the merchant.
NOISE = {"gmbh", "ag", "se", "kg", "ug", "ohg", "ltd", "inc", "llc", "sa", "bv", "co", "zw"}


def merchant_key(description):
    """Normalize a raw description into a stable merchant key.

    'EDEKA 5510' -> 'edeka', 'LIME*FAHRT 3RPI' -> 'lime fahrt',
    'REWE Markt GmbH-Zw' -> 'rewe markt'.
    """
    text = re.sub(r"[^\w&+]+", " ", description.lower())
    tokens = [t for t in text.split() if not any(c.isdigit() for c in t)]
    tokens = [t for t in tokens if t not in NOISE and len(t) > 1]
    return " ".join(tokens[:4]) or description.lower().strip()


class Categorizer:
    def __init__(self):
        self.taxonomy = json.loads(TAXONOMY_PATH.read_text(encoding="utf-8"))
        self.labels = [
            (cat["name"], sub["name"], sub.get("description", ""))
            for cat in self.taxonomy["categories"]
            for sub in cat["subcategories"]
        ]
        self.valid = {(c, s) for c, s, _ in self.labels}
        self.credit_idx = [i for i, (c, _, _) in enumerate(self.labels) if c == CREDIT_CATEGORY]
        self.debit_idx = [i for i, (c, _, _) in enumerate(self.labels) if c != CREDIT_CATEGORY]
        self.memory = self._load_memory()

        self._embedder = None
        self._label_vecs = None       # "Sub: description" — for zero-shot on merchant names
        self._label_name_vecs = None  # "Category > Sub"   — for snapping LLM answers
        self._llm = None
        self._tokenizer = None
        self._lock = threading.Lock()      # one inference at a time
        self._mem_lock = threading.Lock()
        self._embed_ready = threading.Event()
        self._llm_done = threading.Event()  # set when the LLM loaded OR failed
        self.status = {
            "embedder": "not loaded",
            "llm": "loading" if LLM_ENABLED else "off",
            "llm_model": LLM_MODEL if LLM_ENABLED else None,
            "error": None,
        }

    # ------------------------------------------------------------------ setup
    def warm_up(self):
        """Load the models in a background thread so the first upload is fast."""
        threading.Thread(target=self._load_models, daemon=True).start()

    def _load_models(self):
        try:
            self.status["embedder"] = "loading"
            from sentence_transformers import SentenceTransformer

            self._embedder = SentenceTransformer(EMBED_MODEL, device="cpu")
            self._label_vecs = self._embed([f"{s}: {d}" for _, s, d in self.labels])
            self._label_name_vecs = self._embed([f"{c} > {s}" for c, s, _ in self.labels])
            self.status["embedder"] = "ready"
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI
            self.status["embedder"] = "failed"
            self.status["error"] = f"Embedding model failed to load: {exc}"
        finally:
            self._embed_ready.set()

        if not LLM_ENABLED:
            self._llm_done.set()
            return
        try:
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer

            device = "mps" if torch.backends.mps.is_available() else "cpu"
            dtype = torch.float16 if device == "mps" else torch.float32
            self._tokenizer = AutoTokenizer.from_pretrained(LLM_MODEL)
            self._tokenizer.padding_side = "left"
            self._llm = AutoModelForCausalLM.from_pretrained(LLM_MODEL, dtype=dtype).to(device)
            self._llm.eval()
            self.status["llm"] = f"ready ({device})"
        except Exception as exc:  # noqa: BLE001
            self._llm = None
            self.status["llm"] = "failed"
            self.status["error"] = f"Language model failed to load, using embeddings only: {exc}"
        finally:
            self._llm_done.set()

    # ----------------------------------------------------------------- memory
    def _load_memory(self):
        try:
            return json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save_memory(self):
        MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = MEMORY_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.memory, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(MEMORY_PATH)

    def remember(self, key, category, subcategory, source, example="", note=""):
        if (category, subcategory) not in self.valid:
            raise ValueError(f"Unknown category {category} > {subcategory}")
        with self._mem_lock:
            self.memory[key] = {
                "category": category,
                "subcategory": subcategory,
                "source": source,
                "example": example or self.memory.get(key, {}).get("example", key),
                "note": note,
            }
            self._save_memory()

    def _recall(self, key):
        entry = self.memory.get(key)
        if entry and (entry["category"], entry["subcategory"]) in self.valid:
            return entry
        return None

    # ------------------------------------------------------------- embedding
    def _embed(self, texts):
        return self._embedder.encode(
            texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False
        )

    def _similar_in_memory(self, keys):
        """For each key, the best-matching remembered merchant if it is close enough."""
        known = [k for k in self.memory if self._recall(k)]
        if not known or not keys:
            return {}
        sims = self._embed(keys) @ self._embed(known).T
        found = {}
        for i, key in enumerate(keys):
            j = int(sims[i].argmax())
            if sims[i, j] >= SIMILAR_THRESHOLD:
                found[key] = known[j]
        return found

    def _zero_shot(self, texts, allowed):
        """Closest sub-category description for each text, restricted to `allowed` indices."""
        sims = self._embed(texts) @ self._label_vecs.T
        results = []
        for row in sims:
            best = max(allowed, key=lambda i: row[i])
            if row[best] < ZERO_SHOT_THRESHOLD and len(allowed) > 2:
                results.append(FALLBACK)
            else:
                results.append(self.labels[best][:2])
        return results

    # -------------------------------------------------------------------- LLM
    def _llm_pick(self, merchants):
        """Ask the local LLM for 'Category > Sub-category' per (description, location).

        Returns the raw answers; _snap() maps them onto the taxonomy.
        """
        import torch

        menu = "\n".join(
            f"- {self.labels[i][0]} > {self.labels[i][1]}: {self.labels[i][2]}" for i in self.debit_idx
        )
        prompts = []
        for desc, loc in merchants:
            question = (
                f"Categories:\n{menu}\n\n"
                f'A German credit-card statement line reads: "{desc}"'
                + (f" (location: {loc})" if loc else "") + ".\n"
                "Identify the merchant using your knowledge of brands and companies, then "
                "answer with the single best category exactly as written above, in the form "
                "'Category > Subcategory'. Answer only the category."
            )
            prompts.append(self._tokenizer.apply_chat_template(
                [{"role": "user", "content": question}], tokenize=False, add_generation_prompt=True))

        inputs = self._tokenizer(prompts, return_tensors="pt", padding=True).to(self._llm.device)
        with torch.no_grad():
            out = self._llm.generate(**inputs, max_new_tokens=16, do_sample=False,
                                     pad_token_id=self._tokenizer.eos_token_id)
        answers = self._tokenizer.batch_decode(out[:, inputs["input_ids"].shape[1]:],
                                               skip_special_tokens=True)
        return [(a.strip().splitlines() or [""])[0].strip(" .'\"`") for a in answers]

    def _snap(self, answer):
        """Map a free-text LLM answer such as 'Dining Out > Chinese' onto a real label."""
        parts = [p.strip().lower() for p in answer.split(">")]
        if not answer.strip():
            return None
        # Exact sub-category name somewhere in the answer, preferring the stated category.
        matches = [i for i in self.debit_idx if self.labels[i][1].lower() in parts]
        if matches:
            same_cat = [i for i in matches if self.labels[i][0].lower() == parts[0]]
            return self.labels[(same_cat or matches)[0]][:2]
        # A word of a sub-category name, e.g. 'Späti' -> 'Kiosk & Späti'.
        for part in parts[1:]:
            words = [i for i in self.debit_idx if len(part) >= 4
                     and part in re.split(r"\s*&\s*|\s+", self.labels[i][1].lower())]
            if len(words) == 1:
                return self.labels[words[0]][:2]
        # Otherwise the closest "Category > Sub" by meaning.
        sims = self._embed([answer])[0] @ self._label_name_vecs.T
        best = max(self.debit_idx, key=lambda i: sims[i])
        return self.labels[best][:2] if sims[best] >= 0.4 else None

    # ------------------------------------------------------------------ main
    def categorize(self, transactions):
        """Add 'merchant', 'category', 'subcategory', 'source', 'note' to each transaction."""
        self._embed_ready.wait()
        if self._embedder is None:
            raise RuntimeError(self.status["error"] or "Embedding model unavailable")
        if LLM_ENABLED:
            self._llm_done.wait()

        for tx in transactions:
            tx["merchant"] = merchant_key(tx["description"])
            tx["note"] = ""

        with self._lock:
            credits = [tx for tx in transactions if tx["amount"] < 0]
            if credits:
                guesses = self._zero_shot([tx["description"] for tx in credits], self.credit_idx)
                for tx, (c, s) in zip(credits, guesses):
                    tx.update(category=c, subcategory=s, source="credit")

            spends = [tx for tx in transactions if tx["amount"] >= 0]
            by_key = {}
            for tx in spends:
                by_key.setdefault(tx["merchant"], tx)

            decided = {}  # key -> (category, subcategory, source, note)
            for key in by_key:
                entry = self._recall(key)
                if entry:
                    decided[key] = (entry["category"], entry["subcategory"],
                                    "you" if entry["source"] == "user" else "memory",
                                    entry.get("note", ""))

            unknown = [k for k in by_key if k not in decided]
            for key, match in self._similar_in_memory(unknown).items():
                entry = self._recall(match)
                decided[key] = (entry["category"], entry["subcategory"], "similar",
                                f"like “{entry.get('example', match)}”")

            unknown = [k for k in by_key if k not in decided]
            if unknown and self._llm is not None:
                for start in range(0, len(unknown), LLM_BATCH):
                    batch = unknown[start:start + LLM_BATCH]
                    answers = self._llm_pick(
                        [(by_key[k]["description"], by_key[k].get("location", "")) for k in batch])
                    for key, answer in zip(batch, answers):
                        label = self._snap(answer)
                        if label:
                            decided[key] = (*label, "llm", answer)
                            self.remember(key, *label, source="llm",
                                          example=by_key[key]["description"], note=answer)

            unknown = [k for k in by_key if k not in decided]
            if unknown:
                guesses = self._zero_shot(unknown, self.debit_idx)
                for key, (c, s) in zip(unknown, guesses):
                    decided[key] = (c, s, "embedding", "")

            for tx in spends:
                c, s, src, note = decided[tx["merchant"]]
                tx.update(category=c, subcategory=s, source=src, note=note)
        return transactions

    def correct(self, merchant, category, subcategory, example=""):
        """A user correction: always wins over model guesses from now on."""
        self.remember(merchant, category, subcategory, source="user", example=example,
                      note="set by you")

    def taxonomy_tree(self):
        return [
            {"name": cat["name"], "subcategories": [s["name"] for s in cat["subcategories"]]}
            for cat in self.taxonomy["categories"]
        ]


_instance = None
_instance_lock = threading.Lock()


def get_categorizer():
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = Categorizer()
            _instance.warm_up()
    return _instance
