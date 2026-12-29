"""Validate the resolved Docker Compose production service contract."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bankpropensity.deployment_contracts import ComposeContractError, validate_compose_contract


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check web/worker secrets, database separation and shared storage wiring."
    )
    parser.add_argument(
        "config_json", type=Path, help="Output of docker compose config --format json"
    )
    args = parser.parse_args()
    try:
        config = json.loads(args.config_json.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ComposeContractError("Resolved Compose configuration must be a JSON object.")
        validate_compose_contract(config)
    except (OSError, json.JSONDecodeError, ComposeContractError) as exc:
        print(f"Compose release-contract failure: {exc}", file=sys.stderr)
        return 1
    print(
        "Compose release contract passed: secrets, distinct DB roles, "
        "and shared volume/heartbeat."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
