"""One-model router: bge-small question encoder and the file features fused in one network.

    question text "[pdf] ..." -> bge-small (fine-tuned) -> CLS ─┐
    file features (featurize.columns(2)) -> log + scale -> MLP ─┴-> MLP -> p_sandbox
                                                                   └-> aux heads: category, operation, scope

One artifact, one forward pass at runtime; the aux heads only shape training. File features enter the
network after the encoder, so the model can learn interactions ("how many rows" x 30,000 rows) that a
question-only model cannot see.

Evaluation (all split by file group, so a file is never in train and test):
    cv          5-fold GroupKFold, variants fused and q_only (same network, no file features)
    paraphrase  rewordings of held-out questions (data/paraphrases/test.jsonl): how often the route flips
    loso        leave one real source out (its files dropped from training too), tested on that source
Threshold: 1/3, and t* = the highest threshold with OOF wrong-direct <= 2% over all rows.

    python train_fused.py --data data/combined_v5/dataset_consistent.jsonl --out models/combined_v5
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.model_selection import GroupKFold

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(ROUTER))
from featurize import columns  # noqa: E402

BASE = "BAAI/bge-small-en-v1.5"
MIN_PER_CATEGORY = 8
WRONG_DIRECT_TARGET = 0.02
GENERATED = {"SynthSandbox", "SynthDirect", "SynthSheets", "SynthSwap",
             "SlidesBench", "SynthSlides", "DocxBench", "SynthDocx", "SynthScope", "ScopeTest",
             "NewStyle", "NewStyle2", "NewStyle3"}   # no AO-v2 run evidence (NewStyle*: look-alike questions on files the 997 never use)
CASE_FILES = {"cases.json": "doc_qna_174", "cases_pdfbench_small.json": None, "cases_synthdoc.json": "SynthDocBench",
              "cases_synth_sandbox.json": "SynthSandbox", "cases_synth_direct.json": "SynthDirect",
              "cases_synth_sheets.json": "SynthSheets", "cases_synth_swap.json": "SynthSwap",
              "cases_slides_bench.json": "SlidesBench", "cases_synth_slides.json": "SynthSlides",
              "cases_docx_bench.json": "DocxBench", "cases_synth_docx.json": "SynthDocx",
              "cases_synth_scope.json": "SynthScope", "cases_scope_test.json": "ScopeTest"}
OPS = ["lookup", "few_values_arithmetic", "aggregate_many", "count_many", "distinct_values", "summarise_explain",
       "produce_or_modify_file", "other"]
SCOPES = ["single_location", "few_pages", "whole_document"]
DEVICE = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")


# ---------------------------------------------------------------- data

def jl(p: Path) -> list:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def sources() -> dict:
    out = {}
    for f, name in CASE_FILES.items():
        p = DOC_QNA / f
        if p.exists():
            for c in json.loads(p.read_text(encoding="utf-8")):
                out[c["id"]] = name or (c.get("source") or {}).get("dataset") or "pdfbench"
    return out


def prefix(text_input: str) -> str:
    return text_input.split("] ", 1)[0] + "] " if text_input.startswith("[") else ""


def _num(v: float) -> str:
    v = float(v)
    if v >= 1e6:
        return f"{v / 1e6:.1f} million"
    if v >= 1e4:
        return f"{v / 1e3:.0f} thousand"
    return f"{v:.0f}" if v >= 10 or v == int(v) else f"{v:.1f}"


def feat_text(r: dict) -> str:
    """The same file statistics the file branch gets, written as words (variant text_feats: no file branch)."""
    g = lambda k: r.get(f"f_{k}")  # noqa: E731
    out = []
    if (g("n_files") or 0) > 1:
        out.append(f"{_num(g('n_files'))} files")
    if g("pdf_pages_max"):
        out.append(f"{_num(g('pdf_pages_max'))} pages")
        if g("pdf_text_layer_min") == 0:
            out.append("no text layer")
        if g("pdf_image_page_ratio_max") is not None:
            out.append(f"images on {100 * float(g('pdf_image_page_ratio_max')):.0f}% of pages")
        if g("pdf_encrypted_any"):
            out.append("encrypted")
        if g("pdf_form_any"):
            out.append("form")
    if g("slides_total"):
        out.append(f"{_num(g('slides_total'))} slides")
    if g("doc_paragraphs_total"):
        out.append(f"{_num(g('doc_paragraphs_total'))} paragraphs")
    if g("doc_tables_total"):
        out.append(f"{_num(g('doc_tables_total'))} tables")
    if g("sheet_rows_max"):
        out.append(f"{_num(g('sheet_rows_max'))} rows")
    if g("image_megapixels_max"):
        out.append(f"image {_num(g('image_megapixels_max'))} megapixels")
    if g("est_text_chars_total"):
        out.append(f"{_num(g('est_text_chars_total'))} characters")
    if g("size_mb_total") is not None:
        out.append(f"{_num(g('size_mb_total'))} MB")
    return ", ".join(out)


class Scaler:
    """value -> [sign*log1p(|v|) standardised, missing flag]; missing -> 0."""

    def __init__(self, cols):
        self.cols, self.mu, self.sd = list(cols), None, None

    def _raw(self, rows):
        V = np.array([[np.nan if r.get(f"f_{c}") is None else float(r[f"f_{c}"]) for c in self.cols] for r in rows])
        return np.sign(V) * np.log1p(np.abs(V))

    def fit(self, rows):
        import warnings
        warnings.filterwarnings("ignore", category=RuntimeWarning)  # all-missing columns -> mu 0, sd 1
        L = self._raw(rows)
        self.mu = np.nan_to_num(np.nanmean(L, 0)).tolist()
        self.sd = np.nan_to_num(np.nanstd(L, 0), nan=1.0).tolist()
        self.sd = [s if s > 1e-6 else 1.0 for s in self.sd]
        return self

    def transform(self, rows) -> np.ndarray:
        L = self._raw(rows)
        miss = np.isnan(L)
        Z = np.where(miss, 0.0, (L - np.array(self.mu)) / np.array(self.sd))
        return np.hstack([Z, miss.astype(float)]).astype(np.float32)

    def to_json(self):
        return {"cols": self.cols, "mu": self.mu, "sd": self.sd}

    @classmethod
    def from_json(cls, d):
        s = cls(d["cols"])
        s.mu, s.sd = d["mu"], d["sd"]
        return s


# ---------------------------------------------------------------- model

def _static_files(base: str):
    """"static:<hf repo>[@dims]" -> (repo, dims, weights path, tokenizer.json path). Model2Vec and
    sentence-transformers static models both ship one 2-D token table and a tokenizer.json."""
    from huggingface_hub import HfApi, hf_hub_download
    spec = base.split(":", 1)[1]
    repo, dims = (spec.split("@") + [None])[:2]
    files = [s.rfilename for s in HfApi().model_info(repo).siblings]
    w = next(f for f in ("model.safetensors", "0_StaticEmbedding/model.safetensors") if f in files)
    t = next(f for f in ("tokenizer.json", "0_StaticEmbedding/tokenizer.json") if f in files)
    return repo, int(dims) if dims else None, hf_hub_download(repo, w), hf_hub_download(repo, t)


def load_tokenizer(base: str):
    from transformers import AutoTokenizer, PreTrainedTokenizerFast
    if not base.startswith("static:"):
        return AutoTokenizer.from_pretrained(base)
    tok = PreTrainedTokenizerFast(tokenizer_file=_static_files(base)[3])
    if tok.pad_token is None:  # padding is masked out of the mean anyway
        tok.pad_token = tok.unk_token or tok.convert_ids_to_tokens(0)
    return tok


class StaticEncoder(nn.Module):
    """A static embedding model: one trainable vector per token, mean-pooled over the question. No layers."""

    def __init__(self, base: str):
        super().__init__()
        from types import SimpleNamespace
        from safetensors.torch import load_file
        _, dims, wpath, _ = _static_files(base)
        w = next(v for v in load_file(wpath).values() if v.dim() == 2).float()
        w = w[:, :dims] if dims else w
        self.emb = nn.Embedding.from_pretrained(w.contiguous(), freeze=False)
        self.config = SimpleNamespace(hidden_size=w.shape[1])

    def forward(self, input_ids, attention_mask):
        m = attention_mask.unsqueeze(-1).to(self.emb.weight.dtype)
        return (self.emb(input_ids) * m).sum(1) / m.sum(1).clamp(min=1)


class Router(nn.Module):
    def __init__(self, n_feat: int, n_cat: int, use_feats: bool = True, base: str = BASE):
        super().__init__()
        from transformers import AutoModel
        self.static = base.startswith("static:")
        self.enc = StaticEncoder(base) if self.static else AutoModel.from_pretrained(base)
        h = self.enc.config.hidden_size
        self.use_feats = use_feats
        self.feat = nn.Sequential(nn.Linear(n_feat, 64), nn.GELU(), nn.Linear(64, 64), nn.GELU())
        self.mix = nn.Sequential(nn.Dropout(0.1), nn.Linear(h + (64 if use_feats else 0), 256), nn.GELU(), nn.Dropout(0.1))
        self.route = nn.Linear(256, 1)
        self.cat, self.op, self.scope = nn.Linear(256, n_cat), nn.Linear(256, len(OPS)), nn.Linear(256, len(SCOPES))

    def forward(self, ids, mask, feats):
        cls = self.enc(ids, mask) if self.static else self.enc(input_ids=ids, attention_mask=mask).last_hidden_state[:, 0]
        z = torch.cat([cls, self.feat(feats)], -1) if self.use_feats else cls
        z = self.mix(z)
        return self.route(z).squeeze(-1), self.cat(z), self.op(z), self.scope(z)


class Fitted:
    def __init__(self, net, tok, scaler, cats, max_len, text_prefix: str = ""):
        self.net, self.tok, self.scaler, self.cats, self.max_len = net, tok, scaler, cats, max_len
        self.text_prefix = text_prefix

    @torch.no_grad()
    def predict(self, texts: list, rows: list, bs: int = 128) -> np.ndarray:
        self.net.eval()
        X = self.scaler.transform(rows)
        out = []
        for i in range(0, len(texts), bs):
            t = self.tok([self.text_prefix + x for x in texts[i:i + bs]], padding=True, truncation=True,
                         max_length=self.max_len, return_tensors="pt")
            logit = self.net(t["input_ids"].to(DEVICE), t["attention_mask"].to(DEVICE), torch.from_numpy(X[i:i + bs]).to(DEVICE))[0]
            out.append(torch.sigmoid(logit).float().cpu().numpy())
        return np.concatenate(out) if out else np.zeros(0)

    def save(self, path: Path, meta: dict) -> None:
        path.mkdir(parents=True, exist_ok=True)
        if self.net.static:
            (path / "encoder").mkdir(parents=True, exist_ok=True)
            from safetensors.torch import save_file
            save_file({"embeddings": self.net.enc.emb.weight.detach().cpu().contiguous()}, str(path / "encoder" / "static.safetensors"))
        else:
            self.net.enc.save_pretrained(str(path / "encoder"))
        self.tok.save_pretrained(str(path / "encoder"))
        heads = {k: v for k, v in self.net.state_dict().items() if not k.startswith("enc.")}
        torch.save(heads, path / "heads.pt")
        (path / "router.json").write_text(json.dumps({**meta, "scaler": self.scaler.to_json(), "categories": self.cats,
                                                      "ops": OPS, "scopes": SCOPES, "max_len": self.max_len,
                                                      "use_feats": self.net.use_feats}, indent=1), encoding="utf-8")


def fit(rows: list, texts: list, cats: list, a, use_feats: bool, seed: int = 0) -> Fitted:
    """rows[i] gives labels and file features for texts[i] (paraphrases repeat their original's row)."""
    from transformers import AutoTokenizer
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    base, pre = getattr(a, "base", BASE), getattr(a, "text_prefix", "")
    tok = load_tokenizer(base)
    scaler = Scaler(columns(2)).fit(rows)
    X = scaler.transform(rows)
    y = np.array([r["route"] == "sandbox" for r in rows], dtype=np.float32)
    yc = np.array([cats.index(r["target"]) for r in rows])
    yo = np.array([OPS.index(r.get("need_operation")) if r.get("need_operation") in OPS else -100 for r in rows])
    ys = np.array([SCOPES.index(r.get("need_scope")) if r.get("need_scope") in SCOPES else -100 for r in rows])
    net = Router(X.shape[1], len(cats), use_feats, base=base).to(DEVICE)
    k = getattr(a, "train_layers", 0)
    if k and not net.static:   # train only the top k encoder layers; embeddings and lower layers frozen
        import re as _re
        ids = [int(m.group(1)) for n, _ in net.enc.named_parameters() for m in [_re.search(r"\.layer\.(\d+)\.", n)] if m]
        n_layers = max(ids) + 1
        for n, prm in net.enc.named_parameters():
            m = _re.search(r"\.layer\.(\d+)\.", n)
            prm.requires_grad = bool(m and int(m.group(1)) >= n_layers - k) or n.startswith("pooler.")
    enc_p = [p for n, p in net.named_parameters() if n.startswith("enc.") and p.requires_grad]
    head_p = [p for n, p in net.named_parameters() if not n.startswith("enc.")]
    opt = torch.optim.AdamW([{"params": enc_p, "lr": a.lr}, {"params": head_p, "lr": a.head_lr}], weight_decay=0.01)
    steps = a.epochs * math.ceil(len(texts) / a.batch)
    warm = max(1, int(0.06 * steps))
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min((s + 1) / warm, max(0.0, (steps - s) / max(1, steps - warm))))
    order = np.arange(len(texts))
    net.train()
    for _ in range(a.epochs):
        np.random.shuffle(order)
        for i in range(0, len(order), a.batch):
            b = order[i:i + a.batch]
            t = tok([pre + texts[j] for j in b], padding=True, truncation=True, max_length=a.max_len, return_tensors="pt")
            lr_, lc, lo, ls = net(t["input_ids"].to(DEVICE), t["attention_mask"].to(DEVICE), torch.from_numpy(X[b]).to(DEVICE))
            loss = F.binary_cross_entropy_with_logits(lr_, torch.from_numpy(y[b]).to(DEVICE))
            loss = loss + a.aux_weight * 0.5 * F.cross_entropy(lc, torch.from_numpy(yc[b]).to(DEVICE))
            for logits, tgt in ((lo, yo[b]), (ls, ys[b])):
                if (tgt >= 0).any():
                    loss = loss + a.aux_weight * 0.2 * F.cross_entropy(logits, torch.from_numpy(tgt).to(DEVICE), ignore_index=-100)
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            opt.step()
            sched.step()
    return Fitted(net, tok, scaler, cats, a.max_len, pre)


# ---------------------------------------------------------------- metrics

def metrics(y: np.ndarray, p: np.ndarray, thr: float) -> dict:
    s = p > thr
    y = y.astype(bool)
    return {"n": int(len(y)), "sandbox": int(y.sum()),
            "route_accuracy": round(float(np.mean(s == y)), 4) if len(y) else None,
            "direct_rate": round(float(np.mean(~s)), 4) if len(y) else None,
            "wrong_direct_rate": round(float(np.mean(~s & y)), 4) if len(y) else None,
            "wasted_sandbox_rate": round(float(np.mean(s & ~y)), 4) if len(y) else None,
            "sandbox_caught": f"{int((s & y).sum())}/{int(y.sum())}",
            "direct_kept": f"{int((~s & ~y).sum())}/{int((~y).sum())}"}


def pick_threshold(y: np.ndarray, p: np.ndarray) -> float:
    best = 1 / 3
    for t in np.round(np.arange(0.05, 0.951, 0.01), 2):
        if np.mean((p <= t) & (y == 1)) <= WRONG_DIRECT_TARGET:
            best = float(t)
    return best


def table(title: str, res: dict) -> None:
    print(f"\n{title}")
    print(f"  {'':24} {'n':>5} {'acc':>7} {'direct':>7} {'wrong dir':>9} {'wasted':>7} {'sbx caught':>11} {'dir kept':>10}")
    for k, m in res.items():
        if m["n"]:
            print(f"  {k:24} {m['n']:>5} {m['route_accuracy']:>7.1%} {m['direct_rate']:>7.1%} {m['wrong_direct_rate']:>9.1%} "
                  f"{m['wasted_sandbox_rate']:>7.1%} {m['sandbox_caught']:>11} {m['direct_kept']:>10}")


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--paraphrases", type=Path, default=ROUTER / "data/paraphrases")
    ap.add_argument("--gate", type=Path, default=None)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--epochs", type=int, default=4)
    ap.add_argument("--aux-weight", type=float, default=1.0,
                    help="multiplies the category, operation and scope losses (default 1 = as trained); 0 = route loss only")
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=3e-5)
    ap.add_argument("--head-lr", type=float, default=1e-3)
    ap.add_argument("--max-len", type=int, default=128)
    ap.add_argument("--threshold", type=float, default=None,
                    help="threshold to ship and to score rewordings/LOSO at (default: tuned t*)")
    ap.add_argument("--no-loso", action="store_true")
    ap.add_argument("--base", default=BASE, help="text encoder (Hugging Face id)")
    ap.add_argument("--text-prefix", default="", help='prepended to every text input, e.g. "query: " for E5 encoders')
    ap.add_argument("--variants", default="fused,q_only", help="cross-validated variants (fused = with the file branch)")
    ap.add_argument("--extra-eval", type=Path, default=None,
                    help="rows never trained on (e.g. ScopeTest): the final model's p_sandbox -> extra_predictions.jsonl")
    ap.add_argument("--limit", type=int, default=0, help="smoke test on the first N rows")
    ap.add_argument("--train-layers", type=int, default=0,
                    help="train only the top N encoder layers (embeddings and lower layers frozen); 0 = all layers")
    ap.add_argument("--loso-only", action="store_true", help="only leave-one-source-out, for the --ship design (no CV, no final model)")
    ap.add_argument("--final-only", action="store_true", help="train and save only the final model (no cross-validation, no LOSO)")
    ap.add_argument("--ship", default="fused", choices=("fused", "q_only", "text_feats"), help="design of the final model")
    ap.add_argument("--cv-only", action="store_true", help="cross-validation and rewordings only: no LOSO, no final model")
    ap.add_argument("--holdout-ids", type=Path, default=None,
                    help="ids never trained on (one per line): these rows, every row on their files and their rewordings are "
                         "left out; one --ship model is trained on the rest and scores them -> holdout_predictions.jsonl "
                         "(no CV, no LOSO, no final model)")
    a = ap.parse_args()
    t0 = time.time()

    rows = [r for r in jl(a.data) if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]
    if a.limit:
        rows = random.Random(0).sample(rows, min(a.limit, len(rows)))
    src = sources()
    for r in rows:
        r["source"] = src.get(r["id"], r.get("source") or "unknown")
        r["real"] = r["source"] not in GENERATED
    counts = Counter(r["category"] for r in rows)
    for r in rows:
        r["target"] = r["category"] if counts[r["category"]] >= MIN_PER_CATEGORY else f"other_{r['route']}"
    cats = sorted({r["target"] for r in rows})
    y = np.array([r["route"] == "sandbox" for r in rows])
    groups = np.array([r["group"] for r in rows], dtype=object)
    real = np.array([r["real"] for r in rows])
    by_id = {r["id"]: i for i, r in enumerate(rows)}
    para_tr, para_te = defaultdict(list), defaultdict(list)
    for p in jl(a.paraphrases / "train.jsonl"):
        if p["id"] in by_id:
            para_tr[by_id[p["id"]]].append(p["question"])
    for p in jl(a.paraphrases / "test.jsonl"):
        if p["id"] in by_id:
            para_te[by_id[p["id"]]].append(p["question"])
    texts = [r["text_input"] for r in rows]
    # variant text_feats: the file statistics as words in front of the question, no file branch
    pre_tf = [prefix(t) + "(" + feat_text(r) + ") " for t, r in zip(texts, rows)]
    texts_tf = [pf + t[len(prefix(t)):] for pf, t in zip(pre_tf, texts)]
    print(f"{len(rows)} rows ({int(real.sum())} real, {int((~real).sum())} generated), {len(set(groups))} file groups, "
          f"{len(cats)} categories, {int(y.sum())} sandbox; paraphrases: {sum(map(len, para_tr.values()))} train, "
          f"{sum(map(len, para_te.values()))} test; device {DEVICE}", flush=True)

    def tx_of(v):
        return (texts_tf, lambda i: pre_tf[i]) if v == "text_feats" else (texts, lambda i: prefix(texts[i]))

    def train_on(idx, use_feats, v="fused"):
        tx, pf = tx_of(v)
        tr_rows, tr_texts = [], []
        for i in idx:
            tr_rows.append(rows[i])
            tr_texts.append(tx[i])
            for q in para_tr.get(i, []):
                tr_rows.append(rows[i])
                tr_texts.append(pf(i) + q)
        return fit(tr_rows, tr_texts, cats, a, use_feats)

    # ---- held-out set: train once without these rows (and their files), score them
    if a.holdout_ids:
        keep = {l.strip() for l in a.holdout_ids.read_text().splitlines() if l.strip()}
        te = np.array([i for i, r in enumerate(rows) if r["id"] in keep])
        held = set(groups[te])
        tr = np.array([i for i in range(len(rows)) if rows[i]["id"] not in keep and groups[i] not in held])
        t_ho = a.threshold if a.threshold is not None else 1 / 3
        print(f"held out {len(te)} rows on {len(held)} file groups; training on {len(tr)} rows "
              f"({len(rows) - len(te) - len(tr)} other rows on those files dropped)", flush=True)
        m = train_on(tr, use_feats=(a.ship == "fused"), v=a.ship)
        tx, pf = tx_of(a.ship)
        p = np.asarray(m.predict([tx[i] for i in te], [rows[i] for i in te]))
        a.out.mkdir(parents=True, exist_ok=True)
        with (a.out / "holdout_predictions.jsonl").open("w", encoding="utf-8") as fh:
            for i, pi in zip(te, p):
                fh.write(json.dumps({"id": rows[i]["id"], "question": rows[i]["question"], "route": rows[i]["route"],
                                     "source": rows[i]["source"], "p_sandbox": round(float(pi), 4)}, ensure_ascii=False) + "\n")
        rep = {"data": str(a.data), "n_train": int(len(tr)), "n_holdout": int(len(te)), "threshold": t_ho,
               "holdout": metrics(y[te], p, t_ho),
               "by_source": {s: metrics(y[te][idx], p[idx], t_ho) for s in sorted({rows[i]["source"] for i in te})
                             for idx in [np.array([rows[i]["source"] == s for i in te])]}}
        pairs = [(i, q) for i in te for q in para_te.get(i, [])]
        if pairs:
            pr = np.asarray(m.predict([pf(i) + q for i, q in pairs], [rows[i] for i, _ in pairs]))
            po = dict(zip(te.tolist(), p))
            rep["rewording_flips"] = f"{int(sum((x > t_ho) != (po[i] > t_ho) for (i, _), x in zip(pairs, pr)))}/{len(pairs)}"
        if a.extra_eval:
            ex = [r for r in jl(a.extra_eval) if r.get("route") in ("direct", "sandbox")]
            ex_txt = [(prefix(r["text_input"]) + "(" + feat_text(r) + ") " + r["text_input"][len(prefix(r["text_input"])):])
                      if a.ship == "text_feats" else r["text_input"] for r in ex]
            pe = np.asarray(m.predict(ex_txt, ex)) if ex else np.array([])
            with (a.out / "extra_predictions.jsonl").open("w", encoding="utf-8") as fh:
                for r, x in zip(ex, pe):
                    fh.write(json.dumps({"id": r["id"], "route": r["route"], "p_sandbox": round(float(x), 4)}) + "\n")
            rep["extra_eval"] = metrics(np.array([r["route"] == "sandbox" for r in ex]), pe, t_ho) if ex else None
        rep["train_seconds"] = round(time.time() - t0)
        (a.out / "holdout_metrics.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(json.dumps(rep, indent=1), flush=True)
        return

    # ---- cross-validation
    variants = a.variants.split(",")
    P = {v: np.zeros(len(rows)) for v in variants}
    PP = {v: {} for v in variants}  # (row, k) -> p for test paraphrases
    for fold, (tr, te) in (enumerate(GroupKFold(min(a.folds, len(set(groups)))).split(np.arange(len(rows)), groups=groups), 1)
                           if not (a.final_only or a.loso_only) else []):
        t1 = time.time()
        for v in variants:
            tx, pf = tx_of(v)
            m = train_on(tr, use_feats=(v == "fused"), v=v)
            P[v][te] = m.predict([tx[i] for i in te], [rows[i] for i in te])
            pi = [(i, k, q) for i in te for k, q in enumerate(para_te.get(i, []))]
            if pi:
                pp = m.predict([pf(i) + q for i, _, q in pi], [rows[i] for i, _, _ in pi])
                PP[v].update({(i, k): float(p) for (i, k, _), p in zip(pi, pp)})
            del m
            if DEVICE == "mps":
                torch.mps.empty_cache()
        print(f"  fold {fold}: {len(te)} test rows, {time.time() - t1:.0f}s", flush=True)

    if a.gate:
        from train import load_gate
        decide = load_gate(a.gate)
        P["gate"] = np.array([decide(r) for r in rows])

    if a.final_only or a.loso_only:
        t_star = a.threshold if a.threshold is not None else 1 / 3
    else:
        t_star = pick_threshold(y.astype(int), P["fused" if "fused" in P else variants[0]])
    t_ship = a.threshold if a.threshold is not None else t_star
    report = {"threshold_default": 1 / 3, "threshold_tuned": t_star, "threshold_shipped": t_ship,
              "cv": {}, "paraphrase": {}, "loso": {}}
    gen_direct = np.array([(not r["real"]) and r["route"] == "direct" for r in rows])
    for thr_name, thr in (("t=1/3", 1 / 3), (f"t*={t_star:.2f}", t_star)):
        res = {}
        for v in P:
            th = 0.5 if v == "gate" else thr
            res[f"{v} | all"] = metrics(y, P[v], th)
            res[f"{v} | real"] = metrics(y[real], P[v][real], th)
            res[f"{v} | generated"] = metrics(y[~real], P[v][~real], th)
            res[f"{v} | gen. direct (leak)"] = metrics(y[gen_direct], P[v][gen_direct], th)
        report["cv"][thr_name] = res
        table(f"CROSS-VALIDATION ({thr_name})", res)

    # ---- paraphrase robustness
    for v in variants:
        res = {}
        for name, sel in (("real", lambda i: rows[i]["real"]), ("generated", lambda i: not rows[i]["real"]),
                          ("real sandbox", lambda i: rows[i]["real"] and y[i])):
            keys = [k for k in PP[v] if sel(k[0])]
            if not keys:
                continue
            po = np.array([P[v][i] for i, _ in keys]) > t_ship
            pp = np.array([PP[v][k] for k in keys]) > t_ship
            yy = np.array([y[i] for i, _ in keys])
            res[name] = {"n": len(keys), "flip_rate": round(float(np.mean(po != pp)), 4),
                         "accuracy_on_rewordings": round(float(np.mean(pp == yy)), 4),
                         "accuracy_on_originals": round(float(np.mean(po == yy)), 4)}
        report["paraphrase"][v] = res
    print(f"\nPARAPHRASE ROBUSTNESS (rewordings of held-out questions, t={t_ship:.2f})")
    for v, res in report["paraphrase"].items():
        for name, m in res.items():
            print(f"  {v:7} {name:13} n={m['n']:<5} route flips {m['flip_rate']:.1%}   acc rewordings "
                  f"{m['accuracy_on_rewordings']:.1%} vs originals {m['accuracy_on_originals']:.1%}")

    if a.final_only or a.loso_only:
        report = {"threshold_shipped": t_ship, "cv": {}, "paraphrase": {}, "loso": {}, "design": a.ship}
    if a.cv_only:   # comparison run: out-of-fold scores, rewordings and metrics only
        a.out.mkdir(parents=True, exist_ok=True)
        with (a.out / "oof_predictions.jsonl").open("w", encoding="utf-8") as fh:
            for i, r in enumerate(rows):
                fh.write(json.dumps({"id": r["id"], "route": r["route"], "source": r["source"], "real": r["real"],
                                     **{f"p_{v}": round(float(P[v][i]), 4) for v in P}}, ensure_ascii=False) + "\n")
        for v in variants:
            with (a.out / f"paraphrase_predictions_{v}.jsonl").open("w", encoding="utf-8") as fh:
                for (i, k), p in PP[v].items():
                    fh.write(json.dumps({"id": rows[i]["id"], "k": k, "route": rows[i]["route"],
                                         "p_original": round(float(P[v][i]), 4), "p_rewording": round(p, 4)}) + "\n")
        if a.extra_eval and "text_feats" not in variants:
            pass
        report["example_text_feats"] = texts_tf[:3]
        report["train_seconds"] = round(time.time() - t0)
        (a.out / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\n-> {a.out}  (cv only, {report['train_seconds']}s)", flush=True)
        return

    # ---- leave one real source out (its files dropped from training too)
    if not a.no_loso and not a.final_only:
        real_src = [s for s, n in Counter(r["source"] for r in rows if r["real"]).most_common() if n >= 50]
        res = {}
        for s in real_src:
            t1 = time.time()
            te = np.array([i for i, r in enumerate(rows) if r["source"] == s])
            held = set(groups[te])
            tr = np.array([i for i in range(len(rows)) if rows[i]["source"] != s and groups[i] not in held])
            m = train_on(tr, use_feats=(a.ship == "fused"), v=a.ship)
            p = m.predict([tx_of(a.ship)[0][i] for i in te], [rows[i] for i in te])
            res[f"{s} (train {len(tr)})"] = metrics(y[te], p, t_ship)
            del m
            if DEVICE == "mps":
                torch.mps.empty_cache()
            print(f"  loso {s}: {time.time() - t1:.0f}s", flush=True)
        report["loso"] = res
        table(f"LEAVE ONE REAL SOURCE OUT (fused, t={t_ship:.2f}; held-out source's files removed from training)", res)

    if a.loso_only:
        a.out.mkdir(parents=True, exist_ok=True)
        report["train_seconds"] = round(time.time() - t0)
        (a.out / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\n-> {a.out}  (leave-one-source-out only, design {a.ship}, {report['train_seconds']}s)", flush=True)
        return

    # ---- final model on everything
    a.out.mkdir(parents=True, exist_ok=True)
    final = train_on(np.arange(len(rows)), use_feats=(a.ship == "fused"), v=a.ship)
    final.variant = a.ship
    meta = {"created": time.strftime("%Y-%m-%dT%H:%M:%S"), "data": str(a.data), "n_rows": len(rows), "base": a.base,
            "text_prefix": a.text_prefix,
            "threshold": t_ship, "threshold_tuned": t_star, "wrong_direct_target": WRONG_DIRECT_TARGET, "epochs": a.epochs, "lr": a.lr,
            "taxonomy_version": max((r.get("taxonomy_version") or 0) for r in rows), "variant": a.ship}
    final.save(a.out / "router", meta)
    with (a.out / "oof_predictions.jsonl").open("w", encoding="utf-8") as fh:
        for i, r in (enumerate(rows) if not a.final_only else []):
            fh.write(json.dumps({"id": r["id"], "question": r["question"], "route": r["route"], "category": r["target"],
                                 "source": r["source"], "real": r["real"],
                                 **{f"p_{v}": round(float(P[v][i]), 4) for v in P},
                                 **({"p_fused": round(float(P[a.ship][i]), 4)} if a.ship != "fused" and a.ship in P else {})},
                                ensure_ascii=False) + "\n")
    sv = a.ship if a.ship in PP else "fused"   # rewordings of the design being shipped
    with (a.out / "paraphrase_predictions.jsonl").open("w", encoding="utf-8") as fh:
        for (i, k), p in (PP[sv].items() if sv in PP and not a.final_only else []):
            fh.write(json.dumps({"id": rows[i]["id"], "k": k, "rewording": para_te[i][k], "route": rows[i]["route"],
                                 "p_original": round(float(P[sv][i]), 4), "p_rewording": round(p, 4)},
                                ensure_ascii=False) + "\n")
    if a.extra_eval:
        ex = [r for r in jl(a.extra_eval) if r.get("route") in ("direct", "sandbox")]
        ex_txt = [(prefix(r["text_input"]) + "(" + feat_text(r) + ") " + r["text_input"][len(prefix(r["text_input"])):])
                  if a.ship == "text_feats" else r["text_input"] for r in ex]
        pe = final.predict(ex_txt, ex) if ex else []
        with (a.out / "extra_predictions.jsonl").open("w", encoding="utf-8") as fh:
            for r, p in zip(ex, pe):
                fh.write(json.dumps({"id": r["id"], "route": r["route"], "p_sandbox": round(float(p), 4)}) + "\n")
        acc = float(np.mean([(p > t_ship) == (r["route"] == "sandbox") for r, p in zip(ex, pe)])) if ex else None
        report["extra_eval"] = {"file": str(a.extra_eval), "n": len(ex), "accuracy": round(acc, 4) if acc is not None else None}
        print(f"extra eval ({a.extra_eval.name}): n={len(ex)} accuracy {acc:.1%}" if ex else "extra eval: no rows", flush=True)
    if a.ship != "fused" and a.ship in report.get("paraphrase", {}):
        report["paraphrase"]["fused"] = report["paraphrase"][a.ship]   # same key as the shipped design for the scoring scripts
    report["train_seconds"] = round(time.time() - t0)
    (a.out / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (a.out / "meta.json").write_text(json.dumps({**meta, "chosen_variant": a.ship, "categories": cats}, indent=2), encoding="utf-8")
    print(f"\n-> {a.out}  (one model: router/, threshold {t_ship:.2f}, {report['train_seconds']}s)", flush=True)


if __name__ == "__main__":
    main()
