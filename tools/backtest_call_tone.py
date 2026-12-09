"""Step 1 of the call-tone plan: historical backtest of earnings-call tone change.

Does the change in management negativity from call t-1 to call t improve the beat/miss
forecast for the NEXT report, beyond the backtest's four free-history inputs? Rules were
frozen 2026-12-09 before any result (vault note "Polymarket - earnings call tone test plan",
section "Step 1 rules"); `tools/call_tone.py` holds the measure.

Stages (each resumable; re-run the same command to continue):
  tone    parquet transcripts (Hugging Face kurry/sp500_earnings_transcripts) -> tone.csv
  fetch   per symbol: yfinance earnings history + full daily closes -> eh/<SYM>.json, px/<SYM>.csv
          (empty/failed fetches are NOT cached; they are retried on the next run)
  eval    build events, fit on < 2022-01-01, score >= 2022-01-01 once, block bootstrap by ticker

Run:  .venv/bin/python -m tools.backtest_call_tone tone|fetch|eval|all
Data: ~/.cache/polymarket-transcripts (outside the repo; about 2 GB)
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sys
import time
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import numpy as np

DATA = os.path.expanduser("~/.cache/polymarket-transcripts")
TONE_CSV = os.path.join(DATA, "tone.csv")
EH_DIR, PX_DIR = os.path.join(DATA, "eh"), os.path.join(DATA, "px")
RESULT = os.path.join(DATA, "result.json")
SPLIT = datetime(2022, 1, 1)
BASE4 = ["sue_momentum", "surprise_streak", "pre_earnings_drift", "rel_strength"]
TONE = "call_tone_change"
_LINE = re.compile(r"^([A-Z][A-Za-z.\-' ]{1,60}):\s+(.*)$")


# ---------------------------------------------------------------- stage: tone
def _turns_from_record(structured, content) -> List[Dict[str, str]]:
    if structured:
        return [{"speaker": t.get("speaker") or "", "text": t.get("text") or ""} for t in structured]
    turns: List[Dict[str, str]] = []
    for line in (content or "").splitlines():
        m = _LINE.match(line.strip())
        if m:
            turns.append({"speaker": m.group(1), "text": m.group(2)})
        elif turns:
            turns[-1]["text"] += " " + line.strip()
    return turns


def _tone_batch(records):
    from tools import call_tone as CT
    out = []
    for sym, date, structured, content in records:
        r = CT.call_negativity(_turns_from_record(structured, content))
        out.append([sym, str(date)[:19], r["words"], r["neg_words"],
                    "" if r["neg"] is None else f"{r['neg']:.6f}"])
    return out


def stage_tone() -> None:
    import pyarrow.parquet as pq
    from multiprocessing import Pool
    if os.path.exists(TONE_CSV):
        print(f"tone: {TONE_CSV} exists, skipping (delete it to recompute)")
        return
    files = sorted(f for f in os.listdir(DATA) if f.endswith(".parquet"))
    tmp = TONE_CSV + ".part"
    n = 0
    with open(tmp, "w", newline="") as fh, Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        w = csv.writer(fh)
        w.writerow(["symbol", "date", "mgmt_words", "neg_words", "neg"])
        for f in files:
            pf = pq.ParquetFile(os.path.join(DATA, f))
            for batch in pf.iter_batches(batch_size=400, columns=["symbol", "date", "structured_content", "content"]):
                d = batch.to_pydict()
                recs = list(zip(d["symbol"], d["date"], d["structured_content"], d["content"]))
                chunks = [recs[i:i + 50] for i in range(0, len(recs), 50)]
                for rows in pool.map(_tone_batch, chunks):
                    w.writerows(rows)
                    n += len(rows)
                print(f"tone: {n} transcripts", flush=True)
    os.replace(tmp, TONE_CSV)
    print(f"tone: done, {n} transcripts -> {TONE_CSV}")


# ---------------------------------------------------------------- stage: fetch
def _symbols() -> List[str]:
    if os.path.exists(TONE_CSV):
        syms = sorted({r["symbol"] for r in csv.DictReader(open(TONE_CSV))})
    else:  # distinct symbols from the datasets-server /statistics endpoint, saved before download
        syms = json.load(open(os.path.join(DATA, "symbols.json")))
    return sorted(syms, key=lambda s: hashlib.sha1(f"call_tone:{s}".encode()).hexdigest())


def _fetch_one(sym: str) -> str:
    import yfinance as yf
    eh_p, px_p = os.path.join(EH_DIR, f"{sym}.json"), os.path.join(PX_DIR, f"{sym}.csv")
    status = []
    if not os.path.exists(eh_p):
        df = yf.Ticker(sym).get_earnings_dates(limit=100)
        rows = []
        if df is not None and not df.empty:
            for idx, r in df.iterrows():
                rep, est, sp = r.get("Reported EPS"), r.get("EPS Estimate"), r.get("Surprise(%)")
                if rep is None or rep != rep:
                    continue
                rows.append({"date": idx.to_pydatetime().replace(tzinfo=None).isoformat(),
                             "eps_actual": float(rep),
                             "eps_estimate": None if est is None or est != est else float(est),
                             "surprise_pct": None if sp is None or sp != sp else float(sp)})
        if rows:
            json.dump(rows, open(eh_p, "w"))
            status.append(f"eh {len(rows)}")
        else:
            status.append("eh EMPTY (not cached)")
    if not os.path.exists(px_p):
        h = yf.Ticker(sym).history(period="max", auto_adjust=True)
        if h is not None and not h.empty and "Close" in h:
            c = h["Close"].dropna()
            with open(px_p, "w") as fh:
                fh.write("date,close\n")
                for d, v in c.items():
                    fh.write(f"{d.date().isoformat()},{float(v):.6f}\n")
            status.append(f"px {len(c)}")
        else:
            status.append("px EMPTY (not cached)")
    return ", ".join(status) or "cached"


def stage_fetch(limit: Optional[int] = None) -> None:
    os.makedirs(EH_DIR, exist_ok=True)
    os.makedirs(PX_DIR, exist_ok=True)
    syms = ["SPY"] + _symbols()
    syms = syms[:limit] if limit else syms
    done = deferred = 0
    for i, s in enumerate(syms):
        try:
            msg = _fetch_one(s)
            done += 1
        except Exception as e:  # network/rate limit: write nothing, retry next run
            msg, deferred = f"DEFERRED {type(e).__name__}: {str(e)[:80]}", deferred + 1
        if msg != "cached":
            print(f"fetch {i + 1}/{len(syms)} {s}: {msg}", flush=True)
            time.sleep(0.4)
    have = len([f for f in os.listdir(EH_DIR)])
    print(f"fetch: done={done} deferred={deferred}; earnings files {have}, price files {len(os.listdir(PX_DIR))}")


# ---------------------------------------------------------------- stage: eval
def _closes(sym: str):
    p = os.path.join(PX_DIR, f"{sym}.csv")
    if not os.path.exists(p):
        return None
    ds, vs = [], []
    for r in csv.DictReader(open(p)):
        ds.append(r["date"])
        vs.append(float(r["close"]))
    return ds, vs


def _ret_before(px, day: datetime, lookback: int = 20) -> Optional[float]:
    """Close-to-close return over `lookback` bars, using closes STRICTLY before `day`."""
    if not px:
        return None
    ds, vs = px
    j = bisect_left(ds, day.date().isoformat())  # first index >= day
    if j < lookback + 1:
        return None
    return vs[j - 1] / vs[j - 1 - lookback] - 1.0


def build_events() -> List[Dict[str, Any]]:
    from tools import call_tone as CT
    from tools import signals as S
    calls = defaultdict(list)
    for r in csv.DictReader(open(TONE_CSV)):
        if r["neg"] == "":
            continue
        calls[r["symbol"]].append({"date": CT.as_date(r["date"]), "neg": float(r["neg"])})
    spy = _closes("SPY")
    events: List[Dict[str, Any]] = []
    for sym, cl in calls.items():
        eh_p = os.path.join(EH_DIR, f"{sym}.json")
        if not os.path.exists(eh_p):
            continue
        eh = sorted(({**e, "date": CT.as_date(e["date"])} for e in json.load(open(eh_p))),
                    key=lambda e: e["date"], reverse=True)       # most recent first
        cl.sort(key=lambda c: c["date"])
        px = _closes(sym)
        for k in range(1, len(cl)):
            ch = CT.tone_change(cl[k], cl[k - 1])
            if ch is None:
                continue
            after = [e for e in eh if timedelta(days=30) <= e["date"] - cl[k]["date"] <= timedelta(days=140)]
            if not after:
                continue
            tgt = min(after, key=lambda e: e["date"])             # the NEXT report after call t
            if tgt["eps_estimate"] is None:
                continue
            sp = tgt["surprise_pct"]
            beat = (sp if sp is not None else tgt["eps_actual"] - tgt["eps_estimate"]) > 0
            prior = [{"surprisePercent": e["surprise_pct"],
                      "surprise": None if e["eps_estimate"] is None else e["eps_actual"] - e["eps_estimate"]}
                     for e in eh if e["date"] < tgt["date"] - timedelta(days=1)]
            pre = _ret_before(px, tgt["date"])
            idx = _ret_before(spy, tgt["date"])
            sigs = {"sue_momentum": S.sig_sue_momentum(prior),
                    "surprise_streak": S.sig_surprise_streak(prior),
                    "pre_earnings_drift": S.sig_pre_earnings_drift(pre),
                    "rel_strength": S.sig_rel_strength({"vs_index": (pre - idx) if pre is not None and idx is not None else None,
                                                        "vs_sector": None})}
            scores = {n: s.score for n, s in sigs.items() if s.present}
            scores[TONE] = ch
            events.append({"symbol": sym, "period": tgt["date"].date().isoformat(),
                           "date": tgt["date"], "actual_beat": bool(beat), "scores": scores})
    return events


def _bootstrap(diff, syms, n=2000, seed=0):
    blocks = defaultdict(list)
    for d, s in zip(diff, syms):
        blocks[s].append(d)
    keys = list(blocks)
    rng = np.random.default_rng(seed)
    means = [np.concatenate([blocks[k] for k in rng.choice(keys, size=len(keys), replace=True)]).mean()
             for _ in range(n)]
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5)), len(keys)


def stage_eval() -> Dict[str, Any]:
    from tools.backtest import _fit_logistic, _logistic_prob
    from tools import validation as V
    ev = build_events()
    train = [e for e in ev if e["date"] < SPLIT]
    test = [e for e in ev if e["date"] >= SPLIT]
    print(f"eval: {len(ev)} events ({len(train)} train < {SPLIT.date()}, {len(test)} holdout), "
          f"{len({e['symbol'] for e in ev})} companies, beat rate {np.mean([e['actual_beat'] for e in ev]):.3f}")
    base = _fit_logistic(train, BASE4)
    cand = _fit_logistic(train, BASE4 + [TONE])
    if not base or not cand or not test:
        raise SystemExit(f"eval: cannot fit/score (train {len(train)}, holdout {len(test)})")
    reg = V.Registry(os.path.join(os.path.dirname(__file__), "..", "output", "hypotheses.json"))
    what = "call_tone step-1 backtest: LM management negativity change (frozen rules, vault plan)"
    if any(t.get("what") == what for t in reg.data["trial_log"].get("trials", [])):
        total = reg.trials           # a re-run of the same frozen test is not a new search
    else:
        total = reg.log_trial(datetime.now().date().isoformat(), 1, what,
                              "logged before the holdout was scored")
        reg.save()
    y = np.array([1.0 if e["actual_beat"] else 0.0 for e in test])
    pb = np.array([_logistic_prob(base, e["scores"]) for e in test])
    pc = np.array([_logistic_prob(cand, e["scores"]) for e in test])
    diff = (pb - y) ** 2 - (pc - y) ** 2           # > 0 means tone helped on that event
    lo, hi, nb = _bootstrap(diff, [e["symbol"] for e in test])
    tone_coef = dict(zip(cand["features"], cand["coef"]))[TONE]
    # Descriptive only (not the test): holdout beat rate by tone-change quintile.
    ch = np.array([e["scores"][TONE] for e in test])
    qs = np.quantile(ch, [0.2, 0.4, 0.6, 0.8])
    quint = [float(y[(np.digitize(ch, qs) == q)].mean()) for q in range(5)]
    res = {"at": datetime.now().isoformat(timespec="seconds"), "n_events": len(ev),
           "train_n": len(train), "test_n": len(test), "test_companies": nb,
           "brier_base": round(float(((pb - y) ** 2).mean()), 5),
           "brier_with_tone": round(float(((pc - y) ** 2).mean()), 5),
           "delta_brier_mean": round(float(diff.mean()), 6), "delta_brier_sd": round(float(diff.std()), 6),
           "delta_brier_ci95": [round(lo, 6), round(hi, 6)], "passed": lo > 0,
           "tone_coef_z": round(float(tone_coef), 4), "tone_coef_expected_sign": "negative",
           "holdout_beat_rate_by_tone_change_quintile_low_to_high": [round(q, 3) for q in quint],
           "required_n_forward": V.required_n(float(diff.std()), float(diff.mean())) if diff.mean() > 0 else None,
           "trial_running_total": total,
           "limits": "today's large caps only (survivorship); Polymarket markets are mostly smaller companies"}
    json.dump(res, open(RESULT, "w"), indent=2)
    print(json.dumps(res, indent=2))
    return res


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd in ("tone", "all"):
        stage_tone()
    if cmd in ("fetch", "all"):
        stage_fetch(int(sys.argv[2]) if len(sys.argv) > 2 else None)
    if cmd in ("eval", "all"):
        stage_eval()
