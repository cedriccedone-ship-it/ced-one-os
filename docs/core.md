# Core

The `core` package supplies structured mission intake, deterministic bounded planning,
success-criterion evaluation and orchestration of separately governed Mission Control
tasks. `CoreMissionControlService.handle_mission()` preserves goals, constraints,
source/time bindings and explicit analysis-only authorities. Execution authority
continues to live in the existing Mission Control policy and runtime pipeline.

The implemented layering is Mission Control → Business Division → Specialist / Capability → registered local executor. Mission Control remains domain-independent. Trading is the first domain, scoped to XAUUSD.

The first product workflow is [bounded XAUUSD analysis](product_analysis_mission.md):
facts → interpretation → strategy selection → setup assessment → verification → report.
The parent and child missions use the existing durable archive. History selection
requires an explicit mission ID and record hash; a continuation creates fresh tasks
under current policy. Historical conclusions remain historical context only.

All specialists inside that bounded Trading workflow remain deterministic software
capabilities. The additive [Core intelligence interface](core_intelligence.md)
uses a real provider adapter for intent proposals, explicit clarification and
goal-dependent selection of registered analysis or historical-reading workflows.
All capability execution still uses the existing Mission Control pipeline. An
owner-confirmed live smoke test with OpenAI Responses and `gpt-6.1-terra`
successfully interpreted a Dutch XAUUSD request and produced a valid clarification
question. Complete live Trading analysis, full CED-One autonomy, economic
profitability and general reliability of natural-language interpretation remain
unproven. General dynamic planning, autonomous
model/provider selection, personal/general context memory, autonomous discovery
and controlled tool/model adoption remain unimplemented. Evaluation records
shortcomings and improvement proposals without
applying changes. External approvals, live integrations and a complete account-wide
financial Risk & Execution Gate remain unavailable.

These are bounded implementation decisions under the current product mission. The
unavailable extended original blueprint has not been reconstructed or treated as
verified. Read the system and capability architecture documents for the reused
policy, lifecycle and execution contracts.
