#!/usr/bin/env python3
"""Local test runner for the NetBox `OctoDNSSync` Custom Script (no NetBox required)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "scripts"))

import octodns_sync  # noqa: E402
from octodns_sync import OctoDNSSync  # noqa: E402

LOCAL_DEFAULT_CONFIGS = [
    str(BASE_DIR / "octodns-config" / "sbci-ns1.yaml"),
    str(BASE_DIR / "octodns-config" / "sbci-ns2.yaml"),
]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the NetBox OctoDNSSync Custom Script locally without NetBox."
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        default=False,
        help="Simulate checking 'Commit changes' in NetBox (runs with dry_run=False / --doit).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        default=False,
        help="Disable --quiet mode (sets octoDNS root logging level to INFO).",
    )
    parser.add_argument(
        "--event-hook",
        action="store_true",
        default=False,
        help=(
            "Simulate a NetBox Event Rule trigger: passes a serialized NetBox object "
            "as `data` (instead of UI form variables) with commit=True."
        ),
    )
    parser.add_argument(
        "--configs",
        nargs="+",
        default=LOCAL_DEFAULT_CONFIGS,
        help="Override octoDNS YAML config files to run.",
    )
    args = parser.parse_args()

    os.chdir(BASE_DIR)

    script = OctoDNSSync()
    if args.event_hook:
        # In production, Event Rules pass the serialized model object in `data`
        # (no `config_files` or `quiet` form fields), so the script falls back to
        # DEFAULT_CONFIG_FILES. Patch DEFAULT_CONFIG_FILES to our local test configs.
        octodns_sync.DEFAULT_CONFIG_FILES = list(args.configs)
        data = {
            "id": 42,
            "address": "192.0.2.10/32",
            "dns_name": "www.example.com",
            "status": "active",
        }
        commit = True
        print("Simulating NetBox Event Rule payload:", data)
    else:
        data = {
            "config_files": "\n".join(args.configs),
            "quiet": not args.verbose,
        }
        commit = args.commit

    print("-" * 60)
    output = script.run(data=data, commit=commit)
    print("-" * 60)
    print("NetBox Script Output:")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
