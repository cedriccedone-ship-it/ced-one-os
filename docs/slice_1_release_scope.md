# Slice 1A + 1B release scope

Base release: `72f1744977d2152bffeca220387f8d1e2555b0b7`.
This list records the intended combined release, not approval to commit or push.

## Exact intended files

Slice 1A (CSV importer dependency and JSON/CSV integration coverage):

- `src/ced_one/business_divisions/trading/historical_market_data.py`
- `tests/test_historical_market_data.py`
- `tests/test_trading_intelligence.py`

Slice 1B (local preparation and the practical mission interface):

- `src/ced_one/business_divisions/trading/intelligence.py`
- `src/ced_one/communication/intelligence_cli.py`
- `tests/test_practical_mission.py`
- `docs/core_intelligence.md`
- `docs/slice_1_release_scope.md`

The provider, Core planner, Mission Control, TradingAnalysisWorkflow, independent
verifier, archive owner and strategy/risk rules are reused without modification.
There is no new model, execution authority or strategy parameter change.

## Existing local changes excluded from the release

Preserve these five paths separately; do not stage them with this slice:

- `docs/system_architecture.md`
- `src/ced_one/business_divisions/trading/xauusd_reference_trade_management_experiment.py`
- `scripts/historical_year_phases.py`
- `scripts/local_historical_year_backtest.py`
- `src/ced_one/specialists/Ced-0ne 23-11`

Original datasets, profiles, year plans, scan batches/checkpoints, live-test
databases and reproducibility archives are also outside this release scope.

## Validation and release boundary

Slice 1A passed 355 focused tests in an isolated copy of the base release with
only its three intended files overlaid. This is historical Slice 1A evidence.
Slice 1B adds offline preparation, consent, native mission and readback tests;
its focused validation is separate from the final combined release gate.

Slice 1B focused validation on 2026-12-01:

- 54 new offline cases passed, including six complete JSON/CSV missions with
  a technical setup, `NO_TRADE` or `UNKNOWN`/`INCOMPLETE` outcome and readback.
- 219 existing focused cases passed sequentially in 198.16 seconds: importer,
  Trading bridge, Core Intelligence, provider diagnostics, analysis mission/CLI,
  market selection and causal hardening. No full regression suite was run.
- One new CLI assertion initially expected a cancellation message that the existing
  interface does not print. It was corrected to verify the archived `CANCELLED`
  state and passed; no production workaround was made for that assertion.
- AST parsing, diff whitespace checks, CLI help and scoped credential-signature /
  machine-path checks passed. These checks do not replace the full release gate.
- SHA256 comparison across 3,383 baseline files found only the three intended
  existing Slice 1B files changed. The two new Slice 1B files are listed above.
  All Slice 1A files, five excluded changes, original research inputs, both scan
  output inventories and reproducibility archive contents were preserved.
- No paid calls, annual scans, commits, staging or pushes were performed.

The final gate must validate the exact eight-file overlay in an isolated checkout,
including required static, secrets, focused, full sequential regression, integrity,
governance and authorization checks. Recheck the staged diff and exact upstream
before any future commit/push. No release approval follows from focused tests alone.
A paid end-to-end live acceptance test with the intended real data/profile remains
separate from offline implementation validation.
