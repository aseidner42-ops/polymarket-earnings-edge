"""Backtest of the earnings-call analyzer v2 (tools/call_analyzer.py) as a beat/miss input.

Rules were frozen 2026-12-09 before any v2 number (vault note "Polymarket - earnings call tone test
plan", section "Version 2"). The 2022+ holdout was already used once by v1, so the pass bar is a
97.5% CI (Bonferroni for two looks). Exploratory variants are reported but cannot pass the test.

Stages (resumable; re-run the same command to continue):
  features  parquet -> features_v2.csv (call_analyzer.analyze per transcript)
  embed     parquet -> emb/part-*.npz (all-MiniLM-L6-v2 mean of 200-word chunks, local, free)
  eval      events, PCA(16) fit on training calls only, primary + 2 exploratory models

Run:  .venv/bin/python -m tools.backtest_call_analyzer features|embed|eval
Needs the parquet in ~/.cache/polymarket-transcripts and the eh/ px/ caches from
tools.backtest_call_tone fetch.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List

import numpy as np

from tools.backtest_call_tone import (BASE4, DATA, EH_DIR, SPLIT, _closes, _ret_before,
                                      _turns_from_record)

FEAT_CSV = os.path.join(DATA, "features_v2.csv")
EMB_DIR = os.path.join(DATA, "emb")
RESULT = os.path.join(DATA, "result_v2.json")
MODEL = "sentence-transformers/all-MiniLM-L6-v2"
N_PC = 16
EMB_SHARD = 1000


def _records():
    import pyarrow.parquet as pq
    for f in sorted(x for x in os.listdir(DATA) if x.endswith(".parquet")):
        pf = pq.ParquetFile(os.path.join(DATA, f))
        for batch in pf.iter_batches(batch_size=500, columns=["symbol", "date", "structured_content", "content"]):
            d = batch.to_pydict()
            yield from zip(d["symbol"], d["date"], d["structured_content"], d["content"])


# ---------------------------------------------------------------- stage: features
def _feat_batch(recs):
    from tools import call_analyzer as CA
    from tools.signals import _lm
    lm = _lm() or {}
    out = []
    for sym, date, st, ct in recs:
        m = CA.analyze(_turns_from_record(st, ct), lm)
        out.append([sym, str(date)[:19]] + ["" if m[k] is None else f"{m[k]:.6f}" for k in CA.FEATURES])
    return out


def stage_features() -> None:
    from multiprocessing import Pool
    from tools import call_analyzer as CA
    if os.path.exists(FEAT_CSV):
        print(f"features: {FEAT_CSV} exists, skipping")
        return
    tmp, n, buf = FEAT_CSV + ".part", 0, []
    with open(tmp, "w", newline="") as fh, Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        w = csv.writer(fh)
        w.writerow(["symbol", "date"] + CA.FEATURES)
        def flush():
            nonlocal n, buf
            for rows in pool.map(_feat_batch, [buf[i:i + 50] for i in range(0, len(buf), 50)]):
                w.writerows(rows)
                n += len(rows)
            buf = []
            print(f"features: {n}", flush=True)
        for r in _records():
            buf.append(r)
            if len(buf) >= 2000:
                flush()
        if buf:
            flush()
    os.replace(tmp, FEAT_CSV)
    print(f"features: done, {n} -> {FEAT_CSV}")


# ---------------------------------------------------------------- stage: embed
def stage_embed() -> None:
    import torch
    from sentence_transformers import SentenceTransformer
    from tools import call_analyzer as CA
    os.makedirs(EMB_DIR, exist_ok=True)
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    model = SentenceTransformer(MODEL, device=dev)
    shard, keys, vecs, i = 0, [], [], 0
    def path(s):
        return os.path.join(EMB_DIR, f"part-{s:04d}.npz")
    for sym, date, st, ct in _records():
        s = i // EMB_SHARD
        i += 1
        if os.path.exists(path(s)):
            continue                                  # shard done in an earlier run
        if s != shard and keys:
            np.savez(path(shard), keys=np.array(keys), vecs=np.array(vecs, dtype=np.float32))
            print(f"embed: shard {shard} saved ({len(keys)} calls, {i - 1} seen, device {dev})", flush=True)
            keys, vecs = [], []
        shard = s
        ch = CA.chunks_for_embedding(_turns_from_record(st, ct))
        if not ch:
            continue
        e = model.encode(ch, batch_size=64, normalize_embeddings=True, show_progress_bar=False)
        keys.append(f"{sym}|{str(date)[:19]}")
        vecs.append(e.mean(0))
    if keys and not os.path.exists(path(shard)):
        np.savez(path(shard), keys=np.array(keys), vecs=np.array(vecs, dtype=np.float32))
    print(f"embed: done, {len(os.listdir(EMB_DIR))} shards")


# ---------------------------------------------------------------- stage: eval
def _load_embeddings() -> Dict[str, np.ndarray]:
    out: Dict[str, np.ndarray] = {}
    for f in sorted(os.listdir(EMB_DIR)):
        z = np.load(os.path.join(EMB_DIR, f))
        out.update(zip(z["keys"].tolist(), z["vecs"]))
    return out


def build_events() -> List[Dict[str, Any]]:
    from tools import call_analyzer as CA
    from tools import call_tone as CT
    from tools import signals as S
    emb = _load_embeddings()
    calls = defaultdict(list)
    for r in csv.DictReader(open(FEAT_CSV)):
        c = {"date": CT.as_date(r["date"]), "key": f"{r['symbol']}|{r['date']}"}
        c.update({f: (float(r[f]) if r[f] != "" else None) for f in CA.FEATURES})
        calls[r["symbol"]].append(c)
    spy = _closes("SPY")
    events: List[Dict[str, Any]] = []
    for sym, cl in calls.items():
        eh_p = os.path.join(EH_DIR, f"{sym}.json")
        if not os.path.exists(eh_p):
            continue
        eh = sorted(({**e, "date": CT.as_date(e["date"])} for e in json.load(open(eh_p))),
                    key=lambda e: e["date"], reverse=True)
        cl.sort(key=lambda c: c["date"])
        px = _closes(sym)
        for k, c in enumerate(cl):
            diffs = CA.vs_history(c, cl[:k])
            if any(v is None for v in diffs.values()) or c["key"] not in emb:
                continue                              # frozen rule: every v2 input must exist
            after = [e for e in eh if timedelta(days=30) <= e["date"] - c["date"] <= timedelta(days=140)]
            if not after:
                continue
            tgt = min(after, key=lambda e: e["date"])
            if tgt["eps_estimate"] is None:
                continue
            sp = tgt["surprise_pct"]
            beat = (sp if sp is not None else tgt["eps_actual"] - tgt["eps_estimate"]) > 0
            prior = [{"surprisePercent": e["surprise_pct"],
                      "surprise": None if e["eps_estimate"] is None else e["eps_actual"] - e["eps_estimate"]}
                     for e in eh if e["date"] < tgt["date"] - timedelta(days=1)]
            pre, idx = _ret_before(px, tgt["date"]), _ret_before(spy, tgt["date"])
            sigs = {"sue_momentum": S.sig_sue_momentum(prior),
                    "surprise_streak": S.sig_surprise_streak(prior),
                    "pre_earnings_drift": S.sig_pre_earnings_drift(pre),
                    "rel_strength": S.sig_rel_strength({"vs_index": (pre - idx) if pre is not None and idx is not None else None,
                                                        "vs_sector": None})}
            scores = {n: s.score for n, s in sigs.items() if s.present}
            scores.update(diffs)
            events.append({"symbol": sym, "period": tgt["date"].date().isoformat(), "date": tgt["date"],
                           "actual_beat": bool(beat), "scores": scores, "emb": emb[c["key"]]})
    return events


def _paired(base, cand, test, level):
    from tools.backtest import _logistic_prob
    y = np.array([1.0 if e["actual_beat"] else 0.0 for e in test])
    pb = np.array([_logistic_prob(base, e["scores"]) for e in test])
    pc = np.array([_logistic_prob(cand, e["scores"]) for e in test])
    diff = (pb - y) ** 2 - (pc - y) ** 2
    blocks = defaultdict(list)
    for d, e in zip(diff, test):
        blocks[e["symbol"]].append(d)
    keys = list(blocks)
    rng = np.random.default_rng(0)
    means = [np.concatenate([blocks[k] for k in rng.choice(keys, size=len(keys), replace=True)]).mean()
             for _ in range(2000)]
    a = (100 - level) / 2
    lo, hi = float(np.percentile(means, a)), float(np.percentile(means, 100 - a))
    return {"brier_base": round(float(((pb - y) ** 2).mean()), 5), "brier_cand": round(float(((pc - y) ** 2).mean()), 5),
            "delta_brier_mean": round(float(diff.mean()), 6), "delta_brier_sd": round(float(diff.std()), 6),
            f"ci{level}": [round(lo, 6), round(hi, 6)], "ci_low_above_zero": lo > 0, "companies": len(keys)}


def stage_eval() -> Dict[str, Any]:
    from tools import call_analyzer as CA
    from tools import validation as V
    from tools.backtest import _fit_logistic
    ev = build_events()
    train = [e for e in ev if e["date"] < SPLIT]
    test = [e for e in ev if e["date"] >= SPLIT]
    # PCA on TRAINING calls only; the holdout is projected with the training components.
    X = np.array([e["emb"] for e in train], dtype=np.float64)
    mu = X.mean(0)
    _, _, vt = np.linalg.svd(X - mu, full_matrices=False)
    comps = vt[:N_PC]
    pcs = [f"emb_pc{i + 1}" for i in range(N_PC)]
    for e in ev:
        e["scores"].update(dict(zip(pcs, ((e["emb"] - mu) @ comps.T).tolist())))
    text6 = [f + "_vs_hist" for f in CA.FEATURES]
    print(f"eval: {len(ev)} events ({len(train)} train, {len(test)} holdout), "
          f"{len({e['symbol'] for e in ev})} companies, beat rate {np.mean([e['actual_beat'] for e in ev]):.3f}")
    reg = V.Registry(os.path.join(os.path.dirname(__file__), "..", "output", "hypotheses.json"))
    what = "call_analyzer v2 backtest: primary (6 text features + 16 embedding PCs) + 2 exploratory variants"
    if not any(t.get("what") == what for t in reg.data["trial_log"].get("trials", [])):
        reg.log_trial(datetime.now().date().isoformat(), 3, what,
                      "logged before the holdout was scored; second look at the 2022+ holdout -> 97.5% CI bar")
        with open(reg.path, "w") as fh:          # keep the file's indent=1 format (Registry.save uses 2)
            fh.write(json.dumps(reg.data, indent=1) + "\n")
    base = _fit_logistic(train, BASE4)
    models = {"primary": BASE4 + text6 + pcs, "explore_text_only": BASE4 + text6, "explore_embedding_only": BASE4 + pcs}
    res: Dict[str, Any] = {"at": datetime.now().isoformat(timespec="seconds"), "n_events": len(ev),
                           "train_n": len(train), "test_n": len(test), "trial_running_total": reg.trials}
    for name, feats in models.items():
        cand = _fit_logistic(train, feats)
        if not base or not cand:
            raise SystemExit("eval: fit failed")
        r = _paired(base, cand, test, 97.5 if name == "primary" else 95)
        r["coefficients"] = {f: round(c, 4) for f, c in zip(cand["features"], cand["coef"]) if f not in BASE4}
        res[name] = r
    res["passed"] = res["primary"]["ci_low_above_zero"]
    p = res["primary"]
    res["required_n_forward"] = V.required_n(p["delta_brier_sd"], p["delta_brier_mean"]) if p["delta_brier_mean"] > 0 else None
    json.dump(res, open(RESULT, "w"), indent=2)
    print(json.dumps(res, indent=2))
    return res


def stage_check() -> Dict[str, Any]:
    """Exploratory, run AFTER the registered eval passed (cannot change its verdict).

    Q1: is the embedding gain just "which company / industry this is"? Add the company's own prior
        beat rate (all reports before the target, >= 4 needed, else 0) to the baseline and re-test.
    Q2: is the gain stable across holdout years?"""
    from tools import validation as V
    from tools.backtest import _fit_logistic, _logistic_prob
    ev = build_events()
    for e in ev:                                  # company's own beat rate before the target report
        eh = json.load(open(os.path.join(EH_DIR, f"{e['symbol']}.json")))
        from tools import call_tone as CT
        prior = [x for x in eh if CT.as_date(x["date"]) < e["date"] - timedelta(days=1)
                 and x["eps_estimate"] is not None]
        b = [((x["surprise_pct"] if x["surprise_pct"] is not None else x["eps_actual"] - x["eps_estimate"]) > 0)
             for x in prior]
        e["scores"]["prior_beat_rate"] = (sum(b) / len(b) - 0.75) if len(b) >= 4 else 0.0
    train = [e for e in ev if e["date"] < SPLIT]
    test = [e for e in ev if e["date"] >= SPLIT]
    X = np.array([e["emb"] for e in train], dtype=np.float64)
    mu = X.mean(0)
    comps = np.linalg.svd(X - mu, full_matrices=False)[2][:N_PC]
    pcs = [f"emb_pc{i + 1}" for i in range(N_PC)]
    for e in ev:
        e["scores"].update(dict(zip(pcs, ((e["emb"] - mu) @ comps.T).tolist())))
    reg = V.Registry(os.path.join(os.path.dirname(__file__), "..", "output", "hypotheses.json"))
    what = "call_analyzer v2 post-pass checks (exploratory): embedding vs company prior beat rate; by holdout year"
    if not any(t.get("what") == what for t in reg.data["trial_log"].get("trials", [])):
        reg.log_trial(datetime.now().date().isoformat(), 2, what, "exploratory; cannot change the registered verdict")
        with open(reg.path, "w") as fh:
            fh.write(json.dumps(reg.data, indent=1) + "\n")
    b5 = BASE4 + ["prior_beat_rate"]
    res: Dict[str, Any] = {"q1_base_plus_prior_beat_rate_vs_base4": _paired(_fit_logistic(train, BASE4), _fit_logistic(train, b5), test, 95),
                           "q1_embedding_on_top_of_prior_beat_rate": _paired(_fit_logistic(train, b5), _fit_logistic(train, b5 + pcs), test, 95)}
    base, cand = _fit_logistic(train, BASE4), _fit_logistic(train, BASE4 + pcs)
    by_year = {}
    for y in sorted({e["date"].year for e in test}):
        t = [e for e in test if e["date"].year == y]
        yy = np.array([1.0 if e["actual_beat"] else 0.0 for e in t])
        pb = np.array([_logistic_prob(base, e["scores"]) for e in t])
        pc = np.array([_logistic_prob(cand, e["scores"]) for e in t])
        by_year[y] = {"n": len(t), "delta_brier": round(float(((pb - yy) ** 2 - (pc - yy) ** 2).mean()), 6)}
    res["q2_embedding_gain_by_year"] = by_year
    json.dump(res, open(os.path.join(DATA, "check_v2.json"), "w"), indent=2, default=str)
    print(json.dumps(res, indent=2, default=str))
    return res


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"features": stage_features, "embed": stage_embed, "eval": stage_eval, "check": stage_check}.get(cmd, lambda: print(__doc__))()
