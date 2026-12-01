# RHAI Jira Scripts

Deterministic Jira automation scripts for RHAI workflows.

## Available scripts

### rhaistrat-onboarding

Creates the required child Epics and child tasks under an RHAISTRAT Feature:

- release-type onboarding Epic
- Feature Complete Signoff Epic

The script copies the Feature assignee, template fields, children, and internal links. It is idempotent and can run as a pipeline command.

Documentation:

- rhaistrat-onboarding/README.md
- rhaistrat-onboarding/docs/architecture.md
- rhaistrat-onboarding/examples/jira_sample.json

Required environment:

    JIRA_SERVER
    JIRA_USER
    JIRA_TOKEN
    ONBOARDING_POLICY

Command:

    rhaistrat-onboarding run --config "$ONBOARDING_POLICY" --input-json "$EVENT_JSON" --execute
