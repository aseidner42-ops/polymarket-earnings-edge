"""Earnings-call tone: management negativity and its change between consecutive calls.

Evidence: Druz, Petzev, Wagner & Zeckhauser (FAJ 2020), 100,000 calls 2003-2016 — increases in
managerial negativity ("bleak tone changes") predict lower future earnings and larger analyst
forecast errors; analysts revise only about a third to half of what the tone change predicts
(Druz, Wagner & Zeckhauser 2015). Decreases in negativity only weakly predict the opposite.

Measure (frozen 2026-12-09 for the call_tone backtest; do not tune it against results):
  negativity = Loughran-McDonald NEGATIVE words / all words, over MANAGEMENT speech only
  (prepared remarks + answers; never analysts' questions or the operator), after dropping
  sentences containing "forward-looking", "safe harbor" or "non-GAAP" (boilerplate).
  tone change = negativity(call t) - negativity(call t-1), same company, calls 45-140 days apart.

Roles:
  * With speaker titles (Alpha Vantage): "Operator" -> operator, title containing "analyst" ->
    analyst, everyone else -> management.
  * Without titles (Hugging Face dataset): Q&A starts at the first Operator turn that mentions
    questions after someone else has spoken; every non-operator speaker before that point is
    management; any other speaker who appears in Q&A is an analyst.

This module is pure (no network) so it can be unit-tested and reused by the live shadow log.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence

from tools.signals import _TOKEN, _lm

MIN_MGMT_WORDS = 500
MIN_GAP_DAYS, MAX_GAP_DAYS = 45, 140
_BOILERPLATE = ("forward-looking", "forward looking", "safe harbor", "non-gaap")
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
_QA_CUE = re.compile(r"question|q\s*&\s*a|queue", re.I)


def _turn_text(t: Dict[str, Any]) -> str:
    return str(t.get("text") or t.get("content") or "")


def _is_operator(t: Dict[str, Any]) -> bool:
    sp = str(t.get("speaker") or "").strip().lower()
    ti = str(t.get("title") or "").strip().lower()
    return sp == "operator" or ti == "operator"


def management_text(turns: Sequence[Dict[str, Any]]) -> List[str]:
    """Texts spoken by management (see module docstring for the role rules)."""
    turns = [t for t in (turns or []) if _turn_text(t).strip()]
    if not turns:
        return []
    has_titles = any(str(t.get("title") or "").strip() for t in turns)
    if has_titles:
        return [_turn_text(t) for t in turns
                if not _is_operator(t) and "analyst" not in str(t.get("title") or "").lower()]
    qa_start = len(turns)
    seen_other = False
    for i, t in enumerate(turns):
        if _is_operator(t):
            if seen_other and _QA_CUE.search(_turn_text(t)):
                qa_start = i
                break
        else:
            seen_other = True
    mgmt = {str(t.get("speaker") or "") for t in turns[:qa_start] if not _is_operator(t)}
    return [_turn_text(t) for t in turns if not _is_operator(t) and str(t.get("speaker") or "") in mgmt]


def _strip_boilerplate(text: str) -> str:
    return " ".join(s for s in _SENT_SPLIT.split(text)
                    if not any(b in s.lower() for b in _BOILERPLATE))


def negativity(texts: Iterable[str], neg_set: Optional[frozenset] = None) -> Dict[str, Any]:
    """{'neg': fraction or None, 'words': n, 'neg_words': k}. None below MIN_MGMT_WORDS."""
    if neg_set is None:
        lm = _lm() or {}
        neg_set = lm.get("negative", frozenset())
    words = neg = 0
    for tx in texts:
        for tok in _TOKEN.findall(_strip_boilerplate(tx).lower()):
            words += 1
            if tok in neg_set:
                neg += 1
    frac = (neg / words) if words >= MIN_MGMT_WORDS else None
    return {"neg": frac, "words": words, "neg_words": neg}


def call_negativity(turns: Sequence[Dict[str, Any]], neg_set: Optional[frozenset] = None) -> Dict[str, Any]:
    return negativity(management_text(turns), neg_set)


def tone_change(curr: Dict[str, Any], prev: Optional[Dict[str, Any]]) -> Optional[float]:
    """negativity(curr) - negativity(prev) in fraction units; None if either is missing or the
    calls are not consecutive (gap outside 45-140 days). Each dict: {'date': datetime, 'neg': float}."""
    if not prev or curr.get("neg") is None or prev.get("neg") is None:
        return None
    gap = (curr["date"] - prev["date"]).days
    if not (MIN_GAP_DAYS <= gap <= MAX_GAP_DAYS):
        return None
    return float(curr["neg"] - prev["neg"])


def as_date(x: Any) -> datetime:
    if isinstance(x, datetime):
        return x.replace(tzinfo=None)
    return datetime.fromisoformat(str(x)[:19].replace("T", " "))
