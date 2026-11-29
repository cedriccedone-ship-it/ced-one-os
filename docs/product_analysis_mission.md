# Bounded CED-One analysis mission

This product capability takes one declared XAUUSD analysis goal through the
official `CoreMissionControlService.handle_mission()` entrypoint. It preserves
the goal, economic evaluation time, source binding, constraints and success
criteria, produces a six-stage plan, dispatches each stage through the existing
Mission Control service, verifies the result and archives the parent and child
missions. The CLI is an interface to that service, not a separate execution path.

This is a deterministic first implementation of the stated product mission.
The original extended blueprint is not verified available. The rules and bounds
below are explicit new implementation decisions, not reconstructed original
requirements. They do not establish general AI autonomy, a trading edge or a
complete financial Risk & Execution Gate.

## Execution and authority

The fixed dependency chain is:

`facts → interpret → select → assess → verify → report`

Each stage uses a registered deterministic software capability and the existing
default-deny policy, authorization, contract validation and audit pipeline.
There are no model-driven specialists or model calls in this workflow. Names
such as `analysis_verifier` describe software roles, not autonomous AI agents.

The host must explicitly opt in with `--allow-analysis`; intake text and historical
records cannot grant permission. Without that flag, an otherwise valid mission
reaches the default-deny policy. Its rejected attempt can still be archived.
All financial, broker and order-execution authorities remain false. Analysis
permission and successful analysis are not trade approval.

The analysis is deliberately bounded:

- One historical economic time `T`, one XAUUSD mission, no batch or annual loop.
- At most 512 supplied candles per timeframe.
- Native assessment at most 180 elapsed minutes after its configured founding start.
- One or two explicitly registered directional profiles for existing Strategy #1.
- Setup ordinals zero through three; native parameters remain explicitly supplied.
- Primary sequence H4, H1, M15, M5, M1. D1/M30 require explicit host opt-in and remain supplemental.

Those bounds limit work; they are not a promised wall-clock timeout. The verifier
reconstructs facts from original raw input, and native validators can reconstruct
strategy assessments. The workflow therefore performs more than one native
analysis internally. It should not be used as a benchmark or an annual scanner.

## Input files

The CLI consumes three separate JSON files. It does not rewrite them. Duplicate
object keys and non-finite numbers are rejected. Intake/profile files are limited
to 64 KiB each and the histories JSON to 8 MiB, in addition to the native candle bounds.

An intake has exactly these fields; replace the digest placeholder with the
calculated SHA256 described below:

```json
{
  "user_goal": "Analyseer XAUUSD op T, beoordeel strategiegeschiktheid en verklaar het besluit.",
  "context": {"purpose": "bounded historical research"},
  "symbol": "XAUUSD",
  "evaluation_time": "2025-06-03T00:31:00Z",
  "data_source": {
    "id": "my-explicit-source-at-T",
    "sha256": "REPLACE_WITH_64_HEXADECIMAL_CHARACTERS"
  },
  "constraints": ["ANALYSIS_ONLY", "NO_BROKER_ORDERS", "NO_STRATEGY_CHANGES"],
  "desired_output": "EXPLAINED_ANALYSIS",
  "success_criteria": [
    "causal_evidence_bound",
    "interpretation_verified",
    "selection_verified",
    "decision_verified",
    "result_archived",
    "market_evidence_sufficient"
  ],
  "allowed_authorities": {
    "analysis": true,
    "execution": false,
    "trade": false,
    "broker_orders": false,
    "risk_override": false
  }
}
```

All six success criteria are required by this product template. Missing fields
produce `NEEDS_CLARIFICATION`; invalid/unsupported fields produce `REJECTED`.
The free-text goal is retained, not interpreted by a language model. The
`context` object is annotation and cannot replace routing, policy or parameters.

`histories.json` is an object with mandatory H4, H1, M15, M5 and M1 keys. Each
value is a list of candles with exactly `timestamp`, `open`, `high`, `low`, `close`.
For example, a candle is:

```json
{"timestamp":"2025-06-03T00:30:00Z","open":3300.0,"high":3301.0,"low":3299.0,"close":3300.5}
```

Timestamps denote candle opening times. Native owners admit only completed
candles at `T`. Supply original histories covering the registered profile's
history starts, in their original chronological order; do not fill gaps or
invent extra observations. An explicitly missing timeframe must be represented
by `[]`, which can lead to `UNKNOWN`. D1/M30 keys may only be supplied together
with their corresponding `--supplemental-timeframe` flags.

The SHA256 binds the canonical prepared payload, **not the JSON file bytes**:

```python
{
    "symbol": "XAUUSD",
    "requested_evaluation_timestamp": "2025-06-03T00:31:00Z",
    "timeframe_histories": {
        "D1": [], "H4": [...], "H1": [...], "M30": [],
        "M15": [...], "M5": [...], "M1": [...]
    }
}
```

Canonicalization is `json.dumps(value, sort_keys=True, separators=(",", ":"),
allow_nan=False).encode()` followed by SHA256. The following read-only command
calculates it without starting a mission or changing any file. Use the same UTC
`T` and supplemental settings as the intake/run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B - <<'PY'
import json
from ced_one.core.application import digest
from ced_one.business_divisions.trading.analysis_mission import factual_input
with open("histories.json") as source:
    histories = json.load(source)
intake = {"symbol": "XAUUSD", "evaluation_time": "2025-06-03T00:31:00Z"}
print(digest(factual_input(intake, histories, supplemental_timeframes=())))
PY
```

`profiles.json` contains a list of one or two host-selected profiles. A profile
has exactly `strategy_definition`, `setup_ordinal` and
`entry_validity_duration_seconds`. This concrete shape is accepted by the native
normalizer; its example domain must be matched by the supplied histories:

```json
[
  {
    "strategy_definition": {
      "contract": "trading.xauusd_causal_liquidity_reversal.definition.v0.2",
      "strategy_id": "xauusd_causal_liquidity_reversal",
      "strategy_version": "0.2",
      "rule_version": "revision_2.1",
      "instrument": "XAUUSD",
      "direction": "LONG",
      "configuration": {
        "history_starts": {
          "H4": "2025-05-30T00:00:00Z",
          "H1": "2025-06-02T00:00:00Z",
          "M15": "2025-06-02T18:00:00Z",
          "M5": "2025-06-02T22:00:00Z",
          "M1": "2025-06-02T23:36:00Z"
        },
        "founding_start": "2025-06-03T00:00:00Z",
        "founding_end": "2025-06-03T01:00:00Z",
        "windows_seconds": {"E1": 1800, "R1": 900, "K1": 900, "RT1": 900, "T1": 300},
        "order_block": {},
        "liquidity": {},
        "displacement": {},
        "fvg": {}
      }
    },
    "setup_ordinal": 0,
    "entry_validity_duration_seconds": 120
  }
]
```

Empty nested detector configurations use their existing native defaults. This
example is a contract illustration, not a tuned parameter recommendation and not
a replacement for an existing research profile. No example promises a candidate.
The configured native history must remain within 512 candles at `T`.

## CLI

Run from the repository with its installed local environment. Choose an explicit
archive in an existing directory, separate from the completed year-scan output.
An invocation creates one parent mission and its governed children:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/local_analysis_mission.py run \
  --archive "$HOME/ced-one-analysis-missions.sqlite" \
  --intake intake.json --histories histories.json --profiles profiles.json \
  --allow-analysis
```

Add `--supplemental-timeframe D1 --supplemental-timeframe M30` only when the
histories file deliberately contains those sources. To attach one earlier
mission as historical context, add both exact values returned by an earlier run:

```bash
--previous-mission-id mission_EXACT_ID --previous-record-sha256 EXACT_RECORD_SHA256
```

This creates a new mission; it does not resume old execution or reuse permission.
Selected history retains source/time provenance and `current_validity:
NOT_ESTABLISHED`. Old conclusions do not become current market facts.

Read and discovery commands register no workflow executors or allow policy:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/local_analysis_mission.py history \
  --archive "$HOME/ced-one-analysis-missions.sqlite" --limit 10

PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/local_analysis_mission.py read \
  --archive "$HOME/ced-one-analysis-missions.sqlite" --mission-id mission_EXACT_ID
```

`history` optionally accepts `--source-id`; it searches at most the latest 200
Core mission records and returns at most 50 results. Reads validate native archive
integrity. The CLI refuses writable SQLite recovery and never creates a missing
archive for history/read. If recovery is needed, the read fails rather than
modifying storage.

Run prints JSON containing `mission_id`, the complete result and, when stored,
`record_sha256`. Exit code 0 means successful completion; 1 means a returned
mission failed its criteria or was rejected; 2 means input/CLI/archive error.
Read/history use 0 on success and 2 on error.

## Interpretation and decisions

The new market layer validates native source, envelope, context and composition
bindings and attributes claims to their original content identifiers and `T`.
It does not change native fact detectors or the original Strategy #1 rules.

- `TREND`: confirmed H4/H1 structures align without reported reversal conflict.
- `CORRECTION`: H1 opposes H4 while its completed close remains inside the relevant H4 swing anchor.
- `RANGE`: both H4/H1 have at least two confirmed highs and lows, LH/HL contraction,
  native compressed ranges and no reported structure break.
- `POSSIBLE_BREAKOUT`: H4 continuation break evidence with aligned H1.
- `UNKNOWN`: insufficient, stale, gapped or unresolved primary evidence, or conflicting structure.

The RANGE condition uses explicitly retained measured pivot relationships from
a completed native structure result; the native direction remains unresolved.
An unresolved direction by itself never becomes RANGE. Resolved H4/H1 direction
and current contiguous primary histories are conservative new product-layer
requirements, not added native Strategy #1 conditions. They can exclude native
assessments that the original annual scanner would have attempted.

H1 scenarios and invalidations are context hypotheses. M15/M5 show attributed
liquidity, displacement, orderblock and FVG observations, not an invented setup.
M1 provides data availability only until an eligible native strategy evaluates
its own entry conditions. D1/M30 cannot override the primary chain.

The selector has a detached host-owned registry. It uses explicit regime,
direction, source and configured-history requirements, never future returns.
`ELIGIBLE` records compatibility with the registered analysis requirements and
grants no permission. The existing Mission Control policy decides whether the
capability may execute.

The final research result distinguishes:

| Decision | Meaning |
|---|---|
| `STRATEGY_WITH_VALID_SETUP` | One eligible native strategy produces a verified technical candidate with entry availability exactly at `T`. |
| `ELIGIBLE_NO_ENTRY` | Eligibility holds but no valid entry exists at this point. |
| `NO_TRADE` | Every registered strategy has a proved incompatibility. |
| `UNKNOWN` | Evidence is insufficient or contradictory; no trading proposal. |

An UNKNOWN result fails `market_evidence_sufficient` and the outer mission is
incomplete/unsuccessful even if its technical verification and archival succeeded.
The result never represents a broker order or accountwide risk approval.

Verification is a separate governed stage that reconstructs facts from raw input
and validates interpretation, selection and native assessment/candidate bindings.
It uses the same native rules, not an independently implemented trading model.
SHA256 and reconstruction establish consistency, not independent authentication
of the historical market-data provider.

## Memory, learning and remaining scope

The existing SQLite archive stores typed, hashed mission records. Explicit
history selection attaches a bounded historical projection. Mission evaluation
records shortcomings and proposed improvements; proposals never change code,
strategy parameters, source data or authority automatically.

Not implemented by this capability: arbitrary-language goal understanding,
general dynamic planning, model-provider integrations, autonomous AI agents,
general personal memory, automatic tool discovery/adoption, validated additional
strategies, other business divisions, live execution or the complete accountwide
financial Risk & Execution Gate.

The previous XAUUSD annual scan, its datasets, plans and checkpoints remain
separate research artifacts. This implementation neither modifies nor resumes
them and does not establish their economic validity.

## Focused implementation validation

The first implementation was checked using synthetic data and temporary test
archives. No annual scan or historical dataset replay was executed.

| Test module | Validated cases | Evidence |
|---|---:|---|
| `test_core_mission.py` | 24 | Intake, clarification, deterministic plans, dependencies and success criteria. |
| `test_core_application.py` | 13 | Real Mission Control dispatch with tiny deterministic capabilities, denial, failures, archive errors and fresh historical continuation. |
| `test_market_regime_selection.py` | 23 | Native facts, five regimes, causal boundaries, stale/missing/gapped evidence, registry and eligibility. |
| `test_analysis_mission.py` | 17 | Real six-stage native workflow: current technical candidate, waiting, NO_TRADE, UNKNOWN, tampering and finite input bounds. |
| `test_analysis_mission_cli.py` | 9 | Default-deny CLI submission, byte-preserving historical reads and malformed-input rejection; native analysis forbidden in these tests. |

These are 86 distinct focused cases. The analysis module initially passed 16/17;
its elapsed-domain fixture violated native history rules before reaching the
intended product-bound check. The fixture was corrected and all five input-bound
cases passed on the focused rerun. No production behavior was changed for that
fixture correction. AST parsing passed for all eleven added Python files, and
`git diff --check` passed. The complete repository suite was not run.

Final read-only preservation checks matched all 97 originally sealed Python
sources and four research inputs. Both original output trees retained identical
file paths, sizes and modification times; their plans, reports and first batches
also retained their SHA256 values. The new source preservation archive was
reopened and every original source member checked against the old seal.

The annual runner seals the entire Python source map. Adding these product
modules enlarges that map, so the existing guard must reject resuming or verifying
the old sealed run from the current development tree even when its original
files remain byte-identical. Reproduction requires the separately preserved,
isolated 97-source snapshot and original input bindings described in
[the preservation instructions](../artifacts/reproducibility/README.md).
That artifact preserves the old source state; it does not authorize a new scan
or verification phase and must not be extracted over this development tree.
