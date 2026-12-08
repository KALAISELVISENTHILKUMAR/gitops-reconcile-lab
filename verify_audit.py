"""Verify a release audit snapshot against a separately retained SHA-256 head."""

import argparse
from pathlib import Path
import sys

from release_store import read_json, verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--expected-head", required=True)
    args = parser.parse_args()
    try:
        state = read_json(args.snapshot)
        print(f"Verified generation {state['generation']} at {verify(state, args.expected_head)}"
              if isinstance(state, dict) and "generation" in state else verify(state, args.expected_head))
        return 0
    except (OSError, ValueError) as error:
        print(f"Audit verification failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
