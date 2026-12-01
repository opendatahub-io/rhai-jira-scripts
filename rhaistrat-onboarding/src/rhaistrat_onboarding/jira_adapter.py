"""Jira Cloud REST adapter used by the deterministic onboarding plugin."""

from __future__ import annotations

import base64
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from typing import Any


class AdapterError(RuntimeError):
    """A Jira operation failed in a way the pipeline can report explicitly."""

    def __init__(self, message: str, *, retryable: bool = True, status_code: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


class JiraAdapter(ABC):
    @abstractmethod
    def get_issue(self, key: str) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def search(self, jql: str, *, limit: int = 100) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def search_by_label(self, project_key: str, label: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def search_by_parent(self, project_key: str, parent_key: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def get_template_children(self, template_key: str, children_config: dict[str, Any]) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def get_issue_children(self, key: str, children_config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def create_issue(self, fields: dict[str, Any]) -> str:
        raise NotImplementedError

    @abstractmethod
    def filter_createable_fields(
        self,
        project_key: str,
        issue_type_name: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def filter_createable_fields(
        self,
        project_key: str,
        issue_type_name: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.filter_createable:
            return fields
        allowed = self._createable_fields(project_key, issue_type_name)
        return {
            name: value
            for name, value in fields.items()
            if name in allowed and value not in (None, "", [], {})
        }

    def update_issue(self, key: str, fields: dict[str, Any]) -> None:
        raise NotImplementedError

    @abstractmethod
    def create_issue_link(self, relationship: dict[str, Any], source_key: str, target_key: str) -> None:
        raise NotImplementedError


def _field_value(value: Any) -> Any:
    if isinstance(value, dict):
        for key in ("value", "key", "name"):
            if key in value:
                return value[key]
    return value


class JiraAdapterRest(JiraAdapter):
    """Jira Cloud REST v3 adapter using JIRA_SERVER/JIRA_USER/JIRA_TOKEN."""

    def __init__(self, jira_config: dict[str, Any]):
        self.server = os.environ.get("JIRA_SERVER", "").rstrip("/")
        self.user = os.environ.get("JIRA_USER", "")
        self.token = os.environ.get("JIRA_TOKEN", "")
        self.api_version = str(jira_config.get("api_version", "3"))
        self.auth_scheme = str(jira_config.get("auth_scheme", "basic")).lower()
        self.verify_tls = bool(jira_config.get("verify_tls", True))
        self.timeout = int(jira_config.get("timeout_seconds", 60))
        self.filter_createable = bool(jira_config.get("filter_createable_fields", False))
        self._createable_fields_cache: dict[tuple[str, str], set[str]] = {}
        self._headers = self._build_headers()

    def _build_headers(self) -> dict[str, str]:
        if not self.server:
            raise AdapterError("JIRA_SERVER is required", retryable=False)
        if not self.token:
            raise AdapterError("JIRA_TOKEN is required", retryable=False)
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.auth_scheme == "basic":
            if not self.user:
                raise AdapterError("JIRA_USER is required for basic authentication", retryable=False)
            encoded = base64.b64encode(f"{self.user}:{self.token}".encode()).decode()
            headers["Authorization"] = f"Basic {encoded}"
        elif self.auth_scheme == "bearer":
            headers["Authorization"] = f"Bearer {self.token}"
        else:
            raise AdapterError(f"Unsupported Jira auth scheme: {self.auth_scheme}", retryable=False)
        return headers

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.server}{path}"
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=body, headers=self._headers, method=method)
        context = None if self.verify_tls else ssl._create_unverified_context()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=context) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:2000]
            retryable = exc.code in {408, 425, 429} or exc.code >= 500
            raise AdapterError(
                f"Jira {method} {path} returned HTTP {exc.code}: {detail}",
                retryable=retryable,
                status_code=exc.code,
            ) from exc
        except urllib.error.URLError as exc:
            raise AdapterError(f"Jira {method} {path} failed: {exc.reason}", retryable=True) from exc

    def _api(self, suffix: str) -> str:
        return f"/rest/api/{self.api_version}{suffix}"

    def get_issue(self, key: str) -> dict[str, Any]:
        return self._request("GET", self._api(f"/issue/{urllib.parse.quote(key)}"))

    def search(self, jql: str, *, limit: int = 100) -> list[dict[str, Any]]:
        result = self._request(
            "POST",
            "/rest/api/3/search/jql",
            {"jql": jql, "maxResults": min(limit, 100), "fields": ["*all"]},
        )
        return result.get("issues", [])

    def search_by_label(self, project_key: str, label: str) -> list[dict[str, Any]]:
        safe_label = label.replace('"', '\\"')
        return self.search(f'project = "{project_key}" AND labels = "{safe_label}" ORDER BY created ASC')

    def search_by_parent(self, project_key: str, parent_key: str) -> list[dict[str, Any]]:
        safe_project = project_key.replace('"', '\\"')
        safe_parent = parent_key.replace('"', '\\"')
        return self.search(
            f'project = "{safe_project}" AND parent = "{safe_parent}" AND issuetype = Epic ORDER BY created ASC'
        )

    def _children_by_jql(self, key: str, children_config: dict[str, Any]) -> list[dict[str, Any]]:
        jql_template = children_config.get("jql", "")
        if not jql_template:
            raise AdapterError("children.discovery is jql but children.jql is empty", retryable=False)
        return self.search(jql_template.format(key=key))

    def get_template_children(self, template_key: str, children_config: dict[str, Any]) -> list[dict[str, Any]]:
        if children_config.get("discovery", "subtasks") == "jql":
            return self._children_by_jql(template_key, children_config)
        issue = self.get_issue(template_key)
        keys = [item.get("key") for item in issue.get("fields", {}).get("subtasks", [])]
        return [self.get_issue(child_key) for child_key in keys if child_key]

    def get_issue_children(self, key: str, children_config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        children_config = children_config or {"discovery": "subtasks"}
        if children_config.get("discovery", "subtasks") == "jql":
            return self._children_by_jql(key, children_config)
        issue = self.get_issue(key)
        keys = [item.get("key") for item in issue.get("fields", {}).get("subtasks", [])]
        return [self.get_issue(child_key) for child_key in keys if child_key]

    def _createable_fields(self, project_key: str, issue_type_name: str) -> set[str]:
        cache_key = (project_key, issue_type_name.casefold())
        if cache_key in self._createable_fields_cache:
            return self._createable_fields_cache[cache_key]
        project = urllib.parse.quote(project_key, safe="")
        listing = self._request("GET", f"/rest/api/3/issue/createmeta/{project}/issuetypes")
        issue_type = next(
            (
                item for item in listing.get("issueTypes", [])
                if str(item.get("name", "")).casefold() == issue_type_name.casefold()
            ),
            None,
        )
        if not issue_type or not issue_type.get("id"):
            raise AdapterError(f"Could not resolve issue type {issue_type_name!r} in {project_key}", retryable=False)
        meta = self._request(
            "GET",
            f"/rest/api/3/issue/createmeta/{project}/issuetypes/{urllib.parse.quote(str(issue_type['id']), safe='')}",
        )
        field_ids = {str(item["fieldId"]) for item in meta.get("fields", []) if item.get("fieldId")}
        self._createable_fields_cache[cache_key] = field_ids
        return field_ids

    def create_issue(self, fields: dict[str, Any]) -> str:
        project_key = str((fields.get("project") or {}).get("key", ""))
        issue_type_name = str(_field_value(fields.get("issuetype")) or "")
        if not project_key or not issue_type_name:
            raise AdapterError("Create payload must include project and issue type", retryable=False)
        payload = self.filter_createable_fields(project_key, issue_type_name, fields)
        result = self._request("POST", self._api("/issue"), {"fields": payload})
        key = result.get("key")
        if not key:
            raise AdapterError("Jira create issue response did not include a key", retryable=True)
        return key

    def filter_createable_fields(
        self,
        project_key: str,
        issue_type_name: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.filter_createable:
            return fields
        allowed = self._createable_fields(project_key, issue_type_name)
        return {
            name: value
            for name, value in fields.items()
            if name in allowed and value not in (None, "", [], {})
        }

    def update_issue(self, key: str, fields: dict[str, Any]) -> None:
        self._request("PUT", self._api(f"/issue/{urllib.parse.quote(key)}"), {"fields": fields})

    def create_issue_link(self, relationship: dict[str, Any], source_key: str, target_key: str) -> None:
        link_type = relationship.get("link_type", "Relates")
        direction = relationship.get("direction", "outward")
        payload = {"type": {"name": link_type}}
        if direction == "outward":
            payload.update({"inwardIssue": {"key": source_key}, "outwardIssue": {"key": target_key}})
        else:
            payload.update({"inwardIssue": {"key": target_key}, "outwardIssue": {"key": source_key}})
        self._request("POST", self._api("/issueLink"), payload)


def field_value(value: Any) -> Any:
    """Return the value of a Jira option-like field."""
    return _field_value(value)
