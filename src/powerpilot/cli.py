"""Command-line entry point for PowerPilot."""

from argparse import ArgumentParser
from importlib.metadata import version


def main() -> int:
    parser = ArgumentParser(
        prog="powerpilot",
        description="PowerPilot power supply design and simulation",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('powerpilot')}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser(
        "demo-buck", help="Run the nominal open-loop Buck and write an offline report"
    )
    if parser.parse_args().command == "demo-buck":
        from powerpilot.demo import demo_buck

        demo_buck()
    else:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
