"""Which EPS a logged strike contract was really about (GAAP or adjusted), from Polymarket itself.

Why (2026-12-11 data audit): rows logged before the contract text was parsed have a blank `eps_basis`, so the scorer's
"exclude GAAP contracts" rule could not see them. Polymarket lists GAAP and adjusted ("nongaap") EPS markets separately,
and the slug names the basis, the report date and the strike. Of 129 scored strike bets matched to a Polymarket market, 50
were GAAP markets: their price answers a different question than the adjusted-EPS result we score them against.

The raw log is never edited. Findings go to output/eps_basis_overrides.csv (ticker, earnings_date, contract_strike,
eps_basis, slug, checked_at); tools/forward_test.eps_basis() reads it wherever a row's own label is blank.

    python -m tools.basis_check            # look up resolved strike rows with no basis yet (resumable, time-boxed)
    python -m tools.basis_check --status   # counts only, no network
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDGE_LOG = os.path.join(ROOT, "output", "edge_log.csv")
OVERRIDES = os.path.join(ROOT, "output", "eps_basis_overrides.csv")
FIELDS = ["ticker", "earnings_date", "contract_strike", "eps_basis", "slug", "checked_at"]
GAMMA = "https://gamma-api.polymarket.com/markets?slug={slug}"


def _strike(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def key(ticker: str, earnings_date: str, strike) -> Tuple[str, str, str]:
    s = _strike(strike)
    return (ticker or "").upper(), earnings_date or "", "" if s is None else f"{s:.4f}"


def load_overrides(path: str = OVERRIDES) -> Dict[Tuple[str, str, str], dict]:
    if not os.path.exists(path):
        return {}
    with open(path, newline="") as fh:
        return {key(r["ticker"], r["earnings_date"], r["contract_strike"]): r for r in csv.DictReader(fh)}


def find(overrides: Dict[Tuple[str, str, str], dict], ticker: str, earnings_date: str, strike,
         near_days: int = 10) -> Optional[dict]:
    """The checked market for this contract: same ticker and strike, report date exact or within `near_days` (a row logged
    under a drifting estimated date is the same market Polymarket lists under the original date)."""
    k = key(ticker, earnings_date, strike)
    if k in overrides:
        return overrides[k]
    if not k[2]:
        return None
    from datetime import date as _d
    try:
        d0 = _d.fromisoformat(k[1])
    except ValueError:
        return None
    best = None
    for (t, d, s), v in overrides.items():
        if t != k[0] or s != k[2]:
            continue
        try:
            gap = abs((_d.fromisoformat(d) - d0).days)
        except ValueError:
            continue
        if gap <= near_days and (best is None or gap < best[0]):
            best = (gap, v)
    return best[1] if best else None


def candidate_slugs(ticker: str, earnings_date: str, strike: float) -> List[Tuple[str, str]]:
    """(basis, slug) guesses in Polymarket's naming: <tkr>-quarterly-earnings-<nongaap|gaap>-eps-MM-DD-YYYY-<strike>."""
    y, m, d = earnings_date.split("-")
    out = []
    for basis, tag in (("non_gaap", "nongaap"), ("gaap", "gaap")):
        for s in dict.fromkeys((f"{strike:.2f}", f"{strike:g}")):
            s = s.replace("-", "neg").replace(".", "pt")
            out.append((basis, f"{ticker.lower()}-quarterly-earnings-{tag}-eps-{m}-{d}-{y}-{s}"))
    return out


def _get(slug: str) -> list:
    req = urllib.request.Request(GAMMA.format(slug=slug), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.load(r)


def lookup(ticker: str, earnings_date: str, strike: float, get=_get) -> Optional[Tuple[str, str]]:
    """(basis, slug) of the market that exists, or None. Adjusted is tried first; a GAAP hit means no adjusted market exists
    at that strike and date."""
    for basis, slug in candidate_slugs(ticker, earnings_date, strike):
        try:
            if get(slug):
                return basis, slug
        except Exception:                      # noqa: BLE001 - a failed guess is just a miss
            continue
    return None


def pending(rows: List[dict], done: Dict[Tuple[str, str, str], dict], tried: set) -> List[Tuple[str, str, float]]:
    out = {}
    for r in rows:
        s = _strike(r.get("contract_strike"))
        if s is None or (r.get("eps_basis") or "") or r.get("actual_outcome") not in ("YES", "NO"):
            continue
        k = key(r["ticker"], r["earnings_date"], s)
        if k not in tried and find(done, r["ticker"], r["earnings_date"], s) is None:
            out[k] = (r["ticker"], r["earnings_date"], s)
    return list(out.values())


def run(budget_s: float = 240.0, seed_json: Optional[str] = None) -> dict:
    rows = list(csv.DictReader(open(EDGE_LOG, newline="")))
    done = load_overrides()
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if seed_json and os.path.exists(seed_json):         # results of an earlier read-only audit pass (same slug rule)
        for k_, hit in json.load(open(seed_json)).items():
            if not hit:
                continue
            t, d = k_.split("|")
            slug = hit["slug"]
            s = _strike(slug.rsplit("-", 1)[1].replace("pt", ".").replace("neg", "-"))
            basis = "gaap" if "-gaap-eps-" in slug else "non_gaap"
            done.setdefault(key(t, d, s), {"ticker": t, "earnings_date": d, "contract_strike": f"{s:g}", "eps_basis": basis,
                                           "slug": slug, "checked_at": stamp})
    tried: set = set()
    t0 = time.time()
    misses = 0
    for t, d, s in pending(rows, done, tried):
        if time.time() - t0 > budget_s:
            break
        hit = lookup(t, d, s)
        tried.add(key(t, d, s))
        if hit:
            done[key(t, d, s)] = {"ticker": t, "earnings_date": d, "contract_strike": f"{s:g}", "eps_basis": hit[0],
                                  "slug": hit[1], "checked_at": stamp}
        else:
            misses += 1
    with open(OVERRIDES, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for k_ in sorted(done):
            w.writerow({f: done[k_].get(f, "") for f in FIELDS})
    left = len(pending(rows, done, tried))
    return {"overrides": len(done), "gaap": sum(1 for v in done.values() if v["eps_basis"] == "gaap"),
            "not_found_this_run": misses, "still_unchecked": left}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--budget", type=float, default=240.0, help="seconds of lookups per run")
    ap.add_argument("--seed", help="JSON of earlier lookups {TICKER|date: {slug,...}}")
    a = ap.parse_args()
    if a.status:
        done = load_overrides()
        rows = list(csv.DictReader(open(EDGE_LOG, newline="")))
        print({"overrides": len(done), "gaap": sum(1 for v in done.values() if v["eps_basis"] == "gaap"),
               "unchecked": len(pending(rows, done, set()))})
        return 0
    print(run(a.budget, a.seed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
