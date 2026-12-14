"""Tests for the 2026-12-11 data cleaning of the scored bets.

Two ways the scorecard silently misled: a strike contract priced on GAAP EPS was scored against the adjusted-EPS result
because its basis label was blank, and one earnings print logged under two estimated dates counted as two bets.

Run: .venv/bin/python -m tools.test_data_cleaning
"""
from __future__ import annotations

import csv
import os
import tempfile

from tools import basis_check as bc
from tools import forward_test as ft


def _ok(cond, msg):
    print(("  PASS " if cond else "  FAIL ") + msg)
    return bool(cond)


def test_dedup_collapses_drifting_dates():
    """one print logged under dates a few days apart is one bet; the latest date's row is kept"""
    bets = [{"ticker": "NKE", "earnings_date": "2026-06-24", "outcome": "eps_beat", "id": 1},
            {"ticker": "NKE", "earnings_date": "2026-06-30", "outcome": "eps_beat", "id": 2},
            {"ticker": "NKE", "earnings_date": "2026-09-28", "outcome": "eps_strike", "id": 3},
            {"ticker": "NKE", "earnings_date": "2026-10-01", "outcome": "eps_beat", "id": 4},
            {"ticker": "GME", "earnings_date": "2026-12-07", "outcome": "eps_beat", "id": 5}]
    out = sorted(b["id"] for b in ft._dedup_events(bets))
    return _ok(out == [2, 4, 5], f"kept {out}, expected [2, 4, 5]")


def test_dedup_keeps_separate_quarters_and_old_preference():
    """prints a quarter apart stay separate; on one date eps_beat is still preferred over eps_strike"""
    bets = [{"ticker": "X", "earnings_date": "2026-08-01", "outcome": "eps_strike", "id": 1},
            {"ticker": "X", "earnings_date": "2026-08-01", "outcome": "eps_beat", "id": 2},
            {"ticker": "X", "earnings_date": "2026-11-01", "outcome": "eps_beat", "id": 3},
            {"ticker": "Y", "earnings_date": "", "outcome": "eps_beat", "id": 4}]
    out = sorted(b["id"] for b in ft._dedup_events(bets))
    return _ok(out == [2, 3, 4], f"kept {out}, expected [2, 3, 4]")


def test_blank_basis_uses_polymarket_checked_override():
    """a blank-labelled row takes the checked basis; a row's own label always wins"""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "o.csv")
        with open(path, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=bc.FIELDS)
            w.writeheader()
            w.writerow({"ticker": "CBRE", "earnings_date": "2026-10-22", "contract_strike": "2.01", "eps_basis": "gaap",
                        "slug": "cbre-quarterly-earnings-gaap-eps-10-22-2026-2pt01", "checked_at": "x"})
        saved = ft._BASIS_OVERRIDES
        ft._BASIS_OVERRIDES = bc.load_overrides(path)
        try:
            a = ft.eps_basis({"ticker": "CBRE", "earnings_date": "2026-10-22", "contract_strike": "2.010", "eps_basis": ""})
            b = ft.eps_basis({"ticker": "CBRE", "earnings_date": "2026-10-22", "contract_strike": "2.01", "eps_basis": "non_gaap"})
            c = ft.eps_basis({"ticker": "CBRE", "earnings_date": "2026-10-22", "contract_strike": "2.50", "eps_basis": ""})
            e = ft.eps_basis({"ticker": "CBRE", "earnings_date": "2026-10-27", "contract_strike": "2.01", "eps_basis": ""})
            g = ft.eps_basis({"ticker": "CBRE", "earnings_date": "2027-01-22", "contract_strike": "2.01", "eps_basis": ""})
        finally:
            ft._BASIS_OVERRIDES = saved
    return all([_ok(a == "gaap", f"blank label -> override 'gaap' (got {a!r})"),
                _ok(b == "non_gaap", f"own label wins (got {b!r})"),
                _ok(c == "", f"other strike stays unknown (got {c!r})"),
                _ok(e == "gaap", f"same strike, date drifted 5 days -> same market (got {e!r})"),
                _ok(g == "", f"same strike a quarter later is a different market (got {g!r})")])


def test_lookup_tries_adjusted_first_and_reports_gaap_only_when_alone():
    """the basis comes from which Polymarket market exists at that strike and date"""
    only_gaap = lambda slug: [{"id": 1}] if "-gaap-eps-" in slug else []
    both = lambda slug: [{"id": 1}]
    none = lambda slug: []
    r1 = bc.lookup("TXN", "2026-10-21", 2.44, get=only_gaap)
    r2 = bc.lookup("TXN", "2026-10-21", 2.44, get=both)
    r3 = bc.lookup("TXN", "2026-10-21", 2.44, get=none)
    return all([_ok(r1 == ("gaap", "txn-quarterly-earnings-gaap-eps-10-21-2026-2pt44"), f"GAAP only -> {r1}"),
                _ok(r2 and r2[0] == "non_gaap", f"both exist -> adjusted ({r2})"),
                _ok(r3 is None, "no market -> None")])


def test_bet_logged_after_its_report_is_not_scored():
    """a bet logged on a later day than its report could know the result; same day or earlier is kept"""
    late = {"logged_at": "2026-08-03T08:06:50", "earnings_date": "2026-07-30"}
    same = {"logged_at": "2026-07-30T08:00:00", "earnings_date": "2026-07-30"}
    early = {"logged_at": "2026-07-28T23:00:00", "earnings_date": "2026-07-30"}
    blank = {"logged_at": "", "earnings_date": "2026-07-30"}
    return all([_ok(ft.logged_after_report(late), "logged 4 days after the report -> excluded"),
                _ok(not ft.logged_after_report(same), "report day -> kept"),
                _ok(not ft.logged_after_report(early), "before -> kept"),
                _ok(not ft.logged_after_report(blank), "no timestamp -> not judged here")])


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    print(f"scored-bet data cleaning — {len(tests)} regression tests\n")
    results = []
    for t in tests:
        print(f"{t.__name__}  ({(t.__doc__ or '').strip().splitlines()[0]})")
        results.append(bool(t()))
        print()
    passed = sum(results)
    print(f"{passed}/{len(results)} test groups passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
