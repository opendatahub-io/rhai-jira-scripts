from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from rhaistrat_onboarding.jira_adapter import JiraAdapterRest
from rhaistrat_onboarding.workflow import (
    create_plan,
    execute_plan,
    validate_config,
    verify_onboarding,
)

ROOT = Path(__file__).resolve().parents[1]


def run(scenario: dict, feature_name: str, previous: str | None = None) -> dict:
    adapter = JiraAdapterRest(scenario["config"]["jira"])
    key = scenario["features"][feature_name]
    plan = create_plan(key, scenario["config"], adapter, previous_release_type=previous)
    return execute_plan(plan, scenario["config"], adapter)


def created_epics(jira, project: str = "RHAI") -> list[dict]:
    issues = jira.search(
        f'project = {project} AND issuetype = Epic AND labels = "ai-sdlc-onboarding" ORDER BY key ASC'
    )
    return [issue for issue in issues]


def child_summaries(jira, key: str) -> list[str]:
    issue = jira.get(key)
    return [item["fields"]["summary"] for item in issue["fields"].get("subtasks", [])]


def source_labels(config: dict, keys: list[str]) -> set[str]:
    import re

    labels = set()
    for key in keys:
        labels.add(re.sub(r"[^a-z0-9_.:-]+", "-", f"onboarding-src-{key}".casefold()))
    return labels


def test_dev_preview_creates_release_and_signoff_epics(scenario):
    result = run(scenario, "dev_preview")
    assert result["status"] == "complete", result
    epics = created_epics(scenario["jira"])
    onboarding = epics
    assert len(onboarding) == 2
    for epic in onboarding:
        full = scenario["jira"].get(epic["key"])
        assert full["fields"]["project"]["key"] == "RHAI"
        assert full["fields"]["parent"]["key"] == scenario["features"]["dev_preview"]
        assert full["fields"]["assignee"]["name"] == "admin"
    assert child_summaries(scenario["jira"], onboarding[0]["key"]) == [
        "Security and scanning readiness",
        "Component mapping",
    ]
    assert child_summaries(scenario["jira"], onboarding[1]["key"]) == ["Product signoff review"]
    assert verify_onboarding(scenario["features"]["dev_preview"], scenario["config"], JiraAdapterRest(scenario["config"]["jira"]))["valid"]


def test_full_template_content_and_internal_links_are_cloned(scenario):
    result = run(scenario, "dev_preview")
    assert result["status"] == "complete", result
    release_key = next(clone["onboarding_key"] for clone in result["clones"] if clone["kind"] == "release")
    release = scenario["jira"].get(release_key)
    assert release["fields"]["customfield_200"] == "Template checklist"
    assert "approved-onboarding-template" in release["fields"]["labels"]
    children = scenario["jira"].get(release_key)["fields"]["subtasks"]
    first_child = scenario["jira"].get(children[0]["key"])
    assert first_child["fields"]["customfield_201"] == "Child checklist"
    links = release["fields"].get("issuelinks", [])
    assert any((link.get("outwardIssue") or link.get("inwardIssue") or {}).get("key") == children[0]["key"] for link in links)


def test_tech_preview_and_ga_select_the_correct_templates(scenario):
    tp = run(scenario, "tech_preview")
    assert tp["status"] == "complete", tp
    tp_release = next(clone for clone in tp["clones"] if clone["kind"] == "release")
    assert tp_release["template"]["key"] == scenario["templates"]["TechPreview"]["key"]

    scenario["jira"].request(
        "PUT",
        f"/rest/api/3/issue/{scenario['features']['ga']}",
        {"fields": {"customfield_100": "GA"}},
    )
    ga = run(scenario, "ga")
    assert ga["status"] == "complete", ga
    ga_release = next(clone for clone in ga["clones"] if clone["kind"] == "release")
    assert ga_release["template"]["key"] == scenario["templates"]["GA"]["key"]


def test_release_transition_reuses_signoff_and_keeps_old_release_epic(scenario):
    first = run(scenario, "dev_preview")
    assert first["status"] == "complete", first
    dp_key = next(clone["onboarding_key"] for clone in first["clones"] if clone["kind"] == "release")
    signoff_key = next(clone["onboarding_key"] for clone in first["clones"] if clone["kind"] == "signoff")

    scenario["jira"].request(
        "PUT",
        f"/rest/api/3/issue/{scenario['features']['dev_preview']}",
        {"fields": {"customfield_100": "Tech Preview"}},
    )
    second = run(scenario, "dev_preview", previous="Dev Preview")
    assert second["status"] == "complete", second
    tp_key = next(clone["onboarding_key"] for clone in second["clones"] if clone["kind"] == "release")
    reused_signoff = next(clone["onboarding_key"] for clone in second["clones"] if clone["kind"] == "signoff")
    assert tp_key != dp_key
    assert reused_signoff == signoff_key
    assert scenario["jira"].get(dp_key)["fields"]["summary"].endswith("[DevPreview]")


def test_source_templates_are_never_modified(scenario):
    keys = [scenario["templates"][stage]["key"] for stage in ("DevPreview", "TechPreview", "GA")]
    keys += [scenario["signoff"]["key"]]
    keys += [child for stage in ("DevPreview", "TechPreview", "GA") for child in scenario["templates"][stage]["children"]]
    keys += scenario["signoff"]["children"]
    before = {key: scenario["jira"].get(key) for key in keys}
    assert run(scenario, "dev_preview")["status"] == "complete"
    for key in keys:
        assert scenario["jira"].get(key) == before[key]


def test_second_run_is_idempotent(scenario):
    first = run(scenario, "dev_preview")
    assert first["status"] == "complete", first
    epic_count = len(created_epics(scenario["jira"]))
    second = run(scenario, "dev_preview")
    assert second["status"] == "already_satisfied", second
    assert len(created_epics(scenario["jira"])) == epic_count


def test_incomplete_epic_is_reconciled(scenario):
    first = run(scenario, "dev_preview")
    assert first["status"] == "complete", first
    release_key = next(clone["onboarding_key"] for clone in first["clones"] if clone["kind"] == "release")
    issue = scenario["jira"].get(release_key)
    child_to_delete = issue["fields"]["subtasks"][1]["key"]
    scenario["jira"].request("DELETE", f"/rest/api/3/issue/{child_to_delete}")
    scenario["jira"].request("PUT", f"/rest/api/3/issue/{release_key}", {"fields": {"description": None}})

    second = run(scenario, "dev_preview")
    assert second["status"] == "complete", second
    restored = scenario["jira"].get(release_key)
    assert len(restored["fields"]["subtasks"]) == 2
    assert restored["fields"]["description"]


def test_manual_release_epic_is_adopted(scenario):
    feature = scenario["features"]["ga"]
    template_key = scenario["templates"]["GA"]["key"]
    template_summary = scenario["jira"].get(template_key)["fields"]["summary"]
    manual = scenario["jira"].create(
        "RHAI",
        "Epic",
        template_summary,
        parent={"key": feature},
        assignee="admin",
    )
    result = run(scenario, "ga")
    assert result["status"] == "complete", result
    release_key = next(clone["onboarding_key"] for clone in result["clones"] if clone["kind"] == "release")
    assert release_key == manual
    assert "rhaistrat-onboarding-" in " ".join(scenario["jira"].get(manual)["fields"]["labels"])


def test_missing_assignee_and_release_type_fail_without_writes(scenario):
    adapter = JiraAdapterRest(scenario["config"]["jira"])
    before = created_epics(scenario["jira"])
    missing_assignee = create_plan(scenario["features"]["missing_assignee"], scenario["config"], adapter)
    assert missing_assignee["status"] == "missing_feature_assignee"
    missing_release = create_plan(scenario["features"]["missing_release_type"], scenario["config"], adapter)
    assert missing_release["status"] == "invalid_release_type"
    assert created_epics(scenario["jira"]) == before


def test_cli_reads_event_json_and_executes(scenario, tmp_path, monkeypatch):
    config_path = tmp_path / "policy.yaml"
    config_path.write_text(yaml.safe_dump(scenario["config"], sort_keys=False), encoding="utf-8")
    env = dict(os.environ)
    env.update(
        PYTHONPATH=str(ROOT / "src"),
        JIRA_SERVER=scenario["jira"].url,
        JIRA_USER="admin",
        JIRA_TOKEN="admin",
    )
    event = json.dumps({"feature_key": scenario["features"]["dev_preview"], "previous_release_type": None})
    result = subprocess.run(
        [sys.executable, "-m", "rhaistrat_onboarding", "run", "--config", str(config_path), "--input-json", event, "--execute"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "complete"


def test_preflight_reports_all_templates(scenario, tmp_path):
    config_path = tmp_path / "policy.yaml"
    config_path.write_text(yaml.safe_dump(scenario["config"], sort_keys=False), encoding="utf-8")
    env = dict(os.environ)
    env.update(
        PYTHONPATH=str(ROOT / "src"),
        JIRA_SERVER=scenario["jira"].url,
        JIRA_USER="admin",
        JIRA_TOKEN="admin",
    )
    result = subprocess.run(
        [sys.executable, "-m", "rhaistrat_onboarding.preflight", "--config", str(config_path), "--feature", scenario["features"]["dev_preview"]],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["valid"] is True
    assert {item["kind"] for item in payload["templates"]} == {"release:DevPreview", "release:TechPreview", "release:GA", "signoff"}


def test_config_requires_real_release_field_for_production():
    config = yaml.safe_load((ROOT / "config" / "onboarding-policy.example.yaml").read_text(encoding="utf-8"))
    result = validate_config(config, production=True)
    assert result["valid"] is False
    assert any("feature.release_type.field" in error for error in result["errors"])
