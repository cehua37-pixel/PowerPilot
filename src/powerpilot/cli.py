"""Command-line entry point for PowerPilot."""

from argparse import ArgumentParser
from importlib.metadata import version


def main() -> int:
    parser = ArgumentParser(
        prog="powerpilot",
        description="PowerPilot environment check. Design and simulation commands are pending.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('powerpilot')}")
    parser.parse_args()
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
