# Bounded Core intelligence

Core now offers a local interactive path from ordinary language to a proposed
intent, clarification, a host-owned goal plan, governed execution, evidence-bound
explanation and immutable mission records. Trading analysis is the first domain.
These are implementation decisions under the Build Core Intelligence instruction,
not a reconstruction of the unavailable original blueprint.

## Execution model

`IntelligenceSession` coordinates the existing `MissionControlService`,
`MissionExecutionPlan`, `MissionTaskGraph`, `ProviderAdapter` and
`SQLiteMissionArchive`. It does not implement another dispatcher or authorization
engine. All capability execution uses the existing policy and runtime pipeline.

The first registered AI specialist is `core.interpret_intent`. It makes one real
Responses API call when explicitly authorized, then validates the result locally.
The model proposes a catalogue capability and string/null arguments. Extra fields,
unknown capabilities, duplicate arguments, unsupported goals, invalid types and
known credential patterns are rejected before model output enters the archive.
The catalogue contains host registrations; user prose cannot install a capability.

The planner constructs two dependent steps, selected by the goal:

- `trading.analysis` → `core.explain_result`: the Trading capability delegates to
  `CoreMissionControlService.handle_mission()` and retains its existing six stages.
- `core.read_result` → `core.explain_result`: reads one explicitly identified and
  hashed earlier result without running Trading or restoring permission.

Additional domains can supply `GoalCapability` argument preparation and execution
under the same generic Core contract. No other business division is implemented.
The planner is bounded and deterministic, not an arbitrary DAG generator or an
autonomous replanner. Model output is a proposal, not proof of the user's intent:
the user sees the original question, normalized intent, source bindings, plan and
permissions before confirming execution.

Missing fields are derived locally from the registered capability. The user can
fill or correct one field without restating the original question. Clarifications
use explicit typed values and incur no additional model call. Each correction
invalidates the earlier plan hash. Native domain validation rejects invalid
timezones, ambiguous/nonexistent local clocks and incompatible profile domains.
An ambiguous local clock must be expressed explicitly as UTC with timezone UTC.

## Permissions and provider configuration

Implementing the adapter does not authorize using a paid provider. The operator
must explicitly approve the provider/model, tariffs, budget and outbound data.
There is no default model, implicit endpoint, auto-loaded dotenv file or bundled
credential. Configure these environment variables outside the repository:

| Variable | Meaning |
| --- | --- |
| `CED_ONE_MODEL_PROVIDER` | `openai`; other providers are not implemented. |
| `CED_ONE_MODEL` | Explicit model ID supporting Responses structured outputs. |
| `OPENAI_API_KEY` | Credential, read only immediately before transport. |
| `CED_ONE_MODEL_BUDGET_USD` | Positive session admission budget. |
| `CED_ONE_MODEL_INPUT_USD_PER_MILLION` | Operator-confirmed input tariff ceiling. |
| `CED_ONE_MODEL_OUTPUT_USD_PER_MILLION` | Operator-confirmed output tariff ceiling. |
| `CED_ONE_MODEL_TIMEOUT_SECONDS` | 1–120, default 30. |
| `CED_ONE_MODEL_MAX_OUTPUT_TOKENS` | 128–4096, default 1024. |
| `CED_ONE_MODEL_MAX_CALLS` | 1–10 per adapter instance, default 3. |

Do not paste credentials into the conversation, CLI arguments or configuration
files committed to Git. Known credential patterns are rejected in user/model text;
this is not a complete detector of secrets or personal information. Review the
outbound preview and keep sensitive information out of free text.

`OpenAIIntentAdapter` extends `ProviderAdapter` using the standard library HTTPS
client. It targets only `https://api.openai.com/v1/responses`, has no tools, redirects,
ambient proxy selection, retries, arbitrary URLs or provider conversation state.
The request uses `store=false`, strict JSON Schema and an output-token limit.
Only the question and capability descriptions are sent, plus application
instructions/schema. Raw prices, source paths, previous mission bodies and API
credentials are not included in the model input. `store=false` is not a claim of
zero provider-side retention under every account's data policy.

Network execution requires both host opt-in (`--allow-network`) and interactive
confirmation of the preview's exact request hash. It enters Mission Control as
the explicitly registered `model_inference` capability. The local executor invokes
the external adapter; the contract records provider configuration and consent.
The model cannot answer the UI confirmation or authorize its own request.

The budget reserves a conservative byte-based input estimate plus protocol
allowance and the maximum output allowance using supplied tariff ceilings. Failed
attempts consume their reservation; there are no automatic retries. This is an
application admission bound, not a provider-enforced billing cap. Incorrect tariffs
or model tokenization assumptions can invalidate the cost estimate; configure a
provider account budget separately. Timeouts bound socket operations and response
reading, not hard cancellation of arbitrary native Python analysis. Responses are
bounded at 128 KiB; the final structured intent is bounded at 16 KiB.

Protocol references consulted for this implementation:
[Structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs)
and [Responses create](https://developers.openai.com/api/reference/resources/responses/methods/create).
No live provider smoke call was performed during implementation. Model availability,
account access, current pricing and real-language interpretation quality therefore
remain unverified by this delivery. Offline tests exercise actual adapter parsing
with a mocked transport; they are not live-provider evidence.

## Local interface

From the project root, with an existing writable archive parent directory and
operator-selected source/profile files:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/local_core_intelligence.py \
  --archive "$HOME/ced-one-intelligence.sqlite" \
  --histories /path/to/existing/bounded-histories.json \
  --profiles /path/to/existing/approved-profiles.json \
  --source-id approved-source --profile-id approved-profile \
  --allow-network
```

The user can enter: “Analyseer XAUUSD op 15 oktober 2025 om 14:00.” The model
should leave timezone/source/profile unknown when they are not explicitly supplied.
The interface asks for them. `VERSTUUR` approves the displayed external request;
`UITVOEREN` separately approves the exact local analysis plan. A field name allows
correction; `:stop`, EOF or interruption stops the session. No model call is made
without host network opt-in and the explicit confirmation.

Alternatively use `--dataset candles.csv --manifest manifest.json` instead of
`--histories`. The existing native importer validates the original CSV and manifest.
The normal limit is 16 MiB; `--max-csv-mib 256` is an explicit higher-resource opt-in.
Import may read the entire CSV when preparing/rechecking a plan; it is not a
streaming importer and does not start a replay or year scan. Prefer bounded input
for interactive use. No dependencies are installed by the interface.

Host setup still requires existing, approved files. The application removes the
need for the user to write mission intake JSON, not the need for legitimate data
and native research profiles. Profiles may be the existing bounded workflow's
list format or one existing replay object containing the three native profile
fields. Source/profile IDs must be explicitly selected, even if only one exists.
Profile definitions, founding times, history starts and parameters are never
shifted or invented to accommodate the user's requested date. In particular, an
unrelated replay profile does not automatically support the October example.
Preparation requires T within the registered founding start plus 180 minutes and
the existing 512-candle bound; missing candle evidence stays missing/UNKNOWN.
There is no automatic compiler for annual schedules in this milestone.

The plan pins source/profile hashes and prepared inputs; they are rechecked before
execution. Source files are read only. Use a separate archive, never an original
research output directory or a source file.

### Local preparation before a model request (Slice 1B)

When a Trading source is registered, the interactive interface first asks for an
explicit local evaluation time and IANA timezone. `--local-time` and `--timezone`
may supply these choices. Preparation uses the existing JSON or CSV importer,
native profile validation, 180-minute evaluation bound and 512-candle history
bound. It reads files without running market interpretation, a strategy assessment,
Mission Control tasks or a model. It does not create or alter profiles.

The preview identifies the UTC evaluation time, registered profile periods,
source/profile hashes and per-timeframe closed-candle coverage. `READY` means only
that these input checks passed. It does not establish strategy eligibility,
resolved market structure, source authenticity, profitability or trading permission.
Missing, stale or discontinuous histories produce `INCOMPLETE`, with missing counts
and the first missing timestamp. They are never filled. The user can still explicitly
request a bounded analysis of that evidence; the eventual native `UNKNOWN` outcome
remains `INCOMPLETE`. Invalid files or an incompatible profile/time stop before the
model request. Raw source/parser exceptions are not printed.

Preparation can also run independently, without model configuration, credentials,
network permission or an archive:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/local_core_intelligence.py \
  --preflight \
  --dataset /path/to/existing/candles.csv --manifest /path/to/existing/manifest.json \
  --profiles /path/to/existing/approved-profiles.json \
  --source-id approved-source --profile-id approved-profile \
  --local-time YYYY-MM-DDTHH:MM:SS --timezone Europe/Amsterdam
```

Replace the time placeholder with the intended historical time supported by the
unchanged profile. Use `--histories` instead of `--dataset`/`--manifest` for JSON.
The same explicit `--max-csv-mib 256` opt-in is required for a larger CSV. Exit codes
are 0 for `READY`, 1 for `INCOMPLETE`, and 2 for invalid input/configuration.
`--preflight` cannot be combined with network or history-read modes; it creates no
database even if `--archive` is supplied.

For the interactive mission, omit `--preflight`, supply a separate `--archive` and
the approved provider configuration, and opt in with `--allow-network`. The original
Dutch question is preserved. `VERSTUUR` still approves only the displayed paid
interpretation request. Inputs are rechecked after that confirmation; a change
blocks the call. Preparation details and raw market data are not added to model
input. Missing model arguments can be clarified in Dutch; Enter explicitly accepts
a displayed preparation value. Supplied model values are not silently replaced.
Before `UITVOEREN`, the interface checks and displays the inputs for the exact final
plan, including any explicitly corrected time. Profile periods are never shifted.

Both preparation reports are kept in the existing immutable session snapshots.
The unchanged native Trading workflow, separate verifier and SQLite archive produce
the evidence-bound result. The existing `--read` command below reads its
mission-ID/SHA256 reference without a model or renewed execution permission.
Offline practical-chain tests use simulated model interpretation and small synthetic
histories. A complete live mission against the operator's approved real source and
profile still requires separate acceptance; no paid call is part of this slice.

## Evidence, memory and failure handling

The final explanation is deterministic text projected from a separately verified
native report. It distinguishes market facts, interpretation, selection, native
setup, missing evidence and limitations. It does not send the result back to the
model or accept model-authored facts. Each section has a locator; each result has
original mission ID/hash references and an evidence digest. The original full
native report remains in the existing archive.

`UNKNOWN` is explained but retains an `INCOMPLETE` outer outcome; `NO_TRADE` can
complete as a verified abstention. A technical candidate remains analysis only.
The original deterministic financial-risk boundaries and all false financial
authority flags remain binding. No broker integration, new strategy or execution
authority is added.

Immutable conversation snapshots retain the original question, validated intent,
clarifications, proposed/approved plan, model/provider identity, consent metadata,
capability references, results and failures. They do not retain hidden prompts,
reasoning text, raw invalid model responses, credentials or provider error bodies.
Child capability records use the existing Mission Control archive. Parent or child
storage failure stops the workflow and prevents reporting durable success.

Provider failures additionally retain `provider_diagnostic` in the failed parent
session snapshot. It contains exactly `category`, `exception_type` and
`http_status` (null when not observed). Categories distinguish authentication
(401), permission (403), model/endpoint availability (404), quota/rate limiting
(429), provider outages (5xx), other HTTP failures, network failures, TLS and TLS
certificate failures, timeouts, invalid responses, intent-schema validation and
`UNKNOWN_PROVIDER_ERROR`. Exception labels and categories use closed allowlists;
arbitrary exception class names and messages are never copied.

The child failure and external caller retain existing fixed error codes such as
`MODEL_HTTP_ERROR`, `MODEL_TIMEOUT`, `MODEL_PROVIDER_FAILURE` and the outer
`INTERPRETATION_DENIED_OR_FAILED`. Read the referenced failed parent record for
the structured cause. No error response bodies, headers, URLs, query parameters,
request bodies or raw exception messages are added to diagnostics. HTTP error
bodies are not read. HTTP 429 cannot distinguish quota from rate limiting, and
404 cannot distinguish model from endpoint availability without additional
provider evidence. HTTP 400 remains `HTTP_ERROR`; it is not guessed to be a
schema error. `SCHEMA_VALIDATION_ERROR` identifies the local intent validator.
These diagnostics establish the observed failure class, not token use, billing
or proof that a complete request reached the provider. They do not recover the
discarded original exception from an older failed run. No retries are introduced.
The diagnostic change passed 31 new offline cases plus all 44 existing Core
Intelligence/Trading-bridge cases: 75 passed in 43.49 seconds. Simulated errors
exercise the real archive path and check that secret-bearing exception messages
and arbitrary exception names never enter stored diagnostics or logs. No live
API call or complete regression suite was run for this change.

The UI prints the final record reference. Read it without model configuration:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/local_core_intelligence.py \
  --archive "$HOME/ced-one-intelligence.sqlite" \
  --read EXACT_MISSION_ID --record-sha256 EXACT_RECORD_SHA256
```

Read mode uses SQLite read-only access and refuses writable recovery. A new
conversation may use `--previous-mission-id` and `--previous-record-sha256` to
attach a verified historical reference. That is a link, not automatic retrieval
of general personal context or restoration of old permissions. A history-reading
goal likewise requires fresh plan confirmation. There is no automatic resumption
after a crash; the last immutable snapshot may record an interrupted/in-progress
attempt and must be inspected before starting fresh work.

## Validation boundary

New tests use mocked providers, temporary archives and small synthetic native
Trading fixtures. They cover consent, strict output validation, clarification,
goal-dependent routing, dependencies, stale approvals, input tampering, archive
failures, provider errors/limits, causal timezone handling, technical candidates,
UNKNOWN and NO_TRADE. Existing focused Core/Trading tests are rerun separately
from the full release gate. No annual data analysis, live API call or full
regression suite is part of this implementation session.

Implementation validation on 2026-11-30:

- The combined selection passed 129 cases in 142.97 seconds: all 86 existing
  focused Core/Trading cases and the then-current 43 new cases.
- After final boundary/error-reporting refinements and an additional missing-file
  case, all 44 new cases passed in 40.02 seconds. Existing production modules and
  the 86 original tests were not edited.
- AST parsing passed for eight added Python files; `git diff --check`, the CLI
  help entrypoint and a credential-signature inspection passed.
- All six pre-existing local changes retained their original bytes. Original
  dataset/input files, root plans/reports and source archive hashes matched the
  pre-build snapshot; both scan output trees retained their file lists, sizes and
  modification times. This was preservation verification, not a fresh full batch
  revalidation or a new research run.

Acceptance criteria 1–13 have bounded offline implementation evidence, including
real native Trading execution under mocked model transport. Live model success,
real-language extraction quality and the specific October-2025 scenario against
the owner's real data/profile remain NOT VERIFIED. Criterion 14 is supported by
the 86 existing focused tests; the full regression release gate is NOT RUN.
Criterion 15 is supported by the preservation comparison described above.
