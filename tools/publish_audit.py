"""Pre-publication audit of the scorecard: can the published claims be trusted as they stand?

Deterministic, no network, no AI. Each check is PASS, WARN, FAIL or SKIP. Missing evidence is SKIP, never PASS.
Run before pushing README or CASE_STUDY changes (the local pre-push hook runs it):

    python -m tools.publish_audit            # exit 1 on any FAIL
    python -m tools.publish_audit --json

Checks:
  headline_matches_data   README's Brier line against the scorer now; FAIL if the significance verdict changed
  pnl_matches_data        README's realised P&L against the scorer now
  predictions_frozen      model and market probabilities in committed snapshots of the log were never rewritten later
  no_lookahead            every scored bet was logged before its earnings date
  hypotheses_named        every pre-registered hypothesis is named in the README
  trials_disclosed        the README states how many trials were run (multiple-testing context)
  no_work_rows            no scored bet where the model just copied the market price

Idea taken from ruflo's benchmark audit (plugins/ruflo-workflows/scripts/gaia-audit.mjs): leakage, split integrity and
undisclosed best-of-N checks, rebuilt for forecasting.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import subprocess
from typing import Any, Dict, List, Optional

from tools import brier_gap
from tools import forward_test as ft
from tools import make_figures as mf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")
HYPOTHESES = os.path.join(ROOT, "output", "hypotheses.json")
LOG_REL = "output/edge_log.csv"


def _res(name: str, status: str, detail: str, **extra) -> Dict[str, Any]:
    return {"check": name, "status": status, "detail": detail, **extra}


def _num(s: str) -> float:
    return float(s.replace("−", "-").replace("–", "-"))


def scored_rows(rows: List[dict]) -> List[dict]:
    """The rows the scorecard scores (same filters as make_figures.scored_arrays)."""
    f = mf._f
    base = [r for r in rows if r.get("resolved") and r.get("actual_outcome") in ("YES", "NO")
            and f(r.get("model_prob")) is not None and f(r.get("market_prob")) is not None
            and ft.MIN_Q < f(r["market_prob"]) < 1 - ft.MIN_Q
            and "DISPUTED" not in (r.get("notes") or "").upper()
            and ft.eps_basis(r) != "gaap"
            and not ft.logged_after_report(r)]
    return ft._dedup_events(base)


def check_headline(readme: str, gap: Dict[str, Any]) -> Dict[str, Any]:
    name = "headline_matches_data"
    m = re.search(r"Brier \*\*([0-9.]+)\*\* vs market \*\*([0-9.]+)\*\*, n = (\d+).*?Gap ([−+-]?[0-9.]+), "
                  r"block-bootstrap 95% CI \*\*\[([−+-]?[0-9.]+), ([−+-]?[0-9.]+)\]\*\*", readme)
    if not m:
        return _res(name, "SKIP", "could not find the Brier claim line in README.md")
    if gap.get("status") != "ok":
        return _res(name, "SKIP", "scorer has too few bets")
    p_model, p_market, p_n, p_gap, p_lo, p_hi = (_num(x) for x in m.groups())
    pub_sig = p_lo > 0 or p_hi < 0
    now_sig = gap["ci_low"] > 0 or gap["ci_high"] < 0
    now = (f"now n={gap['n']} model {gap['model_brier']:.4f} market {gap['market_brier']:.4f} "
           f"gap {gap['gap']:+.4f} CI [{gap['ci_low']:+.3f}, {gap['ci_high']:+.3f}]")
    pub = f"published n={int(p_n)} model {p_model} market {p_market} gap {p_gap:+.4f} CI [{p_lo:+.3f}, {p_hi:+.3f}]"
    if pub_sig != now_sig:
        return _res(name, "FAIL", f"the significance verdict changed: {pub}; {now}")
    if int(p_n) == gap["n"] and round(gap["model_brier"], 4) == p_model and round(gap["market_brier"], 4) == p_market \
            and round(gap["gap"], 4) == round(p_gap, 4):
        return _res(name, "PASS", f"README matches the scorer ({now})")
    flipped = (p_gap > 0) != (gap["gap"] > 0) and abs(gap["gap"]) > 1e-9
    return _res(name, "WARN", f"README is out of date{' and the gap changed sign' if flipped else ''}: {pub}; {now}. "
                              "Verdict unchanged; update the numbers before the next push.")


def check_pnl(readme: str, sc: Dict[str, Any]) -> Dict[str, Any]:
    name = "pnl_matches_data"
    m = re.search(r"Realised P&L \*\*([−+-]?[0-9.]+)/\$1\*\*, 95% CI \[[^\]]*\], n = (\d+)", readme)
    if not m:
        return _res(name, "SKIP", "could not find the realised P&L claim in README.md")
    pnl, n = sc.get("realized_pnl_per_$1"), sc.get("pnl_n")
    if pnl is None or n is None:
        return _res(name, "SKIP", "scorer returned no P&L")
    p_pnl, p_n = _num(m.group(1)), int(m.group(2))
    if p_n == n and abs(p_pnl - pnl) < 0.0005:
        return _res(name, "PASS", f"README matches: {pnl:+.3f}/$1, n={n}")
    sign = (p_pnl > 0) != (pnl > 0)
    return _res(name, "FAIL" if sign else "WARN",
                f"published {p_pnl:+.3f}/$1 (n={p_n}), now {pnl:+.3f}/$1 (n={n})"
                + ("; the sign changed, so the published claim is wrong" if sign else ""))


def _row_key(r: dict) -> tuple:
    return (r.get("logged_at"), r.get("ticker"), r.get("outcome"), r.get("threshold"), r.get("contract_strike") or "")


def check_frozen(rows: List[dict], scored: List[dict]) -> Dict[str, Any]:
    """A forward test only means something if each prediction is left exactly as it was logged."""
    name = "predictions_frozen"
    try:
        commits = subprocess.run(["git", "-C", ROOT, "log", "--format=%h", "--", LOG_REL], capture_output=True,
                                 text=True, timeout=30).stdout.split()
    except Exception as exc:                       # noqa: BLE001 - no git means no evidence, not a pass
        return _res(name, "SKIP", f"git unavailable: {exc}")
    if not commits:
        return _res(name, "SKIP", "the log has no committed snapshots to compare against")
    now = {_row_key(r): r for r in rows}
    scored_keys = {_row_key(r) for r in scored}
    seen, changed = set(), []
    for c in commits:
        blob = subprocess.run(["git", "-C", ROOT, "show", f"{c}:{LOG_REL}"], capture_output=True, text=True,
                              timeout=60).stdout
        for old in csv.DictReader(io.StringIO(blob)):
            k = _row_key(old)
            cur = now.get(k)
            if cur is None:
                continue
            seen.add(k)
            for col in ("model_prob", "market_prob"):
                a, b = mf._f(old.get(col)), mf._f(cur.get(col))
                if a is not None and (b is None or abs(a - b) > 1e-9):
                    changed.append((c, k[1], k[0], col, a, b))
    covered = len(scored_keys & seen)
    if changed:
        ex = "; ".join(f"{t} {la} {col} {a}->{b} (since {c})" for c, t, la, col, a, b in changed[:5])
        return _res(name, "FAIL", f"{len(changed)} logged probabilities were changed after they were committed: {ex}",
                    changed=len(changed))
    return _res(name, "PASS" if covered else "SKIP",
                f"{covered} of {len(scored)} scored bets appear in a committed snapshot and are unchanged; the other "
                f"{len(scored) - covered} were logged after the last committed snapshot and cannot be checked",
                covered=covered)


def check_lookahead(scored: List[dict]) -> Dict[str, Any]:
    name = "no_lookahead"
    after = [r for r in scored if (r.get("logged_at") or "")[:10] > (r.get("earnings_date") or "9999")]
    same = [r for r in scored if (r.get("logged_at") or "")[:10] == r.get("earnings_date")]
    detail = (f"{len(scored) - len(after) - len(same)} logged before the report day, {len(same)} on the report day "
              f"(release time is not logged, so those can't be proven pre-release), {len(after)} after it")
    if after:
        ex = ", ".join(f"{r['ticker']} {r['earnings_date']} logged {r['logged_at']}" for r in after[:5])
        return _res(name, "FAIL", f"{detail}. Logged after the report: {ex}", after=len(after), same_day=len(same))
    return _res(name, "WARN" if same else "PASS", detail, after=0, same_day=len(same))


def _norm(s: str) -> str:
    return s.lower().replace("favourite", "favorite")


def check_hypotheses(readme: str, hyp: Optional[dict]) -> Dict[str, Any]:
    name = "hypotheses_named"
    if not hyp:
        return _res(name, "SKIP", "output/hypotheses.json not found")
    text = _norm(readme)
    missing = []
    for p in hyp.get("pre_registered", []):
        hid = p.get("id", "")
        words = re.sub(r"_v\d+$", "", hid).replace("_", " ")
        if hid.lower() not in text and words not in text:
            missing.append(hid)
    if missing:
        return _res(name, "FAIL", f"pre-registered but not mentioned in README: {', '.join(missing)}")
    return _res(name, "PASS", f"all {len(hyp.get('pre_registered', []))} pre-registered hypotheses are named")


def check_trials(readme: str, hyp: Optional[dict]) -> Dict[str, Any]:
    name = "trials_disclosed"
    total = ((hyp or {}).get("trial_log") or {}).get("running_total_subgroup_trials")
    if total is None:
        return _res(name, "SKIP", "no trial counter in output/hypotheses.json")
    if re.search(rf"\b{int(total)}\b[^.\n]{{0,60}}(trial|test|subgroup|search)", readme, re.I) or \
            re.search(rf"(trial|test|subgroup|search)[^.\n]{{0,60}}\b{int(total)}\b", readme, re.I):
        return _res(name, "PASS", f"README states the trial count ({total})")
    return _res(name, "WARN", f"README does not say how many trials were run ({total} logged); a reader can't "
                              "judge the results against the number of tries")


def check_no_work(scored: List[dict]) -> Dict[str, Any]:
    name = "no_work_rows"
    f = mf._f
    copies = [r for r in scored if abs(f(r["model_prob"]) - f(r["market_prob"])) < 1e-9]
    if copies:
        return _res(name, "WARN", f"{len(copies)} scored bets have model probability equal to the market's")
    return _res(name, "PASS", "no scored bet simply copies the market price")


def run() -> List[Dict[str, Any]]:
    readme = open(README, encoding="utf-8").read() if os.path.exists(README) else ""
    hyp = json.load(open(HYPOTHESES)) if os.path.exists(HYPOTHESES) else None
    rows = list(csv.DictReader(open(mf.EDGE_LOG_PATH, newline="")))
    scored = scored_rows(rows)
    a = mf.scored_arrays()
    gap = brier_gap.paired_gap(a["y"], a["m"], a["q"], a["tickers"])
    return [check_headline(readme, gap), check_pnl(readme, ft.scorecard()), check_frozen(rows, scored),
            check_lookahead(scored), check_hypotheses(readme, hyp), check_trials(readme, hyp), check_no_work(scored)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    results = run()
    if a.json:
        print(json.dumps(results, indent=1))
    else:
        for r in results:
            print(f"{r['status']:<5} {r['check']}: {r['detail']}")
    fails = sum(r["status"] == "FAIL" for r in results)
    print(f"\n{fails} FAIL, {sum(r['status'] == 'WARN' for r in results)} WARN, "
          f"{sum(r['status'] == 'SKIP' for r in results)} SKIP")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
