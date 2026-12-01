#!/usr/bin/env python3
"""Deterministic RHAISTRAT onboarding plugin CLI."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .jira_adapter import AdapterError, JiraAdapterRest
from .workflow import ConfigError, create_plan, execute_plan, load_config, validate_config, verify_onboarding


def _json_dump(value: object) -> str:
    return json.dumps(value, indent=2, sort_keys=True, default=str)


def _write_output(value: object, path: str | None) -> None:
    rendered = _json_dump(value)
    if path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


def _feature_from_input(raw: str | None) -> tuple[str, str | None]:
    if raw:
        payload = json.loads(raw)
        return str(payload["feature_key"]), payload.get("previous_release_type")
    feature = os.environ.get("FEATURE_KEY") or os.environ.get("JIRA_ISSUE_KEY")
    if not feature:
        raise ConfigError("Provide --feature, --input-json, or FEATURE_KEY/JIRA_ISSUE_KEY")
    return feature, os.environ.get("PREVIOUS_RELEASE_TYPE")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser("validate", help="Validate policy structure and production readiness")
    validate.add_argument("--config", default=os.environ.get("ONBOARDING_POLICY"))
    validate.add_argument("--production", action="store_true")

    for name in ("run", "verify"):
        command = subparsers.add_parser(
            name,
            help="Plan/apply onboarding work" if name == "run" else "Verify existing onboarding work",
        )
        command.add_argument("--config", default=os.environ.get("ONBOARDING_POLICY"))
        command.add_argument("--feature", help="RHAISTRAT Feature key; defaults to FEATURE_KEY")
        command.add_argument("--input-json", help="JSON event object with feature_key and optional previous_release_type")
        command.add_argument("--output")
        if name == "run":
            command.add_argument("--execute", action="store_true", help="Mutate Jira; omitted means dry run")
            command.add_argument("--previous-release-type", help="Optional audit value; current Jira value is authoritative")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if not args.config:
            raise ConfigError("Provide --config or set ONBOARDING_POLICY")
        config = load_config(args.config)
        if args.command == "validate":
            result = validate_config(config, production=args.production)
            _write_output(result, None)
            return 0 if result["valid"] else 1

        production = bool(args.command == "run" and args.execute)
        validation = validate_config(config, production=production)
        if not validation["valid"]:
            _write_output({"status": "invalid_config", "validation": validation}, None)
            return 2

        adapter = JiraAdapterRest(config["jira"])
        if args.command == "verify":
            feature, _ = _feature_from_input(args.input_json) if args.input_json else (args.feature, None)
            if not feature:
                raise ConfigError("Provide --feature, --input-json, or FEATURE_KEY/JIRA_ISSUE_KEY")
            result = verify_onboarding(feature, config, adapter)
            _write_output(result, args.output)
            return 0 if result["valid"] else 1

        feature, previous = _feature_from_input(args.input_json) if args.input_json else (args.feature, args.previous_release_type)
        if not feature:
            raise ConfigError("Provide --feature, --input-json, or FEATURE_KEY/JIRA_ISSUE_KEY")
        plan = create_plan(feature, config, adapter, previous_release_type=previous)
        if not args.execute:
            plan["mode"] = "dry-run"
            _write_output(plan, args.output)
            blocking = {
                "blocked",
                "duplicate_onboarding_work",
                "invalid_feature",
                "invalid_release_type",
                "template_incomplete",
                "missing_feature_assignee",
            }
            return 0 if plan["status"] not in blocking else 1

        if not config.get("execution", {}).get("production_enabled"):
            _write_output({"status": "blocked_by_safety_gate", "error": "execution.production_enabled is false"}, args.output)
            return 2
        result = execute_plan(plan, config, adapter)
        result["mode"] = "execution"
        _write_output(result, args.output)
        return 0 if result["status"] in {"complete", "already_satisfied"} else 1
    except (AdapterError, ConfigError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        _write_output({"status": "error", "error": str(exc), "resumable": bool(getattr(exc, "retryable", False))}, None)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
