# Slice 1D — strategy-independent specialist contracts

Baseline: `99b278be535bcfaa7c0a57006604a409836b6697`.
Development slice only; no release publication or second trading strategy.

## Existing owners and boundaries

`StrategyRegistry` remains the single Trading registration owner. Native causal
sources and factual envelopes, the six-step `TradingAnalysisWorkflow`, Core
Intelligence, Mission Control policy/runtime, and SQLite archiving are reused.
Registering a specialist neither registers a Mission Control execution capability
nor grants permission to run it. All assessment authority fields remain false.

The legacy top-down selector requires a market regime and H4 direction. Its
interpretation uses H4/H1 and all five Strategy #1 timeframes. Those are explicit
legacy compatibility rules, not strategy-neutral market facts. The old
`register()` and `register_strategy_one()` descriptor identities remain stable.

## Independent registration

Trusted host code supplies `SpecialistAdapter` to
`StrategyRegistry.register_specialist(adapter=..., profile=...)`:

- Specialist identity/version, adapter version, profile contract, and explicit
  evaluator/verifier identifiers.
- Native profile normalization and detached canonical profile SHA256 binding.
- Configuration SHA256 covering the complete normalized profile and requirements.
- Required native timeframes (including D1/M30/M1 if explicitly chosen), history
  starts, factual capabilities, and named assessment conditions.
- Separate native evaluator and verifier callbacks. Conflicting owners for the
  same specialist version and duplicate registrations are rejected.

No callback is imported from a user-controlled string or profile. These are
reviewed native host implementations, not a plugin sandbox. Hashes establish
content binding, not independent code authenticity or source authenticity.

Independent selection uses only the declared historical domain and native facts.
Missing evidence yields UNKNOWN; it cannot invoke the evaluator. Domains are
bounded to 512 closed candles per required timeframe. No H4/H1, direction,
regime, sweep, order-block, FVG or entry condition is implicitly added. Empty
fact requirements are allowed when a specialist explicitly uses candle sources.
Conditions are native-owner declarations, not executable expressions in a new
general planner; their meaning must be checked by the registered verifier.

`evaluate_specialist()` / `verify_specialist()` require the expected profile hash,
revalidate the bound configuration and causal bundle, and pass detached declared
sources/facts to the owner. Non-false or additional authority fields are rejected;
verification must return the Boolean `True`. Analysis results grant no trading
permission. These methods are native operations for the existing governed host,
not an alternative mission execution pipeline.

## Strategy #1 compatibility

`strategy_one_adapter.py` delegates to the existing profile normalizer, native
strategy assessment/diagnostics and independent reconstruction. The current
workflow now uses these registry-bound evaluator/verifier callbacks inside the
same governed assessment and verification tasks. Candidate/action policies,
entry timing, financial gates, profile limits and legacy selection rules remain
unchanged. Strategy #1 cannot use the independent registration API to bypass
its top-down eligibility rules.

Its normalized profile includes existing native versions. These are verified on
rebinding; external workflow callers still supply the original three fields.
New workflow metadata additionally seals the specialist bindings. Existing
historical archives, selection identities and native assessment formats are not
rewritten or upgraded.

## Evidence and remaining work

`tests/test_specialist_registry.py` uses a synthetic source-binding probe only.
It generates no trading candidate and introduces no financial strategy. It
demonstrates independent requirements with missing H4/H1, M1/D1/M30 declarations,
profile/version integrity, verifier rejection, causal sources and fail-closed
authority/evidence handling. Existing market-selection, native Strategy #1,
analysis mission and Core Intelligence tests remain required targeted coverage.

Before this change four synthetic Strategy #1 baseline projections were saved:
current complete setup, waiting, missing H4 and opposing direction. Compare all
registration, interpretation, selection, assessment and verification projections
against those pre-change outputs; do not infer general strategy acceptance from
these fixtures. Slice 1C remains technical PASS / functional INCOMPLETE.

Targeted offline validation: 369 tests passed in 306.32 seconds; after the final
registration/verifier guards, 101 relevant tests passed in 84.71 seconds. These
runs overlap (371 unique cases, including 52 specialist-registry cases), with no
final failures or skips. The first run exposed a normalized-profile rejection;
this was repaired while preserving the original external profile schema. All
20 baseline projection comparisons also passed on the final implementation.
No full regression suite, paid API call, year scan, commit or push was performed.

The production CLI/workflow still accepts the existing Strategy #1 profiles.
Independent registry operations do not yet add multiple specialist reports or
new profile shapes to that CLI. Recommended Slice 1E: extend the existing bounded
Mission Control workflow to dispatch and archive separately verified specialist
results through this contract, using the test probe to validate composition.
Define how partial/UNKNOWN results remain INCOMPLETE before adding a real second
strategy. A second real strategy requires its own separate research approval.

## Exact intended release scope

1. `src/ced_one/business_divisions/trading/strategy_selection.py`
2. `src/ced_one/business_divisions/trading/specialist_contracts.py`
3. `src/ced_one/business_divisions/trading/strategy_one_adapter.py`
4. `src/ced_one/business_divisions/trading/analysis_mission.py`
5. `tests/test_specialist_registry.py`
6. `docs/slice_1d_specialist_registry.md`

The five pre-existing unrelated changes remain excluded. No original research
input, archived source, scan/checkpoint output or live mission database belongs
to this scope. Full isolated release validation is deferred to a separate gate.
