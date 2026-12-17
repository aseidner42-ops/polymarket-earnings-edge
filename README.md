# Polymarket Earnings Edge

**Forecasts earnings contracts about as well as the market that prices them — Brier 0.1658
vs the market's 0.1649 over 314 resolved bets, out of sample; the market is slightly ahead and
the gap is not statistically significant (95% CI −0.022 to +0.021).
Does not make money: realised P&L −0.023/$1, and the spread is 3.1× the edge.
In October it reported a confirmed edge; I audited it, found it was five lucky rows, and
retracted it. In December a data audit found the scorecard had compared some bets against the
wrong question and counted some reports twice; with that fixed, the model's small lead is gone.**

<img src="docs/calibration-light.svg#gh-light-mode-only" width="620" alt="Calibration curve: the model's forecasts versus Polymarket's prices, over 314 resolved earnings bets">
<img src="docs/calibration-dark.svg#gh-dark-mode-only" width="620" alt="Calibration curve: the model's forecasts versus Polymarket's prices, over 314 resolved earnings bets">

→ **The retraction, in one page: [`CASE_STUDY.md`](CASE_STUDY.md)** — the most useful thing
in this repo.

A research system that tries to find mispriced earnings contracts on Polymarket — and, so
far, has mostly succeeded at proving that its own findings were wrong.

That is the honest summary, and it is the point of the project.

---

## The one-paragraph version

I built a model that estimates the probability a company beats its earnings consensus,
compares that to Polymarket's implied probability, and flags the gaps. In October it
reported a confirmed edge: **+0.394 per $1 over 351 bets, 95% CI [0.045, 0.744]**. Every
number was computed correctly. The conclusion was false. An audit found the result rested
on two double-counted rows and a pair of 3¢ longshot fills in books with no liquidity —
**the top 5 of 382 bets carried 89% of all profit.** I retracted it, rebuilt the validation
layer so the same class of error is caught automatically, and reset the evidence clock to
zero. What survived the audit was a small forecasting lead that did not make money; a
December data audit then showed that lead came from scoring errors, not the model.

---

## What is actually true, with numbers

| Claim | Status |
|---|---|
| Forecasts earnings outcomes better than the market price | **No evidence it does.** Brier **0.1658** vs market **0.1649**, n = 314 resolved bets, out of sample (corrected 2026-12-11 and 2026-12-14, see "got wrong"; refreshed 2026-12-17 as new bets resolved). Gap −0.0008, block-bootstrap 95% CI **[−0.022, +0.021]**: in about 52% of resamples the model is no better. Both beat the base-rate-only Brier of 0.1767 |
| Directional accuracy | 75% on the same 314 bets — but always guessing "beat" scores 77% (the base rate), so this is *not* the interesting number |
| Makes money | **No.** Realised P&L **−0.023/$1**, 95% CI [−0.23, +0.20], n = 311 |
| Could it *detect* an edge if one existed? | **Not yet.** At current payoff variance (SD 1.92), ~21,000 bets would be needed; ~2,400 if restricted to low-variance favourites — which the measured listing rate puts about **9 years** away |

1,654 forward predictions logged before the events, 1,504 resolved and scored after.

The Brier gap **moves as the sample grows, in both directions** — 0.0135 at n = 298,
0.0096 at n = 322, 0.0102 at n = 326, then −0.0019 at n = 313 once the scoring errors found
in December were removed, −0.0018 at n = 312 after a bet logged after its report was dropped, and −0.0008 at n = 314 as two more bets resolved (2026-12-17). An earlier version of this README called it
"shrinking", which was a trend drawn through two points; the next reading went the other
way. Until December the model's score was lower than the market's in every reading; on the
corrected data it is slightly higher (worse). It is not stable, and `tools/brier_gap.py` shows it is not distinguishable
from zero at this sample size (resampling whole tickers, because bets on one company are not
independent). It is the only forecasting claim the project has, and it is a lead, not a result.
Whatever the current figure is, it appears here, including when it is worse.

In the figure at the top, both curves sit above the diagonal: the model and the market
alike under-predict how often these outcomes occur. On the corrected data the market is
marginally closer overall; neither is well calibrated, and saying so matters more than which
curve is closer.

The gap between row 1 and row 3 is the whole story: **even a real calibration advantage over a
market is not the same as being able to profit from it.** The difference is spread, liquidity and
fillability, and this project is largely a record of learning exactly how much that costs.

---

## The retraction

Worth reading in full in [`notes/2026-11-03 Edge Confirmed — Retracted.md`](notes/). Three
independent defects, each sufficient on its own:

1. **Double-counted events.** One earnings print was logged under several outcome rows, so
   a single +28.39 longshot win was counted twice. That inflated the mean *and* faked the
   sample size — which is what made the confidence interval look tight.
2. **Disputed resolutions scored as clean wins.** Eight rows, mean +3.11/$1.
3. **Phantom prices.** The filter admitted "fills" at q = 0.030 paying 32:1, in books with
   no executable size. A $1 fill at 3¢ is fiction.

Corrected: **+0.337 → +0.003/$1**, P(mean ≤ 0) = 0.51. The edge was five lucky rows.

A later audit found a fourth, deeper problem: **the success criterion itself was
incapable.** "30 bets with a CI above zero" cannot distinguish a realistic 2.6% edge from
zero at this variance. The bar could only ever have been cleared by luck — and was.

---

## What the system does now

```
workflows/   plain-language SOPs           tools/   29 Python modules, ~8,000 lines
notes/       dated research notes          literature/  129 papers, indexed
config/      tunable weights               output/  the forward-test vault
```

**Forecasting** — 12 signals drawn from the accounting literature (standardised earnings
surprise, analyst-revision momentum, dispersion, accruals, Piotroski F-score,
pre-earnings price pressure), combined by a transparent logistic blend whose weights are
refit weekly out-of-sample and adopted only if they beat the incumbent on held-out data.

**Validation** (`tools/validation.py`) — a strategy-agnostic harness, with 19 regression
tests across it and the maker's scorer, where every gate is a past failure turned into a
rule:

- independence (one payoff per event)
- **a refusal is not a bet** (a blank side means the system declined; scoring it would
  invent the position)
- fillability (was there real size at a real price)
- price realism (pay the touch, never the mid)
- tail robustness (does the mean survive deleting its 5 best wins)
- **statistical power** (is this sample capable of answering the question at all)
- pre-registration (a rule must predate the data that scores it) and a trial counter,
  because twenty subgroup searches produce one "significant" result by chance (38 subgroup
  and setting trials are logged so far, in `output/hypotheses.json`)

**Live experiment** (`tools/maker.py`) — the current hypothesis is that we have been on the
wrong side of every trade. Measured on live books, the mean spread is **8¢** while the
documented edge is **2.6%** — *the spread is 3.1× the edge, and we pay it every time.* The
module posts fair-value quotes on paper and measures what would have filled, above all
whether fills arrive precisely when we are wrong. No orders are placed.

First measurement (2026-11-10): **fill rate 0.40, mean spread earned 6.79¢.** That number
only exists because the fill detector was broken in the direction that would have killed
the experiment — see below. The decisive test is adverse selection, at 1 resolved fill of
the 30 it needs.

---

## The next test, with the bar set in advance

One question decides whether this project has a path to money: **when a resting quote gets
filled, is it filled because we were wrong?** That is adverse selection, and it is the only
thing that separates earning a spread from being picked off by people who know more.

The criteria below were registered in `output/hypotheses.json` **before** the data existed,
and scoring only counts bets logged after registration. They are written here so they
cannot be quietly moved later.

**`maker_fill_v1` — paper market making, no orders placed**

| | |
|---|---|
| **Passes if** | ≥ 30 resolved fills **and** realised P&L 95% bootstrap CI-low > 0 **and** still positive after deleting the 5 best wins |
| **Fails if** | ≥ 30 resolved fills **and** 95% CI-high < 0 — filled precisely when wrong |
| **Progress** | **1 of 30 resolved fills.** 10 quotes, 4 filled, fill rate 0.40, mean spread earned 6.79¢ |
| **Expected to settle** | ~6–10 weeks at the measured quote rate |

A second hypothesis, `strike_gap_v1`, runs alongside it at **14 of 30**.

**What would make me abandon the whole approach:** if the maker is adversely selected, all
five routes to a money edge are exhausted — signal disagreements are anti-predictive, the
stock-trading pivot is dead (beat probability vs post-earnings return correlates +0.002),
the favourite zone needs ~9 years at the measured listing rate, and cross-venue arbitrage
against Kalshi turned out to have **no counterpart instrument at all** (all 25,000 open
Kalshi markets walked; zero company EPS contracts). That outcome gets written up the same
way the retraction was.

---

## Hard rules, enforced in code

- Never output a guaranteed yes/no — always a probability, a confidence, and the evidence
- Never auto-trade. Nothing here places an order
- Public data only
- Never rely on a single signal
- Always account for liquidity, spread, fees and resolution rules before calling anything
  an edge

---

## Things this project got wrong, on the record

Kept visible deliberately — they are the most informative part.

- **Claimed an edge that did not exist** (above), for eleven days
- **Published a forecasting lead built partly on scoring errors** (found in a data audit,
  2026-12-11). Rows logged before the contract text was parsed had no GAAP/adjusted label, so
  the rule that drops GAAP-EPS contracts never saw them: 85 rows priced on Polymarket's GAAP
  markets were scored against adjusted-EPS results — a different question, which made the
  market look wrong when it was not (CBRE: market 12% on GAAP EPS above $2.01; scored a miss for
  the market because adjusted EPS beat). Separately, 12 reports logged under two estimated
  dates a few days apart were counted as two bets each. The basis is now checked against
  Polymarket itself (`tools/basis_check.py`, corrections in `output/eps_basis_overrides.csv`,
  raw log untouched) and one report is one bet within 10 days. Brier gap +0.0014 (n = 374) →
  −0.0019 (n = 313); realised P&L +0.062 → −0.037/$1. The conclusion (no measurable edge) is
  unchanged; the small lead in the model's favour is gone. 34 strike contracts could not be
  matched to a Polymarket market and stay in, basis unknown
- **Scored a bet that was logged after its result was public** (found by the new pre-publication
  audit, 2026-12-14). MKTX reported on 2026-07-30; the bet was logged on 2026-08-03 and counted.
  Bets logged on a later day than their report are now left out of scoring (the raw log is
  untouched), and `tools/publish_audit.py` runs before every push: README numbers must match the
  scorer, logged predictions must be unchanged since they were committed, and no scored bet may
  postdate its report. Brier gap −0.0019 (n = 313) → −0.0018 (n = 312); realised P&L −0.037 →
  −0.034/$1. Conclusion unchanged. 86 bets were logged on the report day itself; release times
  found for 71 of them put at most 2 (PEP, CFG, 6 a.m. reports) after the release, and those stay
  in because the log has no time zone to prove it
- **Asserted a module "can't overfit"** when it was adaptively overfitting a reused
  validation split; deleted the claim, replaced the gate with a block-bootstrap test
- **Mispriced every GAAP contract** — ~22% of markets resolve on GAAP EPS while all our
  consensus data is non-GAAP. The mismatch produced a 49-point "edge" on UBER that was a
  unit error. Now refused outright rather than priced
- **Blamed the data before the code.** I reported that Kelly (2016) failed to replicate
  (+0.003, t = 0.33) and flagged it as *possibly* our implementation. It was our
  implementation: no announcement-timing alignment, no market adjustment, and the wrong
  variable. Rebuilt to spec over 1,796 events, the buying-pressure leg replicates at
  **t = 2.58**; the reversal leg does not. Half the mechanism is real — the half that
  would pay is the half we cannot find
- **Wrote the same bug into the replication harness.** Its verdict function checked the
  *sign* of each leg, not significance, and duly announced "both legs point the predicted
  way" off a reversal of −0.16% at **t = −0.23**. Caught and fixed. The instinct to accept
  a favourable sign got past me while I was actively building a tool to test for it
- **Scored refusals as bets.** Six scorers fell back to `side = row["side"] or ("YES" if
  model_prob >= q else "NO")`, inventing the side the system had *explicitly declined* to
  take. Three rows reading "nothing tradeable" were booked as real positions. Fixing it
  moved P&L from −0.029 to −0.033 — they were winners
- **Nearly killed a live experiment on a broken instrument.** The paper maker read 0 fills
  on 10 quotes, which is one of its registered kill conditions. The detector was a
  once-daily book snapshot that needed the ask to collapse across a 40¢ spread, and a real
  seller hitting our bid would leave no visible ask at all. Rebuilt on the price path:
  **0.00 → 0.40**. My first fix queried a parameter pair the endpoint answers with HTTP
  400 and silently did nothing; my second counted prices from *before the quote existed*
  and read 9 of 10. The honest number is 4 of 10
- **Chased an arbitrage that does not exist.** Cross-venue arb against Kalshi looked like
  the one route that escapes the sample-size problem. Walked all 25,000 open Kalshi
  markets: **zero company EPS contracts.** The 265 "earnings" series are markets on what
  a firm will *say* on its call; the apparent EPS matches were `eps` inside *Epstein*,
  *DeepSeek* and *Pepsi*. The route is not hard, it is empty
- **Expected earnings-call tone to help.** The research says executives who sound bleaker
  than last quarter precede lower earnings, and analysts underreact. Tested on 33,362 call
  transcripts with the rules frozen first: on 7,224 held-out reports (2022–2025) Brier went
  from 0.16041 to **0.16048** — no help, 95% CI [−0.00016, +0.00003]. The measure itself
  works (tone darkens after a miss: beat rate 69% vs 81%); the likely reason is that by the
  next report the consensus has already absorbed it. Large caps only. Closed in
  `output/hypotheses.json`
- **Built a better call analyzer; it passed, for the wrong reason.** Following newer research
  (read the Q&A separately, count dodged questions, weigh risk language, read the whole
  call's meaning with a language model), a second version passed its pre-set test on 6,961
  held-out reports: Brier 0.16049 → **0.15921**, CI [+0.00003, +0.0025] at the stricter
  bar for reusing the holdout. But every bit came from the language-model reading, and a
  check afterwards found that a company's own past beat rate does more on its own; on top
  of that, the call adds +0.0005 with a CI that includes zero. The likely reason: the model
  was recognising the company, which the live model already does. Not adopted; closed in
  `output/hypotheses.json`

---

## Running it

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
echo "FINNHUB_API_KEY=your_key" > .env        # Polymarket needs no key

.venv/bin/python -m tools.cli predict AAPL    # one company
.venv/bin/python -m tools.cli backtest        # calibration over history
.venv/bin/python -m tools.cli forward         # score the live vault
.venv/bin/python -m tools.cli serve           # local web app on :8000
.venv/bin/python -m tools.test_validation     # 11 regression tests (the harness)
.venv/bin/python -m tools.test_maker          # 8 regression tests (the maker's scorer)
.venv/bin/python -m tools.test_brier_gap      # 5 regression tests (the significance tool)
.venv/bin/python -m tools.brier_gap           # is the Brier gap vs the market real? (95% CI)
.venv/bin/python -c "from tools import maker; print(maker.daily())"   # paper maker cycle
.venv/bin/python -m tools.kelly_replication   # replicate the core paper (1,796 events)
.venv/bin/python -m tools.make_figures        # redraw the calibration figure
```

---

## License and scope

MIT — see [`LICENSE`](LICENSE). The code is free to use, copy and modify.

What is **not** transferable is the conclusion: this system has no demonstrated money
edge, and anyone reusing it should read ["What is actually true, with
numbers"](#what-is-actually-true-with-numbers) before pointing it at a market. Nothing
here places an order, and the research guard refuses to call anything tradeable while
realised P&L is not significantly positive.

---

## Why it is built this way

Probabilistic reasoning and deterministic execution are kept apart: markdown SOPs describe
*what* to do, Python modules do it, and the agent coordinating them never performs the
calculation itself. Five chained steps at 90% accuracy give you 59% — so anything that can
be made deterministic is.

The same instinct drives the validation layer. A research system that cannot reject its own
conclusions will eventually report whatever its author hoped to find. This one has rejected
most of them.
