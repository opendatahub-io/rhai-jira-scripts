#!/usr/bin/env python3
"""Inspect a Feature, release field, and onboarding templates before execution."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .jira_adapter import AdapterError, JiraAdapterRest, field_value
from .workflow import ConfigError, _feature_assignee, get_field, load_config, normalize_release_type, validate_config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.environ.get("ONBOARDING_POLICY"))
    parser.add_argument("--feature", required=True)
    args = parser.parse_args()

    report: dict = {"valid": False, "feature_key": args.feature, "errors": [], "templates": []}
    try:
        if not args.config:
            raise ConfigError("Provide --config or set ONBOARDING_POLICY")
        config = load_config(args.config)
        validation = validate_config(config)
        report["config_validation"] = validation
        report["errors"].extend(validation["errors"])
        backend = JiraAdapterRest(config["jira"])
        feature = backend.get_issue(args.feature)
        raw_release = get_field(feature, config["feature"]["release_type"]["field"])
        stage = normalize_release_type(raw_release, config)
        assignee, assignee_error = _feature_assignee(config, feature)
        report["feature"] = {
            "release_type_raw": raw_release,
            "release_type_canonical": stage,
            "assignee": assignee,
            "child_epics": backend.search_by_parent(config["onboarding"]["project_key"], args.feature),
        }
        if not stage:
            report["errors"].append("Feature release type is missing or unrecognized")
        if assignee_error:
            report["errors"].append(assignee_error)

        specs = [
            (f"release:{name}", item["key"], config["onboarding"]["children"].get("minimum_children", 0))
            for name, item in config["templates"].items()
        ]
        signoff = config["onboarding"]["signoff"]
        if signoff.get("enabled", True):
            specs.append(("signoff", signoff["template_key"], signoff.get("minimum_children", 0)))

        for kind, key, minimum in specs:
            template = backend.get_issue(key)
            children = backend.get_template_children(key, config["onboarding"]["children"])
            record = {
                "kind": kind,
                "key": key,
                "project": field_value(get_field(template, "project")),
                "issue_type": field_value(get_field(template, "issuetype")),
                "summary": field_value(get_field(template, "summary")),
                "child_count": len(children),
                "minimum_children": minimum,
                "children": [
                    {"key": c["key"], "issue_type": field_value(get_field(c, "issuetype")), "summary": field_value(get_field(c, "summary"))}
                    for c in children
                ],
            }
            report["templates"].append(record)
            if record["project"] != config["onboarding"]["project_key"]:
                report["errors"].append(f"Template {key} is in {record['project']}, expected {config['onboarding']['project_key']}")
            if len(children) < minimum:
                report["errors"].append(f"Template {key} has {len(children)} children, minimum is {minimum}")
        report["valid"] = not report["errors"]
    except (AdapterError, ConfigError, OSError, ValueError) as exc:
        report["errors"].append(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
