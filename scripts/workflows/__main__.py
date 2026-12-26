"""Run mobile workflows from a checkout or an isolated CLI bundle."""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "init": ("developer", "inspect a project and prepare a test configuration"),
    "test": ("developer", "run a reviewed project check"),
    "watch": ("developer", "select checks after an edit"),
    "warm": ("warm", "run a job on a clean slot and release its dedicated ReDroid lease"),
    "spawn": ("fleet", "prepare an isolated worker"),
    "fleet": ("fleet", "run concurrent workers and collect receipts"),
    "route": ("routing", "choose an eligible runtime from measured evidence"),
    "ios": ("routing", "probe iOS pool readiness and recovery"),
    "diagnose": ("diagnose", "locate a failure and inspect its cause"),
    "checkpoint": ("explore", "save disposable fixture state"),
    "fork": ("explore", "create an independent branch of a checkpoint"),
    "explore": ("explore", "search for a goal under an action budget"),
    "replay": ("explore", "reproduce and minimize a failure"),
    "benchmark": ("benchmark", "evaluate mobile agents on resettable tasks"),
    "devicepack": ("devicepack", "score Android and iOS benchmark tasks"),
    "backend": ("backend", "record and replay a disposable test service"),
    "repair": ("controls", "rank replacement selectors against a fresh screen"),
    "regression": ("regression", "isolate a regression across Git revisions"),
    "locate": ("controls", "trace a control to source and history"),
    "console": ("console", "inspect a session and transfer control"),
    "hybrid": ("hybrid", "check native and WebView transitions"),
    "visual": ("visual", "analyze frame timing and visible changes"),
    "grid": ("grid", "schedule jobs on compatible device workers"),
}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        help_requested = argv[:1] in (["-h"], ["--help"])
        stream = sys.stdout if help_requested else sys.stderr
        print("Usage: ashnazg workflow COMMAND [options]\n", file=stream)
        for verb, (_, description) in COMMANDS.items():
            print(f"  {verb:12} {description}", file=stream)
        print("\nUse COMMAND --help for inputs and execution options.", file=stream)
        return 0 if help_requested else 2
    handler = importlib.import_module("." + COMMANDS[argv[0]][0], __package__)
    return handler.main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
