"""``python -m host qualify``: report what this host can run."""

from __future__ import annotations

import argparse
import json
import sys

from .platform import HostConfigError, UnsupportedHostError, detect_capabilities, load_host_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m host", description="Orchid host capability report")
    parser.add_argument("command", nargs="?", choices=("qualify",), default="qualify")
    parser.add_argument("--require", choices=("sandbox",), help="exit 2 unless this capability is present")
    parser.add_argument("--config", help="host config YAML (default: config/host.yaml or $ORCHID_HOST_CONFIG)")
    args = parser.parse_args(argv)
    try:
        caps = detect_capabilities(config=load_host_config(args.config) if args.config else None)
    except (HostConfigError, UnsupportedHostError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    report = caps.to_json()
    report["offline_supported"] = caps.process_groups and caps.process_inspection != "none"
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    if args.require == "sandbox" and not caps.sandbox:
        print("sandbox unavailable on this host", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
