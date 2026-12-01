"""Shared jira-emulator fixtures and sample-data seeding for integration tests."""

from __future__ import annotations

import base64
import copy
import json
import os
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DATA = ROOT / "examples" / "jira_sample.json"
EXAMPLE_CONFIG = ROOT / "config" / "onboarding-policy.example.yaml"


def _find_free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _jira_request(base_url: str, method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    credentials = base64.b64encode(b"admin:admin").decode()
    request = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise AssertionError(f"Jira request failed {method} {path}: HTTP {exc.code}: {detail}") from exc


@pytest.fixture(scope="session")
def jira_emu():
    port = _find_free_port()
    attachment_dir = tempfile.mkdtemp(prefix="rhaistrat-onboarding-attachments-")
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite://"
    os.environ["AUTH_MODE"] = "none"
    os.environ["SEED_DATA"] = "true"
    os.environ["ATTACHMENT_DIR"] = attachment_dir
    os.environ["BASE_URL"] = f"http://127.0.0.1:{port}"

    from jira_emulator.services import seed_service

    if not any(project["key"] == "RHAI" for project in seed_service.PROJECTS):
        seed_service.PROJECTS = seed_service.PROJECTS + [
            {"key": "RHAI", "name": "Red Hat AI Integrations", "description": "Onboarding work"}
        ]
    seed_service.PROJECT_ISSUE_TYPES["RHAI"] = ["Epic", "Task", "Sub-task"]
    seed_service.PROJECT_WORKFLOWS["RHAI"] = "Default Workflow"
    seed_service.PROJECT_ISSUE_TYPES["RHAISTRAT"] = ["Feature", "Initiative", "Epic", "Sub-task"]

    from jira_emulator.config import get_settings

    get_settings.cache_clear()
    from jira_emulator.database import reset_engine

    reset_engine()
    import uvicorn
    from jira_emulator.app import create_app

    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            urllib.request.urlopen(f"{base_url}/", timeout=1)
            break
        except Exception:
            time.sleep(0.05)
    else:
        raise RuntimeError("jira-emulator did not become ready")

    yield base_url
    server.should_exit = True


class JiraHelper:
    def __init__(self, url: str):
        self.url = url

    def request(self, method: str, path: str, body: dict | None = None):
        return _jira_request(self.url, method, path, body)

    def reset(self) -> None:
        self.request("POST", "/api/admin/reset")

    def create(self, project: str, issue_type: str, summary: str, **extra) -> str:
        fields = {
            "project": {"key": project},
            "issuetype": {"name": issue_type},
            "summary": summary,
        }
        if "assignee" in extra:
            assignee = extra.pop("assignee")
            if assignee:
                fields["assignee"] = {"name": assignee}
        fields.update(copy.deepcopy(extra))
        result = self.request("POST", "/rest/api/3/issue", {"fields": fields})
        return result["key"]

    def get(self, key: str) -> dict:
        return self.request("GET", f"/rest/api/3/issue/{key}")

    def search(self, jql: str, fields: str = "key,summary,labels,parent,issuetype") -> list[dict]:
        from urllib.parse import quote

        data = self.request("GET", f"/rest/api/3/search/jql?jql={quote(jql, safe='')}&fields={fields}")
        return data.get("issues", [])

    def link(self, type_name: str, inward_key: str, outward_key: str) -> None:
        self.request(
            "POST",
            "/rest/api/3/issueLink",
            {
                "type": {"name": type_name},
                "inwardIssue": {"key": inward_key},
                "outwardIssue": {"key": outward_key},
            },
        )


@pytest.fixture
def jira(jira_emu):
    helper = JiraHelper(jira_emu)
    helper.reset()
    return helper


def _create_template(jira: JiraHelper, scenario: dict) -> dict:
    epic_key = jira.create(
        scenario["project"],
        scenario["issue_type"],
        scenario["summary"],
        **scenario.get("fields", {}),
    )
    children = []
    for child in scenario.get("children", []):
        child_key = jira.create(
            scenario["project"],
            child["issue_type"],
            child["summary"],
            parent={"key": epic_key},
            **child.get("fields", {}),
        )
        children.append(child_key)
    if children:
        jira.link("Relates", epic_key, children[0])
    return {"key": epic_key, "children": children}


def _configuration(templates: dict[str, dict], signoff: dict) -> dict:
    config = copy.deepcopy(yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8")))
    config["feature"]["release_type"]["field"] = "customfield_100"
    config["permissions"]["service_account"] = "svc-ai-sdlc"
    config["validation"]["allow_placeholders"] = False
    config["execution"]["mode"] = "production"
    config["execution"]["production_enabled"] = True
    for stage in ("DevPreview", "TechPreview", "GA"):
        config["templates"][stage]["key"] = templates[stage]["key"]
    config["onboarding"]["signoff"]["template_key"] = signoff["key"]
    return config


@pytest.fixture
def scenario(jira, monkeypatch):
    data = json.loads(SAMPLE_DATA.read_text(encoding="utf-8"))
    templates = {name: _create_template(jira, spec) for name, spec in data["templates"].items() if name != "signoff"}
    signoff = _create_template(jira, data["templates"]["signoff"])
    features = {}
    for name, spec in data["features"].items():
        extra = {}
        if spec.get("release_type"):
            extra["customfield_100"] = spec["release_type"]
        if spec.get("assignee"):
            extra["assignee"] = spec["assignee"]
        features[name] = jira.create(spec["project"], spec["issue_type"], spec["summary"], **extra)
    config = _configuration(templates, signoff)
    monkeypatch.setenv("JIRA_SERVER", jira.url)
    monkeypatch.setenv("JIRA_USER", "admin")
    monkeypatch.setenv("JIRA_TOKEN", "admin")
    return {
        "jira": jira,
        "templates": templates,
        "signoff": signoff,
        "features": features,
        "config": config,
    }


def adf_text(value) -> str:
    if isinstance(value, str):
        return value
    texts = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text":
                texts.append(node.get("text", ""))
            for child in node.get("content", []) or []:
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return " ".join(text for text in texts if text)
