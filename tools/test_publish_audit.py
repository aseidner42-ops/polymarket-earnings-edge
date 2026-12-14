"""Tests for tools/publish_audit.py: every check must be able to FAIL, and missing evidence must never PASS.

Run: .venv/bin/python -m tools.test_publish_audit
"""
from __future__ import annotations

from tools import publish_audit as pa

LINE = ("| Forecasts | **No evidence it does.** Brier **0.1656** vs market **0.1636**, n = 313 resolved bets, out of sample. "
        "Gap −0.0019, block-bootstrap 95% CI **[−0.024, +0.020]**: in about 56% |\n"
        "| Makes money | **No.** Realised P&L **−0.037/$1**, 95% CI [−0.24, +0.19], n = 310 |\n")
GAP = {"status": "ok", "n": 313, "model_brier": 0.16557, "market_brier": 0.16362, "gap": -0.00195, "ci_low": -0.0242,
       "ci_high": 0.0196}


def _ok(cond, msg):
    print(("  PASS " if cond else "  FAIL ") + msg)
    return bool(cond)


def test_headline():
    """matching numbers pass; stale numbers warn; a changed significance verdict fails; no claim line skips"""
    r = [pa.check_headline(LINE, GAP)["status"],
         pa.check_headline(LINE, {**GAP, "n": 330, "gap": 0.004})["status"],
         pa.check_headline(LINE, {**GAP, "ci_low": 0.001, "ci_high": 0.03, "gap": 0.015})["status"],
         pa.check_headline("no numbers here", GAP)["status"]]
    return _ok(r == ["PASS", "WARN", "FAIL", "SKIP"], f"got {r}")


def test_pnl():
    """same P&L passes; drift warns; a sign flip fails"""
    r = [pa.check_pnl(LINE, {"realized_pnl_per_$1": -0.037, "pnl_n": 310})["status"],
         pa.check_pnl(LINE, {"realized_pnl_per_$1": -0.050, "pnl_n": 320})["status"],
         pa.check_pnl(LINE, {"realized_pnl_per_$1": 0.020, "pnl_n": 320})["status"]]
    return _ok(r == ["PASS", "WARN", "FAIL"], f"got {r}")


def test_lookahead():
    """a bet logged after its report fails; same-day warns; all-before passes"""
    before = {"ticker": "A", "earnings_date": "2026-10-10", "logged_at": "2026-10-08T09:00:00"}
    same = {"ticker": "B", "earnings_date": "2026-10-10", "logged_at": "2026-10-10T08:00:00"}
    after = {"ticker": "C", "earnings_date": "2026-10-10", "logged_at": "2026-10-12T08:00:00"}
    r = [pa.check_lookahead([before])["status"], pa.check_lookahead([before, same])["status"],
         pa.check_lookahead([before, same, after])["status"]]
    return _ok(r == ["PASS", "WARN", "FAIL"], f"got {r}")


def test_hypotheses_and_trials():
    """an unnamed pre-registered hypothesis fails; a missing trial count warns; no registry skips"""
    hyp = {"pre_registered": [{"id": "favorite_zone_v1"}, {"id": "secret_thing_v1"}],
           "trial_log": {"running_total_subgroup_trials": 38}}
    readme = "the favourite zone needs years. We ran 38 subgroup trials."
    r = [pa.check_hypotheses(readme, hyp)["status"], pa.check_hypotheses(readme, {"pre_registered": [{"id": "favorite_zone_v1"}]})["status"],
         pa.check_trials(readme, hyp)["status"], pa.check_trials("nothing", hyp)["status"], pa.check_hypotheses(readme, None)["status"]]
    return _ok(r == ["FAIL", "PASS", "PASS", "WARN", "SKIP"], f"got {r}")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    print(f"publish audit — {len(tests)} regression tests\n")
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
