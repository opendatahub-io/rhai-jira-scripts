# RHAISTRAT Feature Onboarding Plugin

Deterministic Jira pipeline plugin that creates the onboarding work required when an `RHAISTRAT` Feature has a release type.

The plugin:

1. Reads the Feature’s current release type.
2. Selects the matching `RHAI` release-template Epic.
3. Always selects the Feature Complete Signoff template Epic.
4. Clones both templates as child Epics of the `RHAISTRAT` Feature.
5. Copies all createable template fields, child tasks, and internal template links.
6. Copies the Feature assignee onto both cloned Epics.
7. Verifies the resulting hierarchy and reports JSON suitable for the pipeline.

There are no model calls, prompts, Agent Skill files, or agentic decision points in this repository.

## Why this is a plugin, not a skill

The behavior is deterministic and event-driven. The invoking pipeline decides when the Feature was created or its release type changed, supplies the Feature key, and invokes the command. The plugin reads Jira’s current state, returns a deterministic JSON plan/result, and uses exit codes for pipeline control.

The plugin is idempotent and safe to replay. It does not install a Jira webhook and does not detect release-type changes itself.

## Repository layout

```text
src/rhaistrat_onboarding/
  cli.py             Pipeline CLI: validate, run, verify
  preflight.py       Read-only Jira/template preflight
  validate_config.py Policy validator
  jira_adapter.py    Jira Cloud REST v3 client using pipeline env vars
  workflow.py        Template selection, cloning, reconciliation, verification
config/
  onboarding-policy.example.yaml
examples/
  jira_sample.json   Sample templates, children, and Features
tests/
  conftest.py        In-process jira-emulator server and sample-data seeding
  test_onboarding_plugin.py
scripts/              Checkout-compatible wrappers
plugin.yaml           Generic pipeline plugin manifest
pyproject.toml        Installable package and console commands
```

## Runtime contract

### Environment

The pipeline supplies Jira credentials and connection details through:

```bash
JIRA_SERVER=https://redhat.atlassian.net
JIRA_USER=service-account@example.com
JIRA_TOKEN=...
```

Optional:

```bash
ONBOARDING_POLICY=/path/to/onboarding-policy.yaml
FEATURE_KEY=RHAISTRAT-123
PREVIOUS_RELEASE_TYPE="Dev Preview"
```

`JIRA_TOKEN` is never written to disk by this project.

### Event input

The plugin accepts either a Feature key argument or a JSON event:

```bash
rhaistrat-onboarding run \
  --config "$ONBOARDING_POLICY" \
  --input-json '{"feature_key":"RHAISTRAT-123","previous_release_type":"Dev Preview"}' \
  --execute
```

`previous_release_type` is optional audit metadata. The current Jira release-type value is authoritative.

### Trigger requirements

The invoking pipeline must call the plugin on both:

- `Issue Created` when the release type is already populated
- release-type field changes

A scheduled reconciliation invocation is a useful safety net. Jira’s field-value-changed automation trigger does not fire when a value is populated during issue creation.

Invocations must be serialized per `RHAISTRAT Feature key`. The plugin has no distributed Jira lock; the pipeline must provide a concurrency group, queue, or equivalent single-flight mechanism.

## Install

For development:

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
```

Runtime only:

```bash
python3 -m pip install .
```

Installed commands:

```bash
rhaistrat-onboarding
rhaistrat-onboarding-preflight
rhaistrat-onboarding-validate
```

Checkout wrappers are also available:

```bash
python3 scripts/onboarding_epic.py --help
```

The test suite pins the jira-emulator commit in `pyproject.toml` and `requirements-test.txt`.

## Configuration

Start from:

```bash
cp config/onboarding-policy.example.yaml /path/to/onboarding-policy.yaml
```

Required configuration includes:

- Release-type custom field ID on `RHAISTRAT`.
- Accepted aliases for Dev Preview, Tech Preview, and GA.
- `RHAI` target project.
- Three release-template Epic keys.
- Feature Complete Signoff template Epic key.
- Parent field used to attach the Epics to the Feature.
- Createable fields that must be excluded.
- Required target fields.
- Feature assignee rules.
- Dry-run/production safety gates.

Current production template keys:

```yaml
templates:
  DevPreview:
    key: RHAI-49450
  TechPreview:
    key: RHAI-49481
  GA:
    key: RHAI-49520

onboarding:
  signoff:
    template_key: RHAI-49532
```

Validate:

```bash
rhaistrat-onboarding-validate --config /path/to/onboarding-policy.yaml
rhaistrat-onboarding-validate --config /path/to/onboarding-policy.yaml --production
```

Production requires `validation.allow_placeholders: false`, `execution.mode: production`, and `execution.production_enabled: true`.

## Script logic

### 1. Validate Feature

The Feature must:

- exist,
- be `Feature` in `RHAISTRAT`,
- have a recognized release type,
- have an assignee when `onboarding.assignee.require_on_feature` is true.

Invalid input returns a non-zero exit code and creates nothing.

### 2. Resolve templates

Release types are normalized case-insensitively after removing spaces and punctuation:

- `Dev Preview` / `DevPreview` → `templates.DevPreview.key`
- `Tech Preview` / `TechPreview` → `templates.TechPreview.key`
- `General Availability` / `GA` → `templates.GA.key`

The signoff template is selected independently for every invocation.

### 3. Plan two clones

For each template the plugin:

- searches `RHAI` for the correlation label,
- adopts a manually created child Epic when its parent and expected summary match,
- reads the template Epic and its complete child set,
- computes field payloads without mutating Jira.

Correlation labels:

```text
rhaistrat-onboarding-{feature_key}-{release_stage}
rhaistrat-feature-complete-signoff-{feature_key}
```

### 4. Clone

Epic payloads override only:

- target project → `RHAI`,
- parent → the `RHAISTRAT` Feature,
- assignee → the Feature assignee,
- summary → contextual `name_template` unless `summary_mode: template`,
- labels → template labels plus correlation/audit labels,
- configured required fields.

All other safe, createable fields are copied. Child tasks copy their fields and exact summaries and receive the cloned Epic as parent.

Internal issue links between template items are recreated between the corresponding clones.

### 5. Reconcile

On rerun, the plugin:

- finds the existing child Epic by correlation label,
- adds missing labels, parent, assignee, fields, and template children,
- preserves completed work,
- does not create a duplicate Epic or child.

Multiple matching Epic Epics produce `duplicate_onboarding_work` for human resolution.

### 6. Verify

Success is not reported until verification confirms:

- both required Epics exist,
- each has the correct parent,
- each has the Feature assignee,
- copied/required fields are populated,
- all template children exist,
- internal links exist,
- correlation labels are present.

## Commands

### Preflight

```bash
rhaistrat-onboarding-preflight \
  --config "$ONBOARDING_POLICY" \
  --feature RHAISTRAT-123
```

Reports the Feature release type, assignee, existing child Epics, template projects, child counts, and child issue types.

### Dry run

```bash
rhaistrat-onboarding run \
  --config "$ONBOARDING_POLICY" \
  --feature RHAISTRAT-123
```

No mutation occurs without `--execute`.

### Execute

```bash
rhaistrat-onboarding run \
  --config "$ONBOARDING_POLICY" \
  --feature RHAISTRAT-123 \
  --execute \
  --output artifacts/RHAISTRAT-123-result.json
```

### Verify

```bash
rhaistrat-onboarding verify \
  --config "$ONBOARDING_POLICY" \
  --feature RHAISTRAT-123
```

## Result statuses

| Status | Meaning |
|---|---|
| `create` | Dry-run plan creates new onboarding work |
| `reconcile` | Dry-run plan repairs or completes existing work |
| `complete` | Mutations completed and verification passed |
| `already_satisfied` | Existing work verified without mutation |
| `invalid_feature` | Wrong project or issue type |
| `invalid_release_type` | Missing/unrecognized release type |
| `missing_feature_assignee` | Feature assignee required but absent |
| `template_incomplete` | Template child count below policy minimum |
| `duplicate_onboarding_work` | Multiple candidate Epics require human cleanup |
| `failed_resumable` | Jira or transport failure that may be retried |
| `verification_failed` | Writes exist but the invariant is not proven |

## Sample data

The sample scenario is in [`examples/jira_sample.json`](examples/jira_sample.json). It defines:

- Three release templates and their child tasks.
- One Feature Complete Signoff template and child.
- Three valid Features (Dev Preview, Tech Preview, GA).
- One Feature without an assignee.
- One Feature without a release type.
- Template custom fields, labels, descriptions, parent relationships, and an internal link.

The test harness loads this file into the jira-emulator for every test.

## jira-emulator tests

The test suite follows the same pattern used by `fullsend-ai/rfe-creator`, `fullsend-ai/strat-creator`, and `fullsend-ai/epic-creator`:

- Starts the real jira-emulator HTTP server in-process.
- Uses `JIRA_SERVER`, `JIRA_USER`, and `JIRA_TOKEN`.
- Seeds `RHAI`, `RHAISTRAT`, custom fields, templates, and Features through the emulator API.
- Runs production code against the HTTP API, not a mocked adapter.

Run:

```bash
.venv/bin/python -m pytest tests -v
```

The emulator binds a localhost port, so environments that block sockets must run the test command outside that sandbox.

### Covered scenarios

| Test | Scenario |
|---|---|
| `test_dev_preview_creates_release_and_signoff_epics` | Blank → Dev Preview creates both child Epics and copies assignee |
| `test_full_template_content_and_internal_links_are_cloned` | Custom fields, labels, child fields, and internal links are cloned |
| `test_tech_preview_and_ga_select_the_correct_templates` | TP and GA resolve to the correct template |
| `test_release_transition_reuses_signoff_and_keeps_old_release_epic` | DP → TP keeps old work and reuses signoff |
| `test_source_templates_are_never_modified` | Templates remain byte-for-byte unchanged |
| `test_second_run_is_idempotent` | Rerun creates no duplicates |
| `test_incomplete_epic_is_reconciled` | Missing child/field is restored |
| `test_manual_release_epic_is_adopted` | Existing manual Epic is adopted by correlation metadata |
| `test_missing_assignee_and_release_type_fail_without_writes` | Invalid input produces no mutation |
| `test_cli_reads_event_json_and_executes` | Installed module executes from a JSON event |
| `test_preflight_reports_all_templates` | Preflight validates live Feature/template data |
| `test_config_requires_real_release_field_for_production` | Placeholder production config is rejected |

## CI

`.gitlab-ci.yml` installs the package with test dependencies and runs the emulator-backed suite on Python 3.11 and 3.12.

## Monorepo integration

When this project moves into the approved GitLab `RHAI-Jira-scripts` monorepo, retain the complete project under a `rhaistrat-onboarding/` subtree. Merge repository-level files such as `LICENSE`, `CONTRIBUTING.md`, GitLab code ownership, `SECURITY.md`, root README metadata, and `.gitlab-ci.yml` jobs rather than copying this repository flat into the monorepo root.

See [docs/monorepo-integration.md](docs/monorepo-integration.md) for the target layout and GitLab CI job.

## Security and ownership

- Use a dedicated Jira service account.
- Grant browse access to `RHAISTRAT` and template issues, and create/edit access in `RHAI`.
- Do not grant delete or workflow-transition permissions for this plugin.
- Never commit `JIRA_TOKEN`.
- The Red Hat AI team owns policy and templates; the invoking pipeline owns triggers, serialization, retries, and audit retention.
