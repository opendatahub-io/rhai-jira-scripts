"""Plan, clone, reconcile, and verify RHAI onboarding Epics."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from .jira_adapter import AdapterError, JiraAdapter, field_value

PLACEHOLDER_RE = re.compile(r"(REPLACE|PLACEHOLDER|TODO)")
RELEASE_STAGES = ("DevPreview", "TechPreview", "GA")
SYSTEM_EXCLUDED_FIELDS = {
    "id", "key", "self", "expand", "status", "resolution", "resolutiondate",
    "created", "updated", "creator", "reporter", "assignee", "votes", "watches",
    "workratio", "worklog", "comment", "attachment", "issuelinks", "project",
    "issuetype", "parent", "summary", "labels", "subtasks", "progress",
    "aggregateprogress", "aggregatetimespent", "aggregatetimeestimate",
    "aggregatetimeoriginalestimate", "timespent", "timeestimate",
    "timeoriginalestimate", "lastViewed", "sprint", "closedSprints", "fixVersions",
}


class ConfigError(ValueError):
    """The policy is invalid or unsafe for the requested execution mode."""


def load_config(path: str | Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise ConfigError("PyYAML is required to read the onboarding policy") from exc
    with open(path, "r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    if not isinstance(config, dict):
        raise ConfigError("The onboarding policy must be a YAML mapping")
    return config


def _walk_strings(value: Any, path: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, child in value.items():
            found.extend(_walk_strings(child, f"{path}.{key}" if path else str(key)))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_walk_strings(child, f"{path}[{index}]"))
    elif isinstance(value, str):
        found.append((path, value))
    return found


def config_digest(config: dict[str, Any]) -> str:
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(canonical).hexdigest()


def normalize_token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).casefold())


def normalize_release_type(value: Any, config: dict[str, Any]) -> str | None:
    token = normalize_token(field_value(value))
    for stage, aliases in config["feature"]["release_type"]["aliases"].items():
        if token == normalize_token(stage) or any(token == normalize_token(alias) for alias in aliases):
            return stage
    return None


def validate_config(config: dict[str, Any], *, production: bool = False) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []

    def require(path: str) -> Any:
        value: Any = config
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                errors.append(f"Missing required configuration: {path}")
                return None
            value = value[part]
        return value

    for path in (
        "schema_version",
        "jira.api_version",
        "jira.auth_scheme",
        "feature.project_key",
        "feature.issue_type",
        "feature.release_type.field",
        "feature.release_type.aliases",
        "onboarding.project_key",
        "onboarding.epic_issue_type",
        "onboarding.clone.summary_mode",
        "onboarding.clone.copy_template_labels",
        "onboarding.clone.preserve_internal_links",
        "onboarding.clone.additional_excluded_fields",
        "onboarding.labels.release_correlation_template",
        "onboarding.labels.signoff_correlation_template",
        "onboarding.assignee.source_field",
        "onboarding.assignee.require_on_feature",
        "onboarding.assignee.apply_to_epics",
        "onboarding.signoff.enabled",
        "onboarding.signoff.template_key",
        "onboarding.signoff.name_template",
        "onboarding.parent.field",
        "onboarding.children.discovery",
        "onboarding.children.minimum_children",
        "execution.production_enabled",
        "validation.allow_placeholders",
    ):
        require(path)

    templates = config.get("templates", {})
    for stage in RELEASE_STAGES:
        key = templates.get(stage, {}).get("key") if isinstance(templates, dict) else None
        if not key:
            errors.append(f"Missing template mapping: templates.{stage}.key")
        elif not re.fullmatch(r"[A-Z][A-Z0-9_]+-\d+", str(key)):
            errors.append(f"Template key for {stage} is not a Jira issue key: {key}")

    signoff_key = config.get("onboarding", {}).get("signoff", {}).get("template_key")
    if signoff_key and not re.fullmatch(r"[A-Z][A-Z0-9_]+-\d+", str(signoff_key)):
        errors.append(f"Signoff template key is not a Jira issue key: {signoff_key}")

    aliases = config.get("feature", {}).get("release_type", {}).get("aliases", {})
    if isinstance(aliases, dict):
        normalized: dict[str, str] = {}
        for stage in RELEASE_STAGES:
            if not aliases.get(stage):
                errors.append(f"Missing release-type aliases for {stage}")
                continue
            for alias in aliases[stage]:
                token = normalize_token(alias)
                if token in normalized and normalized[token] != stage:
                    errors.append(f"Release-type alias collision: {alias!r} maps to both {normalized[token]} and {stage}")
                normalized[token] = stage
    else:
        errors.append("feature.release_type.aliases must be a mapping")

    clone = config.get("onboarding", {}).get("clone", {})
    if clone.get("summary_mode") not in {"template", "name_template"}:
        errors.append("onboarding.clone.summary_mode must be template or name_template")
    if not isinstance(clone.get("additional_excluded_fields", []), list):
        errors.append("onboarding.clone.additional_excluded_fields must be a list")

    children = config.get("onboarding", {}).get("children", {})
    if children.get("discovery") not in {"subtasks", "jql"}:
        errors.append("onboarding.children.discovery must be subtasks or jql")
    if children.get("discovery") == "jql" and not children.get("jql"):
        errors.append("onboarding.children.jql is required when discovery is jql")
    if children.get("ordering", "source") not in {"source", "summary_asc"}:
        errors.append("onboarding.children.ordering must be source or summary_asc")
    if not isinstance(children.get("minimum_children"), int) or children.get("minimum_children", -1) < 0:
        errors.append("onboarding.children.minimum_children must be a non-negative integer")
    signoff = config.get("onboarding", {}).get("signoff", {})
    if not isinstance(signoff.get("minimum_children", 0), int) or signoff.get("minimum_children", 0) < 0:
        errors.append("onboarding.signoff.minimum_children must be a non-negative integer")

    execution = config.get("execution", {})
    if execution.get("mode") not in {"dry-run", "production"}:
        errors.append("execution.mode must be dry-run or production")
    if production:
        if config.get("schema_version") != "2.0":
            errors.append("schema_version must be 2.0")
        if not execution.get("production_enabled"):
            errors.append("execution.production_enabled must be true for Jira mutation")
        if execution.get("mode") != "production":
            errors.append("execution.mode must be production for Jira mutation")
        if config.get("validation", {}).get("allow_placeholders", False):
            errors.append("validation.allow_placeholders must be false in production")

    placeholder_paths = [path for path, value in _walk_strings(config) if PLACEHOLDER_RE.search(value)]
    if production:
        errors.extend(f"Resolve placeholder before production: {path}" for path in placeholder_paths)
    else:
        warnings.extend(f"Unresolved placeholder: {path}" for path in placeholder_paths)

    if config.get("feature", {}).get("project_key") != "RHAISTRAT":
        warnings.append("feature.project_key is not RHAISTRAT; verify this policy deliberately")
    if config.get("onboarding", {}).get("project_key") != "RHAI":
        warnings.append("onboarding.project_key is not RHAI; verify this policy deliberately")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": sorted(set(warnings)),
        "config_sha256": config_digest(config),
        "production": production,
    }


def format_template(template: str, values: dict[str, Any]) -> str:
    class Safe(dict):
        def __missing__(self, key: str) -> str:
            return "{" + key + "}"

    return template.format_map(Safe(values)).strip()


def stable_label(value: str, max_length: int = 255) -> str:
    label = re.sub(r"[^a-z0-9_.:-]+", "-", str(value).casefold()).strip("-")
    return label[:max_length] or "onboarding"


def correlation_label(config: dict[str, Any], feature_key: str, stage: str, kind: str) -> str:
    labels = config["onboarding"]["labels"]
    template = labels["release_correlation_template"] if kind == "release" else labels["signoff_correlation_template"]
    return stable_label(format_template(template, {"feature_key": feature_key, "release_type": stage, "clone_kind": kind}))


def source_child_label(config: dict[str, Any], source_key: str) -> str:
    template = config["onboarding"]["children"].get("labels", {}).get("source_template", "onboarding-src-{source_key}")
    return stable_label(format_template(template, {"source_key": source_key}))


def get_field(issue: dict[str, Any], field: str) -> Any:
    return issue.get("fields", {}).get(field)


def _copy_all_fields(config: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    excluded = set(SYSTEM_EXCLUDED_FIELDS)
    excluded.update(config["onboarding"]["clone"].get("additional_excluded_fields", []) or [])
    return {
        name: copy.deepcopy(value)
        for name, value in source.get("fields", {}).items()
        if name not in excluded
    }


def _source_summary(source: dict[str, Any], fallback: str) -> str:
    return str(field_value(get_field(source, "summary")) or fallback)


def _clone_summary(
    config: dict[str, Any],
    source: dict[str, Any],
    values: dict[str, Any],
    *,
    child: bool = False,
    kind: str = "release",
) -> str:
    if config["onboarding"]["clone"].get("summary_mode", "name_template") == "template":
        return _source_summary(source, source["key"])
    if child:
        name_template = config["onboarding"]["children"].get("name_template", "{source_summary}")
    elif kind == "signoff":
        name_template = config["onboarding"]["signoff"]["name_template"]
    else:
        name_template = config["onboarding"]["name_template"]
    return format_template(name_template, values)


def _required_fields(config: dict[str, Any], stage: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in config["onboarding"].get("required_fields", []) or []:
        field = item.get("field")
        if not field:
            continue
        value = item.get("value")
        if isinstance(value, str):
            value = format_template(value, {"release_type": stage})
        result[field] = value
    return result


def _feature_values(feature: dict[str, Any], stage: str) -> dict[str, Any]:
    return {
        "feature_key": feature["key"],
        "feature_summary": field_value(get_field(feature, "summary")) or feature["key"],
        "release_type": stage,
    }


def _assignee_matches(current: Any, expected: dict[str, str] | None) -> bool:
    if expected is None:
        return True
    if not isinstance(current, dict):
        return False
    for key in ("accountId", "name", "key"):
        if expected.get(key):
            return str(current.get(key)) == expected[key]
    return False


def _feature_assignee(config: dict[str, Any], feature: dict[str, Any]) -> tuple[dict[str, str] | None, str | None]:
    assignee_config = config["onboarding"]["assignee"]
    if not assignee_config.get("apply_to_epics", True):
        return None, None
    raw = get_field(feature, assignee_config.get("source_field", "assignee"))
    if not raw:
        if assignee_config.get("require_on_feature", True):
            return None, "Feature assignee is required because the same assignee must be applied to both onboarding Epics"
        return None, None
    if isinstance(raw, dict):
        for key in ("accountId", "name", "key"):
            if raw.get(key):
                return {key: str(raw[key])}, None
        return None, "Feature assignee object has no accountId, name, or key"
    return {"name": str(raw)}, None


def _epic_payload(
    config: dict[str, Any],
    feature: dict[str, Any],
    template: dict[str, Any],
    stage: str,
    correlation: str,
    assignee: dict[str, str] | None,
    *,
    kind: str = "release",
) -> dict[str, Any]:
    onboarding = config["onboarding"]
    clone = onboarding["clone"]
    fields = _copy_all_fields(config, template)
    labels = {correlation, onboarding["labels"].get("audit", "ai-sdlc-onboarding")}
    if clone.get("copy_template_labels", True):
        labels.update(get_field(template, "labels") or [])
    fields.update(
        {
            "project": {"key": onboarding["project_key"]},
            "issuetype": {"name": field_value(get_field(template, "issuetype")) or onboarding["epic_issue_type"]},
            "summary": _clone_summary(config, template, _feature_values(feature, stage), kind=kind),
            "labels": sorted(label for label in labels if label),
            onboarding["parent"]["field"]: {"key": feature["key"]},
        }
    )
    if assignee is not None:
        fields["assignee"] = copy.deepcopy(assignee)
    fields.update(_required_fields(config, stage))
    return fields


def _child_payload(
    config: dict[str, Any],
    feature: dict[str, Any],
    epic_key: str,
    source_child: dict[str, Any],
    stage: str,
) -> dict[str, Any]:
    children = config["onboarding"]["children"]
    clone = config["onboarding"]["clone"]
    source_key = source_child["key"]
    source_summary = _source_summary(source_child, source_key)
    values = {**_feature_values(feature, stage), "source_key": source_key, "source_summary": source_summary}
    fields = _copy_all_fields(config, source_child)
    labels = {source_child_label(config, source_key), config["onboarding"]["labels"].get("audit", "ai-sdlc-onboarding")}
    if clone.get("copy_template_labels", True):
        labels.update(get_field(source_child, "labels") or [])
    fields.update(
        {
            "project": {"key": config["onboarding"]["project_key"]},
            "issuetype": {"name": field_value(get_field(source_child, "issuetype")) or "Task"},
            "summary": _clone_summary(config, source_child, values, child=True),
            "parent": {"key": epic_key},
            "labels": sorted(label for label in labels if label),
        }
    )
    return fields


def _filtered_payload(
    config: dict[str, Any],
    backend: JiraAdapter,
    fields: dict[str, Any],
) -> dict[str, Any]:
    project_key = config["onboarding"]["project_key"]
    issue_type_name = str(
        field_value(fields.get("issuetype"))
        or config["onboarding"].get("epic_issue_type", "Epic")
    )
    return backend.filter_createable_fields(project_key, issue_type_name, fields)


def _sort_children(config: dict[str, Any], children: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if config["onboarding"]["children"].get("ordering", "source") == "summary_asc":
        return sorted(children, key=lambda issue: str(field_value(get_field(issue, "summary")) or "").casefold())
    return list(children)


def _child_labels(children: list[dict[str, Any]]) -> set[str]:
    return {str(label) for child in children for label in (get_field(child, "labels") or [])}


def _internal_links(template: dict[str, Any], children: list[dict[str, Any]]) -> list[dict[str, str]]:
    nodes = [template, *children]
    keys = {node["key"] for node in nodes}
    links: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for source in nodes:
        for link in get_field(source, "issuelinks") or []:
            linked = link.get("linkedIssue") or link.get("outwardIssue") or link.get("inwardIssue") or {}
            target_key = linked.get("key")
            if target_key not in keys:
                continue
            link_type = field_value(link.get("type", {}).get("name")) or "Relates"
            direction = link.get("direction") or ("outward" if link.get("outwardIssue") else "inward")
            identity = (str(link_type), min(source["key"], target_key), max(source["key"], target_key))
            if identity in seen:
                continue
            seen.add(identity)
            links.append({"source_key": source["key"], "target_key": target_key, "link_type": str(link_type), "direction": str(direction)})
    return links


def _link_exists(backend: JiraAdapter, source_key: str, target_key: str, link_type: str) -> bool:
    source = backend.get_issue(source_key)
    for link in get_field(source, "issuelinks") or []:
        linked = link.get("linkedIssue") or link.get("outwardIssue") or link.get("inwardIssue") or {}
        if linked.get("key") == target_key and normalize_token(field_value(link.get("type", {}).get("name"))) == normalize_token(link_type):
            return True
    return False


def _clone_specs(config: dict[str, Any], feature_key: str, stage: str) -> list[dict[str, Any]]:
    specs = [{
        "clone_id": f"release-{stage}",
        "kind": "release",
        "stage": stage,
        "template_key": config["templates"][stage]["key"],
        "correlation": correlation_label(config, feature_key, stage, "release"),
        "minimum_children": config["onboarding"]["children"].get("minimum_children", 0),
    }]
    signoff = config["onboarding"]["signoff"]
    if signoff.get("enabled", True):
        specs.append({
            "clone_id": "feature-complete-signoff",
            "kind": "signoff",
            "stage": stage,
            "template_key": signoff["template_key"],
            "correlation": correlation_label(config, feature_key, stage, "signoff"),
            "minimum_children": signoff.get("minimum_children", 0),
        })
    return specs


def _plan_clone(
    spec: dict[str, Any],
    feature: dict[str, Any],
    config: dict[str, Any],
    backend: JiraAdapter,
    assignee: dict[str, str] | None,
) -> dict[str, Any]:
    template_key = spec["template_key"]
    template = backend.get_issue(template_key)
    template_children = _sort_children(config, backend.get_template_children(template_key, config["onboarding"]["children"]))
    clone: dict[str, Any] = {
        "clone_id": spec["clone_id"],
        "kind": spec["kind"],
        "template": {"key": template_key, "children": [child["key"] for child in template_children]},
        "correlation_label": spec["correlation"],
        "actions": [],
        "internal_links": _internal_links(template, template_children),
        "clone_key_map": {},
    }
    if len(template_children) < spec["minimum_children"]:
        clone.update(status="template_incomplete", errors=[f"Template {template_key} returned {len(template_children)} children; minimum is {spec['minimum_children']}"])
        return clone

    existing = backend.search_by_label(config["onboarding"]["project_key"], spec["correlation"])
    if not existing:
        # Adopt older manually-created child Epics before creating a duplicate.
        contextual_summary = _clone_summary(
            config,
            template,
            _feature_values(feature, spec["stage"]),
            kind=spec["kind"],
        )
        accepted_summaries = {_source_summary(template, template_key), contextual_summary}
        candidates = [
            issue for issue in backend.search_by_parent(config["onboarding"]["project_key"], feature["key"])
            if str(field_value(get_field(issue, "summary"))) in accepted_summaries
        ]
        if len(candidates) == 1:
            existing = candidates
    if len(existing) > 1:
        clone.update(status="duplicate_onboarding_work", errors=[f"Multiple RHAI Epics match {spec['correlation']} or its summary/parent context: " + ", ".join(issue["key"] for issue in existing)])
        return clone
    if not existing:
        clone.update(status="create")
        epic_fields = _filtered_payload(
            config,
            backend,
            _epic_payload(config, feature, template, spec["stage"], spec["correlation"], assignee, kind=spec["kind"]),
        )
        clone["actions"].append({
            "action": "create_epic",
            "clone_id": spec["clone_id"],
            "fields": epic_fields,
            "source_template": template_key,
        })
        for child in template_children:
            child_fields = _filtered_payload(
                config,
                backend,
                _child_payload(config, feature, "{onboarding_key}", child, spec["stage"]),
            )
            clone["actions"].append({
                "action": "create_child",
                "clone_id": spec["clone_id"],
                "source_key": child["key"],
                "fields_template": child_fields,
            })
        return clone

    epic = backend.get_issue(existing[0]["key"])
    epic_key = epic["key"]
    clone.update(status="reconcile", onboarding_key=epic_key)
    clone["clone_key_map"][template_key] = epic_key
    labels = set(get_field(epic, "labels") or [])
    expected_epic = _filtered_payload(
        config,
        backend,
        _epic_payload(config, feature, template, spec["stage"], spec["correlation"], assignee, kind=spec["kind"]),
    )
    expected_labels = set(expected_epic.get("labels", []))
    missing_labels = sorted(expected_labels - labels)
    if missing_labels:
        clone["actions"].append({"action": "add_epic_labels", "clone_id": spec["clone_id"], "key": epic_key, "labels": missing_labels})

    parent_key = field_value(get_field(epic, config["onboarding"]["parent"]["field"]))
    if parent_key != feature["key"]:
        clone["actions"].append({"action": "set_parent", "clone_id": spec["clone_id"], "key": epic_key, "field": config["onboarding"]["parent"]["field"], "value": {"key": feature["key"]}})
    if assignee is not None and not _assignee_matches(get_field(epic, "assignee"), assignee):
        clone["actions"].append({"action": "set_assignee", "clone_id": spec["clone_id"], "key": epic_key, "assignee": assignee})

    field_updates: dict[str, Any] = {}
    override_fields = {"project", "issuetype", "summary", "labels", "assignee", config["onboarding"]["parent"]["field"]}
    for field, expected in expected_epic.items():
        if field not in override_fields and expected not in (None, "", [], {}) and get_field(epic, field) in (None, "", [], {}):
            field_updates[field] = expected
    for item in config["onboarding"].get("required_fields", []) or []:
        field = item.get("field")
        if field in expected_epic and field_value(get_field(epic, field)) != field_value(expected_epic[field]):
            field_updates[field] = expected_epic[field]
    if field_updates:
        clone["actions"].append({"action": "update_epic_fields", "clone_id": spec["clone_id"], "key": epic_key, "fields": field_updates})

    current_children = backend.get_issue_children(epic_key, config["onboarding"]["children"])
    current_labels = _child_labels(current_children)
    for child in template_children:
        label = source_child_label(config, child["key"])
        if label in current_labels:
            continue
        desired_summary = _clone_summary(
            config,
            child,
            {**_feature_values(feature, spec["stage"]), "source_key": child["key"], "source_summary": field_value(get_field(child, "summary")) or child["key"]},
            child=True,
        )
        match = next(
            (current for current in current_children if str(field_value(get_field(current, "summary"))) == desired_summary and label not in current_labels),
            None,
        )
        if match:
            clone["clone_key_map"][child["key"]] = match["key"]
            clone["actions"].append({"action": "add_child_source_label", "clone_id": spec["clone_id"], "key": match["key"], "label": label})
        else:
            child_fields = _filtered_payload(
                config,
                backend,
                _child_payload(config, feature, epic_key, child, spec["stage"]),
            )
            clone["actions"].append({
                "action": "create_child",
                "clone_id": spec["clone_id"],
                "source_key": child["key"],
                "fields_template": child_fields,
            })
    for current in current_children:
        for label in get_field(current, "labels") or []:
            for child in template_children:
                if str(label) == source_child_label(config, child["key"]):
                    clone["clone_key_map"][child["key"]] = current["key"]
    if not clone["actions"]:
        clone["status"] = "already_satisfied"
    return clone


def create_plan(
    feature_key: str,
    config: dict[str, Any],
    backend: JiraAdapter,
    *,
    previous_release_type: str | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema_version": "2.0",
        "status": "planned",
        "event": "release_type_changed",
        "feature_key": feature_key,
        "previous_release_type": previous_release_type,
        "actions": [],
        "clones": [],
        "warnings": [],
        "errors": [],
        "resumable": False,
        "config_sha256": config_digest(config),
    }
    feature = backend.get_issue(feature_key)
    feature_project = field_value(get_field(feature, "project"))
    feature_type = field_value(get_field(feature, "issuetype"))
    report["feature"] = {"project": feature_project, "issue_type": feature_type, "summary": field_value(get_field(feature, "summary"))}
    if feature_project != config["feature"]["project_key"] or normalize_token(feature_type) != normalize_token(config["feature"]["issue_type"]):
        report.update(status="invalid_feature", errors=[f"{feature_key} must be a {config['feature']['issue_type']} in {config['feature']['project_key']}"])
        return report

    raw_release_type = get_field(feature, config["feature"]["release_type"]["field"])
    stage = normalize_release_type(raw_release_type, config)
    report["release_type"] = {"canonical": stage, "raw": raw_release_type}
    if not stage:
        report.update(status="invalid_release_type", errors=[f"Release type {field_value(raw_release_type)!r} is missing or does not match a configured template alias"], resumable=True)
        return report

    assignee, assignee_error = _feature_assignee(config, feature)
    report["assignee"] = assignee
    if assignee_error:
        report.update(status="missing_feature_assignee", errors=[assignee_error], resumable=True)
        return report

    for spec in _clone_specs(config, feature_key, stage):
        clone = _plan_clone(spec, feature, config, backend, assignee)
        report["clones"].append(clone)
        report["actions"].extend(clone.get("actions", []))
        report["errors"].extend(clone.get("errors", []))
        if clone["status"] in {"template_incomplete", "duplicate_onboarding_work"}:
            report["resumable"] = clone["status"] == "template_incomplete"
    if report["errors"]:
        report["status"] = "blocked"
        return report
    statuses = {clone["status"] for clone in report["clones"]}
    report["status"] = "create" if "create" in statuses else ("reconcile" if "reconcile" in statuses else "already_satisfied")
    return report


def execute_plan(plan: dict[str, Any], config: dict[str, Any], backend: JiraAdapter) -> dict[str, Any]:
    report = copy.deepcopy(plan)
    report["executed_actions"] = []
    if report["status"] not in {"create", "reconcile"}:
        return report

    feature_key = report["feature_key"]
    epic_keys: dict[str, str] = {clone["clone_id"]: clone["onboarding_key"] for clone in report["clones"] if clone.get("onboarding_key")}
    clone_maps: dict[str, dict[str, str]] = {clone["clone_id"]: dict(clone.get("clone_key_map", {})) for clone in report["clones"]}
    try:
        for action in plan.get("actions", []):
            name = action["action"]
            clone_id = action["clone_id"]
            if name == "create_epic":
                epic_key = backend.create_issue(copy.deepcopy(action["fields"]))
                epic_keys[clone_id] = epic_key
                clone_maps.setdefault(clone_id, {})[action["source_template"]] = epic_key
                for clone in report["clones"]:
                    if clone["clone_id"] == clone_id:
                        clone["onboarding_key"] = epic_key
                        break
                report["executed_actions"].append({"action": name, "clone_id": clone_id, "key": epic_key})
            elif name == "create_child":
                epic_key = epic_keys.get(clone_id)
                if not epic_key:
                    raise AdapterError("Cannot create a child before the onboarding Epic exists", retryable=True)
                fields = copy.deepcopy(action["fields_template"])
                fields["summary"] = fields.get("summary", "").replace("{onboarding_key}", epic_key)
                fields["parent"] = {"key": epic_key}
                child_key = backend.create_issue(fields)
                clone_maps.setdefault(clone_id, {})[action["source_key"]] = child_key
                report["executed_actions"].append({"action": name, "clone_id": clone_id, "key": child_key, "source_key": action["source_key"]})
            elif name == "add_epic_labels":
                issue = backend.get_issue(action["key"])
                labels = set(get_field(issue, "labels") or []) | set(action["labels"])
                backend.update_issue(action["key"], {"labels": sorted(labels)})
                report["executed_actions"].append({"action": name, "clone_id": clone_id, "key": action["key"]})
            elif name == "set_parent":
                backend.update_issue(action["key"], {action["field"]: action["value"]})
                report["executed_actions"].append({"action": name, "clone_id": clone_id, "key": action["key"]})
            elif name == "set_assignee":
                backend.update_issue(action["key"], {"assignee": action["assignee"]})
                report["executed_actions"].append({"action": name, "clone_id": clone_id, "key": action["key"]})
            elif name == "update_epic_fields":
                backend.update_issue(action["key"], action["fields"])
                report["executed_actions"].append({"action": name, "clone_id": clone_id, "key": action["key"], "fields": sorted(action["fields"])})
            elif name == "add_child_source_label":
                issue = backend.get_issue(action["key"])
                labels = list(get_field(issue, "labels") or [])
                labels.append(action["label"])
                backend.update_issue(action["key"], {"labels": sorted(set(labels))})
                report["executed_actions"].append({"action": name, "clone_id": clone_id, "key": action["key"]})

        if config["onboarding"]["clone"].get("preserve_internal_links", True):
            for clone in report["clones"]:
                clone_id = clone["clone_id"]
                mapping = clone_maps.get(clone_id, {})
                for link in clone.get("internal_links", []):
                    source_key = mapping.get(link["source_key"])
                    target_key = mapping.get(link["target_key"])
                    if not source_key or not target_key or _link_exists(backend, source_key, target_key, link["link_type"]):
                        continue
                    backend.create_issue_link({"link_type": link["link_type"], "direction": link["direction"]}, source_key, target_key)
                    report["executed_actions"].append({"action": "clone_internal_link", "clone_id": clone_id, "key": source_key, "target_key": target_key, "link_type": link["link_type"]})
        report["onboarding_keys"] = epic_keys
        verification = verify_onboarding(feature_key, config, backend)
        # Jira search is eventually consistent. Newly created children can be
        # absent from JQL results for a few seconds immediately after creation.
        for delay in (1, 2, 4):
            if verification["valid"]:
                break
            time.sleep(delay)
            verification = verify_onboarding(feature_key, config, backend)
        report["verification"] = verification
        if verification["valid"]:
            report["status"] = "already_satisfied" if not report["executed_actions"] else "complete"
        else:
            report.update(status="verification_failed", errors=verification["errors"], resumable=True)
    except (AdapterError, ConfigError, KeyError, ValueError) as exc:
        report.update(status="failed_resumable", errors=[str(exc)], resumable=bool(getattr(exc, "retryable", True)))
    return report


def verify_onboarding(feature_key: str, config: dict[str, Any], backend: JiraAdapter) -> dict[str, Any]:
    result: dict[str, Any] = {"valid": False, "feature_key": feature_key, "errors": [], "warnings": [], "clones": []}
    try:
        feature = backend.get_issue(feature_key)
        stage = normalize_release_type(get_field(feature, config["feature"]["release_type"]["field"]), config)
        result["release_type"] = stage
        if not stage:
            result["errors"].append("Feature release type is missing or unrecognized")
            return result
        assignee, assignee_error = _feature_assignee(config, feature)
        result["assignee"] = assignee
        if assignee_error:
            result["errors"].append(assignee_error)
            return result
        for spec in _clone_specs(config, feature_key, stage):
            clone_result: dict[str, Any] = {"clone_id": spec["clone_id"], "kind": spec["kind"], "template_key": spec["template_key"]}
            result["clones"].append(clone_result)
            matches = backend.search_by_label(config["onboarding"]["project_key"], spec["correlation"])
            if len(matches) != 1:
                result["errors"].append(f"Expected exactly one RHAI Epic for {spec['correlation']}; found {len(matches)}")
                continue
            epic = backend.get_issue(matches[0]["key"])
            clone_result["onboarding_key"] = epic["key"]
            template = backend.get_issue(spec["template_key"])
            expected_epic = _filtered_payload(
                config,
                backend,
                _epic_payload(config, feature, template, stage, spec["correlation"], assignee, kind=spec["kind"]),
            )
            parent_key = field_value(get_field(epic, config["onboarding"]["parent"]["field"]))
            if parent_key != feature_key:
                result["errors"].append(f"Onboarding Epic {epic['key']} parent is {parent_key!r}, expected {feature_key}")
            if assignee is not None and not _assignee_matches(get_field(epic, "assignee"), assignee):
                result["errors"].append(f"Onboarding Epic {epic['key']} assignee does not match the Feature assignee")
            override_fields = {"project", "issuetype", "summary", "labels", "assignee", config["onboarding"]["parent"]["field"]}
            for field, expected in expected_epic.items():
                if field not in override_fields and expected not in (None, "", [], {}) and get_field(epic, field) in (None, "", [], {}):
                    result["errors"].append(f"Onboarding Epic {epic['key']} is missing cloned field {field}")
            for item in config["onboarding"].get("required_fields", []) or []:
                field = item.get("field")
                if field in expected_epic and field_value(get_field(epic, field)) != field_value(expected_epic[field]):
                    result["errors"].append(f"Onboarding Epic {epic['key']} has an incorrect required field {field}")
            template_children = backend.get_template_children(spec["template_key"], config["onboarding"]["children"])
            current_children = backend.get_issue_children(epic["key"], config["onboarding"]["children"])
            current_labels = _child_labels(current_children)
            clone_key_map: dict[str, str] = {spec["template_key"]: epic["key"]}
            for child in template_children:
                label = source_child_label(config, child["key"])
                if label not in current_labels:
                    result["errors"].append(f"Missing onboarding child for source template {child['key']} in {spec['clone_id']}")
                    continue
                for current in current_children:
                    if label in (get_field(current, "labels") or []):
                        clone_key_map[child["key"]] = current["key"]
                        break
            if config["onboarding"]["clone"].get("preserve_internal_links", True):
                for link in _internal_links(template, template_children):
                    source_key = clone_key_map.get(link["source_key"])
                    target_key = clone_key_map.get(link["target_key"])
                    if source_key and target_key and not _link_exists(backend, source_key, target_key, link["link_type"]):
                        result["errors"].append(f"Missing cloned internal link {link['source_key']} -> {link['target_key']} in {spec['clone_id']}")
        result["valid"] = not result["errors"]
    except (AdapterError, ConfigError, KeyError, ValueError) as exc:
        result["errors"].append(str(exc))
    return result
