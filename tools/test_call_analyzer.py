"""Tests for tools/call_analyzer.py (earnings-call analyzer v2).

Run: .venv/bin/python -m tools.test_call_analyzer
"""
from __future__ import annotations

from datetime import datetime, timedelta

from tools import call_analyzer as CA

LM = {"negative": frozenset({"decline", "weak", "loss"}), "positive": frozenset({"strong", "growth"}),
      "uncertainty": frozenset({"uncertain", "may", "risk"})}
NEUTRAL = " ".join(["revenue was in line with plan"] * 100)       # 600 neutral words


def _check(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    return bool(cond)


def _call(ans_text="We are fine.", q_text="How was the quarter?", n_qa=4):
    turns = [{"speaker": "Operator", "text": "Welcome."},
             {"speaker": "CEO Jane", "text": NEUTRAL + " We expect strong growth next year."},
             {"speaker": "Operator", "text": "We will now take questions."}]
    for i in range(n_qa):
        if i:
            turns.append({"speaker": "Operator", "text": f"Next question from Analyst {i}."})
        turns.append({"speaker": f"Analyst {i}", "text": q_text + " " + " ".join(["detail"] * 40)})
        turns.append({"speaker": "CEO Jane", "text": ans_text + " " + " ".join(["detail"] * 40)})
    return turns


def test_qa_only_executive_is_management():
    """An executive who speaks only in Q&A (never introduced by the operator) is management."""
    t = _call(ans_text="Answer.")
    t.insert(5, {"speaker": "Division Head Bob", "text": "Our segment is weak. " + "detail " * 40})
    s = CA.split_sections(t)
    ok = _check("not counted as an analyst", not any("Our segment" in q for q in s["an_q"]))
    ok &= _check("counted as a management answer", any("Our segment" in a for a in s["mgmt_ans"]))
    return ok


def test_sections():
    """Presentation, management answers and analyst questions land in separate buckets."""
    s = CA.split_sections(_call(ans_text="Answer here.", q_text="Question here?"))
    ok = _check("presentation has the CEO's prepared remarks", any("expect strong growth" in t for t in s["mgmt_pres"]))
    ok &= _check("answers are management Q&A only", len(s["mgmt_ans"]) == 4 and all("Answer here" in t for t in s["mgmt_ans"]))
    ok &= _check("questions are analysts only", len(s["an_q"]) == 4 and all("Question here" in t for t in s["an_q"]))
    return ok


def test_titles_win():
    """With titles, an analyst is an analyst wherever they speak."""
    turns = [{"speaker": "A", "title": "Analyst", "content": "weak?"}, {"speaker": "B", "title": "CFO", "content": "ok"},
             {"speaker": "Operator", "title": "Operator", "content": "next question"},
             {"speaker": "B", "title": "CFO", "content": "fine"}]
    s = CA.split_sections(turns)
    return _check("analyst goes to questions", s["an_q"] == ["weak?"] and s["mgmt_pres"] == ["ok"] and s["mgmt_ans"] == ["fine"])


def test_nonanswers():
    """Non-answer phrases are counted per management answer; curly apostrophes count too."""
    m = CA.analyze(_call(ans_text="We don\u2019t break out that number."), LM)
    ok = _check("all 4 answers are non-answers", m["nonanswer_rate"] == 1.0)
    m2 = CA.analyze(_call(ans_text="Margins were 40 percent."), LM)
    ok &= _check("plain answers are not", m2["nonanswer_rate"] == 0.0)
    return ok


def test_analyst_tone_separate():
    """Negative analyst questions move analyst negativity, not management negativity."""
    m = CA.analyze(_call(q_text="Why so weak and why the loss and decline?"), LM)
    ok = _check("analyst negativity > 0", (m["an_neg"] or 0) > 0)
    ok &= _check("management answers unaffected", m["mgmt_neg_ans"] == 0.0)
    return ok


def test_forward_looking_tone_needs_enough_sentences():
    """Forward-looking tone needs at least 5 forward-looking sentences."""
    m = CA.analyze(_call(), LM)
    ok = _check("one FLS sentence -> None", m["fls_tone"] is None)
    t = _call(ans_text="We expect strong growth. We anticipate strong demand. Our outlook is strong. "
                       "Going forward growth. We will grow.")
    m2 = CA.analyze(t, LM)
    ok &= _check("enough FLS sentences -> positive tone", (m2["fls_tone"] or 0) > 0)
    return ok


def test_vs_history_uses_only_earlier_calls():
    """History excludes the current and later calls, and needs 2+ earlier calls."""
    d0 = datetime(2024, 1, 1)
    mk = lambda days, v: {"date": d0 + timedelta(days=days), **{f: v for f in CA.FEATURES}}
    curr = mk(0, 0.05)
    hist = [mk(-91, 0.01), mk(-182, 0.03), mk(91, 9.0), mk(0, 9.0)]
    d = CA.vs_history(curr, hist)
    ok = _check("diff vs mean of the two earlier calls = 0.03", abs(d["mgmt_unc_vs_hist"] - 0.03) < 1e-12)
    ok &= _check("one earlier call -> None", CA.vs_history(curr, [mk(-91, 0.01)])["mgmt_unc_vs_hist"] is None)
    ok &= _check("too old -> ignored", CA.vs_history(curr, [mk(-500, 0.01), mk(-600, 0.01)])["mgmt_unc_vs_hist"] is None)
    return ok


def test_embedding_chunks():
    """Chunks skip the operator, drop boilerplate and respect the cap."""
    turns = [{"speaker": "Operator", "text": "operator words " * 50},
             {"speaker": "CEO", "text": "These are forward-looking statements. " + "word " * 1000}]
    ch = CA.chunks_for_embedding(turns, words=200, max_chunks=3)
    ok = _check("3 chunks max", len(ch) == 3 and all(len(c.split()) == 200 for c in ch))
    ok &= _check("no operator or boilerplate text", not any("operator" in c or "forward-looking" in c for c in ch))
    return ok


def test_report_is_descriptive():
    """The report states it is not a forecast and handles missing readings."""
    m = CA.analyze(_call(), LM)
    r = CA.report("TEST", "2026Q3", m, {})
    return _check("says not a forecast", "not a forecast" in r and "TEST 2026Q3" in r)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    print(f"call_analyzer — {len(tests)} tests\n")
    res = []
    for t in tests:
        print(t.__name__)
        res.append(bool(t()))
    print(f"\n{sum(res)}/{len(res)} test groups passed")
    return 0 if all(res) else 1


if __name__ == "__main__":
    raise SystemExit(main())
