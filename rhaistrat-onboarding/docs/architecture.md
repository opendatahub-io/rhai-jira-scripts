# Architecture and integration contract

## Components

```text
Pipeline event
  └── rhaistrat-onboarding CLI
      ├── config validation
      ├── preflight (optional, read-only)
      ├── Jira REST v3 adapter
      ├── planner
      ├── clone/reconcile executor
      └── verifier
```

There are no model calls or agent frameworks in this path.

## Inputs

- `FEATURE_KEY` or `--feature`
- optional `PREVIOUS_RELEASE_TYPE`
- `JIRA_SERVER`
- `JIRA_USER`
- `JIRA_TOKEN`
- `ONBOARDING_POLICY` or `--config`

The current release type stored on the Feature is authoritative.

## Jira API usage

The adapter uses Jira Cloud REST v3 for:

- issue reads,
- JQL search,
- issue creation and updates,
- issue links.

Search uses `/rest/api/3/search/jql`. Connection values always come from environment variables; the policy contains no secret or server URL.

The optional `jira.filter_createable_fields` switch uses create metadata when the target Jira supports it. It defaults to `false` so the plugin remains compatible with jira-emulator and Jira instances where that endpoint differs.

## Planning algorithm

1. Read Feature.
2. Validate `RHAISTRAT`/`Feature`.
3. Resolve the release type using configured aliases.
4. Require the Feature assignee when configured.
5. Build two clone specifications:
   - release Epic for the current stage,
   - Feature Complete Signoff Epic.
6. For each clone:
   - fetch the source template and children,
   - search `RHAI` by correlation label,
   - if absent, search child Epics under the Feature for an adoptable manual Epic,
   - plan create or reconcile actions.

No writes occur during planning.

## Clone payload rules

Fields copied:

- all fields returned by Jira except the system/source exclusions below,
- configured additional exclusions,
- child issue fields.

Overrides:

- `project` → configured target project (`RHAI`),
- `parent` → `RHAISTRAT Feature`,
- `assignee` → Feature assignee,
- `labels` → template labels + correlation/audit labels,
- `summary` → contextual template or source summary,
- configured `required_fields`.

Excluded from copy:

- identity and timestamps,
- status/resolution/history,
- creator/reporter/assignee,
- comments/attachments/worklogs,
- votes/watches,
- source project/issue type/parent/summary/labels/subtasks/links,
- sprint/fix versions,
- additional configured exclusions.

Internal links among template items are recreated after clone creation. External template links are not copied.

## Reconciliation

A clone is matched by its correlation label. If no label exists, an Epic under the Feature with either the source summary or the expected contextual summary can be adopted. Multiple matches block.

Existing work is enriched, never reset:

- missing labels are added,
- wrong/missing parent is corrected,
- Feature assignee is applied,
- empty cloned fields are filled,
- required fields are corrected,
- missing template children are created,
- internal links are added.

Existing child descriptions, status, and completed work are preserved.

## Verification

The verifier checks both clone specifications independently:

- exactly one Epic per correlation label,
- correct parent,
- assignee,
- required/copied fields,
- all template child source labels,
- internal links.

## Failure model

Jira write failure after a partial run leaves correlation labels and child source labels in place, so rerunning reconciles missing work. Concurrent invocations remain unsafe without pipeline serialization; duplicate prevention cannot be atomic across two independent readers/creators.

HTTP 401/403 and validation errors are non-retryable until configuration changes. Rate limits, network failures, and 5xx are retryable.
