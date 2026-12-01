#!/usr/bin/env python3
"""Validate a Jira onboarding policy in dry-run or production mode."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .workflow import ConfigError, load_config, validate_config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.environ.get("ONBOARDING_POLICY"))
    parser.add_argument("--production", action="store_true")
    args = parser.parse_args()
    try:
        if not args.config:
            raise ConfigError("Provide --config or set ONBOARDING_POLICY")
        result = validate_config(load_config(args.config), production=args.production)
    except (ConfigError, OSError, ValueError) as exc:
        result = {"valid": False, "errors": [str(exc)], "warnings": []}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
