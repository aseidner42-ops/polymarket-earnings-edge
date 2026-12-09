"""Tests for tools/call_tone.py (earnings-call management negativity).

Run: .venv/bin/python -m tools.test_call_tone
"""
from __future__ import annotations

from datetime import datetime

from tools import call_tone as CT

NEG = frozenset({"decline", "weak", "loss"})
FILLER = " ".join(["revenue grew in the quarter"] * 120)  # 600 neutral words


def _check(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    return bool(cond)


def test_roles_without_titles():
    """Analyst questions and the operator never count as management."""
    turns = [
        {"speaker": "Operator", "text": "Welcome to the call."},
        {"speaker": "Jane CEO", "text": "We had a good quarter."},
        {"speaker": "Bob CFO", "text": "Margins improved."},
        {"speaker": "Operator", "text": "We will now begin the question-and-answer session."},
        {"speaker": "Ann Analyst", "text": "Why was demand weak and the loss so large?"},
        {"speaker": "Jane CEO", "text": "We see no decline."},
    ]
    m = CT.management_text(turns)
    ok = _check("analyst text excluded", not any("Why was demand" in t for t in m))
    ok &= _check("management answers in Q&A included", any("no decline" in t for t in m))
    ok &= _check("operator excluded", not any("Welcome" in t for t in m))
    return ok


def test_roles_with_titles():
    """With titles, the title decides (an analyst who speaks early is still an analyst)."""
    turns = [
        {"speaker": "X", "title": "Analyst", "content": "weak weak weak"},
        {"speaker": "Y", "title": "CEO", "content": "fine"},
        {"speaker": "Operator", "title": "Operator", "content": "next question"},
    ]
    m = CT.management_text(turns)
    return _check("only the CEO counts", m == ["fine"])


def test_boilerplate_and_min_words():
    """Safe-harbor sentences are dropped; short calls give no reading."""
    text = "These forward-looking statements involve loss and decline risks. " + FILLER
    r = CT.negativity([text], NEG)
    ok = _check("boilerplate negatives not counted", r["neg_words"] == 0)
    ok &= _check("enough words gives a reading", r["neg"] == 0.0)
    short = CT.negativity(["weak loss decline"], NEG)
    ok &= _check("under 500 words gives None", short["neg"] is None)
    return ok


def test_negativity_fraction():
    """Fraction = negative words / all management words."""
    r = CT.negativity([FILLER + " weak loss"], NEG)
    return _check("2 of 602 words", abs(r["neg"] - 2 / 602) < 1e-12 and r["words"] == 602)


def test_tone_change_gap_rule():
    """Change only between consecutive calls (45-140 days apart)."""
    a = {"date": datetime(2024, 1, 30), "neg": 0.010}
    b = {"date": datetime(2024, 4, 30), "neg": 0.014}
    far = {"date": datetime(2024, 12, 30), "neg": 0.014}
    ok = _check("consecutive: +0.004", abs(CT.tone_change(b, a) - 0.004) < 1e-12)
    ok &= _check("gap too long: None", CT.tone_change(far, a) is None)
    ok &= _check("missing prev: None", CT.tone_change(b, None) is None)
    return ok


def test_real_lm_dictionary_loads():
    """The repo's Loughran-McDonald list is present (a missing file would silently give 0)."""
    from tools.signals import _lm
    lm = _lm() or {}
    return _check("LM negative list has words", len(lm.get("negative", ())) > 1000)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    print(f"call_tone — {len(tests)} tests\n")
    res = []
    for t in tests:
        print(t.__name__)
        res.append(bool(t()))
    print(f"\n{sum(res)}/{len(res)} test groups passed")
    return 0 if all(res) else 1


if __name__ == "__main__":
    raise SystemExit(main())
