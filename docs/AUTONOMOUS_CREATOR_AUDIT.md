# NoClip — Autonomous Creator Audit (Milestone G)

Date: 2026-11-11

## Scope

This audit was performed against the current engine source and the packaged
application, not against older milestone reports. The goal is a controlled
autonomy layer over existing services.

## Reusable components

| Capability | Existing authority | Reuse decision |
|---|---|---|
| Projects and lifecycle | `ProjectsService`, project folders, `workspace/` | Keep; autonomy plans reference `project_id`. |
| Research persistence | `ResearchService` (`research.json`) | Keep; store sources/evidence/topics here. |
| Research execution | `ResearchEngine` + `JobsService.start_background` | Reuse the same provider registry, net guard, jobs and search records. |
| Ranking | `RankingService`, `rankings.json`, candidate evidence links | Keep; autonomy only adds candidates/scores/order through this service. |
| Production planning | `RankingService.generate_script/generate_plan`, existing assets | Keep; do not add a second planner or renderer. |
| Rendering | `QueueService` with `ranking_render`, existing render pipeline | Keep; preserve one-heavy-job guard. |
| QC | existing render QC result | Keep; never let autonomy self-approve. |
| Review | `ReviewService` canonical review store | Keep; autonomy approval actions call this store only. |
| Publishing | `publish_service`, `PublicationService` ledger, OAuth vault | Keep; autonomy does not own an upload path or ledger. |
| Analytics | `CreatorAnalyticsService` historical store | Keep; learning reads real snapshots, never invents metrics. |
| Execution orchestration | `WorkflowService` | Keep; autonomy creates and monitors workflows, never reimplements stages. |
| Resource limits | queue fairness and heavy guard | Keep; add planner limits only at the policy layer. |

## Current interfaces verified

- `WorkflowService.create(project_id, name, template_id, config)` and
  `run_now`/`start`/`pause`/`resume`/`retry`/`cancel`.
- A ranking stage can use a prepared `ranking_id`; with `discover=False`,
  `suggest_order=False`, an existing order is validated without inventing
  scores.
- `ResearchEngine.start_search` creates a durable search record and runs on the
  background job lane (not the heavy queue).
- `RankingService.create/add_candidate/update_candidate/set_order` validates
  evidence references and rejects unknown sources.
- `ReviewService.decide` is the only canonical approval authority.
- `PublicationService` is the only publication ledger.
- `CreatorAnalyticsService.status()/dashboard()` distinguishes configured/
  connected from actual data and preserves unavailable values.

## Missing capabilities

1. Persistent creator goals/profile.
2. Persisted autonomy level and explicit policy limits.
3. Opportunity scoring that combines goals, evidence, feasibility, diversity
   and optional history with an explanation and confidence.
4. A plan/controller that can run research, select candidates, create a ranking,
   create a workflow and monitor it without manual stage clicks.
5. A controlled retry loop with a maximum and a persisted correction record.
6. An approval center tied to canonical reviews.
7. A learning view based only on real analytics, with an explicit reduced-
   confidence state when analytics are unavailable.
8. Audit activity and a page exposing all of the above.

## Risks and mitigations

- **Autonomy fabricating evidence or scores.** Candidate selection uses saved
  provider results/sources and deterministic heuristics; every component states
  its basis. It never creates evidence claims.
- **Autonomy bypassing review.** Workflow configuration always keeps the review
  gate enabled. Publishing remains disabled by default; no alternative
  publishing authority is implemented.
- **Duplicate execution.** Plans exist once and reference one workflow; workflow
  dispatch remains the idempotent execution boundary. Planner threads never
  enqueue a second stage for the same plan.
- **Cost/resource runaway.** Goals include daily plan/production limits,
  max concurrent workflows and max retries. Heavy work remains in the existing
  queue.
- **Restart loss.** Goals, plans and activity are atomically persisted. A plan
  with an existing workflow reconciles to that workflow on load; a plan that
  was researching without a workflow pauses with recovery required.
- **Credential leakage.** Goal/plan validation rejects credential-shaped keys;
  no OAuth token or provider key is copied into autonomy storage.
- **Fake learning.** Analytics unavailable means `available:false`, not zero
  metrics. No ML training is claimed; recommendations are deterministic.

## Proposed architecture

```
Creator Goals (autonomy/goals.json)
          │
          ▼
AutonomousService
  ├─ planner: goal relevance + evidence + feasibility + diversity + history
  ├─ opportunity/ranking builder (RankingService)
  ├─ workflow client (WorkflowService only)
  ├─ policy/limits + retry controller
  ├─ activity log (autonomy/activity.json)
  └─ dashboard/read model
          │
          ▼
Existing WorkflowService → research / ranking / production / render / QC /
canonical review / publication / analytics
```

Storage:

- `<data_root>/autonomy/goals.json`
- `<data_root>/autonomy/plans.json`
- `<data_root>/autonomy/activity.json`

These are planning/audit records only. Project, research, ranking, review,
publication and analytics records remain in their existing stores.

## Migration requirements

No schema migration is required. Existing projects, workflows and analytics
remain readable. New autonomy files are created on first use. A plan whose
project or workflow was deleted becomes a persisted error state, not a
replacement registry.

## Implementation constraints

- No new renderer, approval store, publication ledger, analytics store or
  project registry.
- No unrestricted browser, shell or LLM agent.
- No silent autonomy elevation; changing the level is an explicit user action.
- No automatic publishing in this milestone. Canonical approval is mandatory.
