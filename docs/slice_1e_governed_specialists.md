# Slice 1E — governed multi-specialist execution

Published baseline: `99b278be535bcfaa7c0a57006604a409836b6697`.
Slice 1D remains local and unchanged. No second real trading strategy is installed.

## Execution and consent

The existing `StrategyRegistry` remains the registration owner. Host code supplies
one or two explicit registration IDs to `MultiSpecialistTradingWorkflow` and a
separate source for each. Unselected registrations are never dispatched.

The existing `MissionTemplate`, deterministic plan builder, task graph and
`CoreMissionControlService` now support at most two explicitly named groups of
the existing six stages, followed by one combined report. This produces seven
or thirteen sequential governed child missions. There is no additional
orchestrator, planner, worker pool or archive. Legacy six-stage templates retain
their existing serialized schema and identifiers.

Each group owns its preparation, facts, interpretation, selection, assessment,
verification and report. Facts are produced from that group's own source slice.
Independent specialists use their declared evidence requirements; Strategy #1's
top-down interpretation and native policies remain confined to its compatibility
workflow. Its native assessment and report formats are retained inside the
specialist result.

Preparation includes the selected order, complete normalized profile and native
owner versions, profile/configuration hashes, original source/manifest hashes,
closed-candle input hash, declared timeframes, historical coverage and evaluation
time. `prepare_request()` returns the exact `inputs_sha256`; grouped execution
requires that explicit hash through `handle_mission(approved_input_sha256=...)`.
This input approval does not grant Mission Control policy permission.

`RegisteredSpecialistInputs` reads host-selected JSON or CSV/manifest sources via
the existing importer. Its `trading.specialists.analysis` GoalCapability plugs
into the existing Core Intelligence GoalRegistry. The user explicitly selects
registration IDs; missing selection requires clarification. Existing plan SHA256
approval and the interactive UITVOEREN step bind the exact specialist set and
inputs. Files are read again before execution; changes require a new proposal.
Profiles are immutable host registrations, not model-generated parameters.

The capability must be installed explicitly by trusted host code. The existing
single-specialist command-line setup remains unchanged; no additional specialist
is silently installed. The existing interactive Core interface can handle the
registered capability without a new dialogue or planner. A host may call
`preflight(slots)` before model interpretation; this reads inputs without creating
missions, opening an archive or calling a model.

## Partial results, errors and governance

| Condition | Individual result | Remaining specialist |
| --- | --- | --- |
| Missing declared history/facts or native UNKNOWN | INCOMPLETE | Continues after its own policy checks |
| Native NO_TRADE/WAITING/EXPIRED/INVALIDATED | NO_TRADE, native status retained | Independent |
| Native COMPLETE | COMPLETE, native result retained | Independent |
| Native evaluator or verifier exception/rejection | INCOMPLETE / NOT_VERIFIED | Continues after its own policy checks |
| Governance refusal, missing execution evidence, archive failure or corrupted source/dispatch binding | Mission stops | Not dispatched |

Only bounded error category and an allowlisted exception type are stored for
native specialist errors; no raw exception text or automatic retry. An unverified
assessment is not published as a native result in the specialist report. Technical
completion of the error-handling step is separate from strategy verification.

Structural input errors stop preparation: unreadable files and malformed candles
are not silently converted to usable market evidence. Missing but valid evidence
can be approved explicitly and remains incomplete. Product bounds remain 512
closed candles per required timeframe; Strategy #1 retains its 180-minute bound.
All specialists in one request use the explicit common historical evaluation time.

The combined report preserves each registration, profile, source, status,
verification result and archived report reference. Any incomplete or unverified
specialist makes the combined evidence status INCOMPLETE. The Core Intelligence
bridge maps that to its existing UNKNOWN evidence outcome / INCOMPLETE session
status. There is no consensus, voting, combined candidate or financial authority.

Each stage and individual report is stored by the existing SQLite mission archive.
The combined report references the exact child report IDs and record SHA256s;
readback checks their stored payload hashes. Partial child records remain available
when a later governance or archive gate stops the mission. Historical records are
never rewritten to fit the new template.

## Validation and release boundary

Focused offline tests cover bounded selection, exact consent, own source/profile
bindings, independent UNKNOWN/NO_TRADE, native errors, governance denial, archive
failure/readback, result substitution and the existing Core interactive path.
Strategy #1's native report is compared directly with its original single-route
report for the same prepared input. A Strategy #1 UNKNOWN result is also tested
alongside the deterministic M5-only evidence probe. The probe is test-only and
defines no trading strategy or financial recommendation.

Validation on 2026-12-02 (Python 3.12.10, pytest without parallel workers, cache disabled):
315 focused compatibility tests passed in 524.08 seconds, plus seven separately
run source/preflight tests in 1.55 seconds. This covers 322 distinct cases,
including 51 new multi-specialist cases, with zero failures, errors or skips.
Syntax and whitespace checks passed. The before/after preservation check covered
3,393 existing files: only the two intended Core files changed; the other 3,391
files retained their hashes, sizes, modification times and modes. This includes
all six Slice 1D files, the five excluded changes, original research inputs,
scan outputs, the 97-source-file archive and the existing Slice 1C database.

Full isolated regression and release validation remain required separately. There
has been no paid API call, year scan, broker action, commit or push in this slice.
Slice 1C remains technical integration PASS / functional strategy INCOMPLETE.

## Exact combined release scope

Slice 1D (preserved without changes by Slice 1E):

1. `src/ced_one/business_divisions/trading/strategy_selection.py`
2. `src/ced_one/business_divisions/trading/specialist_contracts.py`
3. `src/ced_one/business_divisions/trading/strategy_one_adapter.py`
4. `src/ced_one/business_divisions/trading/analysis_mission.py`
5. `tests/test_specialist_registry.py`
6. `docs/slice_1d_specialist_registry.md`

Slice 1E:

1. `src/ced_one/core/mission.py`
2. `src/ced_one/core/application.py`
3. `src/ced_one/business_divisions/trading/specialist_mission.py`
4. `src/ced_one/business_divisions/trading/specialist_intelligence.py`
5. `tests/test_multi_specialist_mission.py`
6. `docs/slice_1e_governed_specialists.md`

Excluded, preserved pre-existing local changes:

1. `docs/system_architecture.md`
2. `src/ced_one/business_divisions/trading/xauusd_reference_trade_management_experiment.py`
3. `scripts/historical_year_phases.py`
4. `scripts/local_historical_year_backtest.py`
5. `src/ced_one/specialists/Ced-0ne 23-11`

The next release gate must isolate the published baseline plus exactly these
twelve files, preserving the five excluded changes and every original research
input, source archive, scan checkpoint and live mission database. Successful
targeted tests are not a substitute for that full isolated release gate.
