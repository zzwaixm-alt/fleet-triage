"""Offline integrity check. This command never starts an evaluation."""
import argparse
from pathlib import Path

from .seal import verify

ROOT = Path(__file__).resolve().parents[1]
PIN = "81bd7f5570cc5e6f474fd58c7296edabd93ff8354005dd51916cdb02d3510f4a"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", action="store_true", help="Verify only the public files")
    args = parser.parse_args()
    try:
        doc = verify(ROOT, PIN, private=not args.public)
    except FileNotFoundError as exc:
        parser.error(f"Missing {Path(exc.filename).name}. For a public checkout use --public.")
    print(f"Public files verified: {len(doc['public'])}")
    if args.public:
        print("Private files not checked")
    else:
        print(f"Private files verified: {len(doc['private'])}")
    print(f"Planned tasks: {sum(doc['groups'].values())}. No evaluation run.")


if __name__ == "__main__":
    main()
