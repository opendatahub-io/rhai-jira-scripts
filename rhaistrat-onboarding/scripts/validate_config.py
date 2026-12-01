#!/usr/bin/env python3
"""Checkout-compatible wrapper for policy validation."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhaistrat_onboarding.validate_config import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
