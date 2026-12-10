"""Earnings-call analyzer v2: what a call says, by section and speaker, vs the company's own history.

Built from the research summarized in the vault note "Polymarket - earnings call tone test plan"
(section "Version 2"). v1 (`tools/call_tone.py`, management negativity change) is kept unchanged
because its failed test must stay reproducible.

What it measures for one call (all pure, no network):
  mgmt_unc        LM uncertainty words / management words           (analysts under-use risk language)
  mgmt_neg_ans    LM negative words / words, management Q&A ANSWERS only   (Q&A is the informative part)
  an_neg, an_unc  LM negative / uncertainty share in ANALYST questions     (analyst tone is informative)
  fls_tone        (pos-neg)/(pos+neg+1) over management forward-looking sentences
  nonanswer_rate  share of management Q&A answers with an explicit non-answer phrase
                  (approximation of Gow, Larcker & Zakolyukina 2021; fixed phrase list below)
Then `vs_history` turns each into "this call minus the company's average over its previous 2-4
calls within 400 days" — the comparison that matters, because every management team has its own
baseline style.

`report()` renders a plain-language summary; `python -m tools.call_analyzer SYMBOL 2026Q3` fetches
the call and up to 4 earlier ones from Alpha Vantage (key in .env; 5 of the free 25 daily calls).

These are DESCRIPTIONS of the call. Whether they predict the next beat/miss is a separate,
pre-registered question (tools/backtest_call_analyzer.py); do not read the report as a forecast.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from tools.call_tone import _QA_CUE, _is_operator, _strip_boilerplate, _turn_text
from tools.signals import _TOKEN, _lm

MIN_WORDS = 500           # management words needed for a reading
MIN_SECTION_WORDS = 150   # words needed for a section-level reading (answers, questions)
HISTORY_MIN, HISTORY_MAX, HISTORY_DAYS = 2, 4, 400
FEATURES = ["mgmt_unc", "mgmt_neg_ans", "an_neg", "an_unc", "fls_tone", "nonanswer_rate"]

_SENT = re.compile(r"(?<=[.!?])\s+")
_FLS = re.compile(r"\b(expect|expects|expected|expecting|anticipate|anticipates|anticipated|outlook|"
                  r"guidance|forecast|forecasts|next quarter|next year|going forward|we will|"
                  r"we'll|plan to|plans to)\b", re.I)
# Fixed before any v2 result. Built on the published examples ("we do not disclose those numbers",
# "I can't give you any specifics", "I don't know"); an approximation, not their exact classifier.
NON_ANSWER_PHRASES = (
    "do not disclose", "don't disclose", "not disclosing", "can't give you", "cannot give you",
    "can't provide", "cannot provide", "won't provide", "not going to provide", "don't provide",
    "do not provide", "don't break out", "do not break out", "not going to break", "don't break that out",
    "not going to comment", "won't comment", "can't comment", "cannot comment", "decline to comment",
    "don't comment", "no comment", "too early to", "premature to", "not in a position to",
    "i don't know", "we don't know", "don't have that", "don't have the number", "not prepared to",
    "won't speculate", "not going to speculate", "don't want to speculate", "rather not",
    "don't guide", "do not guide", "don't give guidance", "do not give guidance",
    "not going to get into", "won't get into", "can't get into", "not going to go into",
)


def split_sections(turns: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    """{'mgmt_pres': [...], 'mgmt_ans': [...], 'an_q': [...]} texts, by the v1 role rules."""
    turns = [t for t in (turns or []) if _turn_text(t).strip()]
    out: Dict[str, List[str]] = {"mgmt_pres": [], "mgmt_ans": [], "an_q": []}
    if not turns:
        return out
    qa_start, seen = len(turns), False
    for i, t in enumerate(turns):
        if _is_operator(t):
            if seen and _QA_CUE.search(_turn_text(t)):
                qa_start = i
                break
        else:
            seen = True
    has_titles = any(str(t.get("title") or "").strip() for t in turns)
    mgmt_names = {str(t.get("speaker") or "") for t in turns[:qa_start] if not _is_operator(t)}
    # v2 amendment (before any v2 result): without titles, a non-presenter in Q&A is an analyst only
    # if the operator introduced them (spoke right after an operator turn); executives who only
    # answer in Q&A are management. v1's rule mislabeled them as analysts.
    introduced = {str(turns[i].get("speaker") or "") for i in range(max(qa_start, 1), len(turns))
                  if _is_operator(turns[i - 1]) and not _is_operator(turns[i])}
    for i, t in enumerate(turns):
        if _is_operator(t):
            continue
        sp = str(t.get("speaker") or "")
        if has_titles:
            is_analyst = "analyst" in str(t.get("title") or "").lower()
        else:
            is_analyst = i >= qa_start and sp not in mgmt_names and sp in introduced
        if is_analyst:
            out["an_q"].append(_turn_text(t))
        elif i < qa_start:
            out["mgmt_pres"].append(_turn_text(t))
        else:
            out["mgmt_ans"].append(_turn_text(t))
    return out


def _counts(texts: Sequence[str], lm: Dict[str, frozenset]) -> Dict[str, int]:
    neg, pos, unc = lm.get("negative", frozenset()), lm.get("positive", frozenset()), lm.get("uncertainty", frozenset())
    c = {"words": 0, "neg": 0, "pos": 0, "unc": 0}
    for tx in texts:
        for tok in _TOKEN.findall(_strip_boilerplate(tx).lower()):
            c["words"] += 1
            c["neg"] += tok in neg
            c["pos"] += tok in pos
            c["unc"] += tok in unc
    return c


def _share(c: Dict[str, int], key: str, min_words: int) -> Optional[float]:
    return c[key] / c["words"] if c["words"] >= min_words else None


def _fls_tone(texts: Sequence[str], lm: Dict[str, frozenset]) -> Optional[float]:
    pos_s, neg_s = lm.get("positive", frozenset()), lm.get("negative", frozenset())
    pos = neg = n_sent = 0
    for tx in texts:
        for s in _SENT.split(_strip_boilerplate(tx)):
            if not _FLS.search(s):
                continue
            n_sent += 1
            for tok in _TOKEN.findall(s.lower()):
                pos += tok in pos_s
                neg += tok in neg_s
    return (pos - neg) / (pos + neg + 1) if n_sent >= 5 else None


def _nonanswer_rate(answers: Sequence[str]) -> Optional[float]:
    if len(answers) < 3:
        return None
    hits = sum(1 for a in answers if any(p in a.lower().replace("’", "'") for p in NON_ANSWER_PHRASES))
    return hits / len(answers)


def analyze(turns: Sequence[Dict[str, Any]], lm: Optional[Dict[str, frozenset]] = None) -> Dict[str, Any]:
    """Raw metrics for one call. Any metric without enough text is None."""
    lm = lm if lm is not None else (_lm() or {})
    sec = split_sections(turns)
    mg = _counts(sec["mgmt_pres"] + sec["mgmt_ans"], lm)
    ans = _counts(sec["mgmt_ans"], lm)
    an = _counts(sec["an_q"], lm)
    ok = mg["words"] >= MIN_WORDS
    return {
        "mgmt_words": mg["words"], "answer_words": ans["words"], "analyst_words": an["words"],
        "n_answers": len(sec["mgmt_ans"]), "n_questions": len(sec["an_q"]),
        "mgmt_unc": _share(mg, "unc", MIN_WORDS),
        "mgmt_neg": _share(mg, "neg", MIN_WORDS),
        "mgmt_neg_ans": _share(ans, "neg", MIN_SECTION_WORDS) if ok else None,
        "an_neg": _share(an, "neg", MIN_SECTION_WORDS) if ok else None,
        "an_unc": _share(an, "unc", MIN_SECTION_WORDS) if ok else None,
        "fls_tone": _fls_tone(sec["mgmt_pres"] + sec["mgmt_ans"], lm) if ok else None,
        "nonanswer_rate": _nonanswer_rate(sec["mgmt_ans"]) if ok else None,
    }


def vs_history(curr: Dict[str, Any], history: Sequence[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """Each FEATURE as (this call - mean of the company's previous calls).

    `curr` and each history item carry 'date' (datetime) plus the metrics. Uses only calls BEFORE
    curr, within HISTORY_DAYS, most recent HISTORY_MAX; needs HISTORY_MIN with a value."""
    prev = sorted((h for h in history if h["date"] < curr["date"]
                   and (curr["date"] - h["date"]).days <= HISTORY_DAYS),
                  key=lambda h: h["date"], reverse=True)[:HISTORY_MAX]
    out: Dict[str, Optional[float]] = {}
    for f in FEATURES:
        vals = [h[f] for h in prev if h.get(f) is not None]
        out[f + "_vs_hist"] = (curr[f] - sum(vals) / len(vals)) if curr.get(f) is not None and len(vals) >= HISTORY_MIN else None
    return out


def chunks_for_embedding(turns: Sequence[Dict[str, Any]], words: int = 200, max_chunks: int = 60) -> List[str]:
    """All non-operator speech, boilerplate removed, in `words`-word chunks (first `max_chunks`)."""
    toks: List[str] = []
    for t in turns or []:
        if not _is_operator(t):
            toks.extend(_strip_boilerplate(_turn_text(t)).split())
    return [" ".join(toks[i:i + words]) for i in range(0, min(len(toks), words * max_chunks), words)]


_LABELS = {
    "mgmt_unc": ("Management uncertainty language", "% of words", 100),
    "mgmt_neg_ans": ("Negative language in management's answers", "% of words", 100),
    "an_neg": ("Negative language in analysts' questions", "% of words", 100),
    "an_unc": ("Uncertainty in analysts' questions", "% of words", 100),
    "fls_tone": ("Tone of forward-looking statements", "on a -1 to +1 scale", 1),
    "nonanswer_rate": ("Questions management did not answer", "% of answers", 100),
}


def report(symbol: str, quarter: str, curr: Dict[str, Any], diffs: Dict[str, Optional[float]]) -> str:
    """Plain-language summary. Descriptive only; not a forecast."""
    lines = [f"{symbol} {quarter} earnings call: {curr['mgmt_words']:,} management words, "
             f"{curr['n_questions']} analyst questions, {curr['n_answers']} answers.",
             "Compared with this company's own previous calls (descriptive, not a forecast):"]
    for f in FEATURES:
        name, unit, scale = _LABELS[f]
        v, d = curr.get(f), diffs.get(f + "_vs_hist")
        pts = "points" if unit.startswith("%") else ""
        if v is None:
            lines.append(f"  - {name}: not enough text")
        elif d is None:
            lines.append(f"  - {name}: {v * scale:.2f} {unit} (too few earlier calls to compare)")
        else:
            lines.append(f"  - {name}: {v * scale:.2f} {unit}, {'+' if d >= 0 else ''}{d * scale:.2f} {pts} vs its usual".replace("  vs", " vs"))
    return "\n".join(lines)


def _fetch_av(symbol: str, quarter: str, key: str) -> List[Dict[str, Any]]:
    import json
    import urllib.request
    url = (f"https://www.alphavantage.co/query?function=EARNINGS_CALL_TRANSCRIPT&symbol={symbol}"
           f"&quarter={quarter}&apikey={key}")
    d = json.loads(urllib.request.urlopen(url, timeout=30).read())
    if not d.get("transcript") and any(k in d for k in ("Information", "Note")):
        raise RuntimeError(str(d)[:200])     # quota/plan message: not the same as "no call"
    return d.get("transcript") or []


def _prev_quarter(q: str) -> str:
    y, n = int(q[:4]), int(q[-1])
    return f"{y}Q{n - 1}" if n > 1 else f"{y - 1}Q4"


if __name__ == "__main__":
    import os
    import sys
    from datetime import datetime, timedelta
    if len(sys.argv) != 3:
        raise SystemExit("usage: python -m tools.call_analyzer SYMBOL 2026Q3   (fiscal quarter)")
    sym, q = sys.argv[1].upper(), sys.argv[2].upper()
    env = os.path.join(os.path.dirname(__file__), "..", ".env")
    key = next((l.split("=", 1)[1].strip() for l in open(env) if l.startswith("ALPHAVANTAGE_API_KEY=")), "")
    if not key:
        raise SystemExit("ALPHAVANTAGE_API_KEY missing from .env")
    turns = _fetch_av(sym, q, key)
    if not turns:
        raise SystemExit(f"No transcript for {sym} {q} on Alpha Vantage (check the fiscal-quarter label).")
    curr = {**analyze(turns), "date": datetime(2000, 1, 1) + timedelta(days=400)}
    hist, qq = [], q
    for k in range(HISTORY_MAX):         # quarters stand in for dates: about 91 days apart
        qq = _prev_quarter(qq)
        t = _fetch_av(sym, qq, key)
        if t:
            hist.append({**analyze(t), "date": curr["date"] - timedelta(days=91 * (k + 1))})
    print(report(sym, q, curr, vs_history(curr, hist)))
