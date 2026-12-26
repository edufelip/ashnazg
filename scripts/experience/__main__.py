"""Command-line entry point for local, read-only experience workflows."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .checkpoints import branch_from_seed
from .contracts import read_json
from .divergence import build_report, diff_bundles, render_html
from .grid import load_grid, watch_runner_grid
from .handoff import acknowledge, request_handoff
from .matrix import expand_profiles
from .minimize import minimize_case, predicate_for_failure
from .platform_compare import compare_retained, compare_runs, load_retained_observation
from .replay import export_maestro, load_frozen_flow, replay, replay_frozen
from .scenarios import Scenario, run_parallel
from .screen_graph import Graph
from .http_replay import ReplayTransport


class _CliGuest:
    offline_only = True
    network_calls = 0

    def __init__(self, platform: str, visible: list[str], text_values: dict[str, str] | None = None):
        self.platform = platform
        self.visible_ids = set(visible)
        self.text_values = dict(text_values or {})

    def tap(self, test_id: str):
        if test_id not in self.visible_ids:
            raise ValueError(f"target is not visible: {test_id}")
        if test_id == "login-guest-cta":
            self.visible_ids.update({"home-feed", "home-location-place"})

    def text(self, test_id: str, value: str):
        if test_id not in self.visible_ids:
            raise ValueError(f"target is not visible: {test_id}")
        self.text_values[test_id] = value

    def text_value(self, test_id: str):
        return self.text_values.get(test_id)

    def swipe(self, test_id: str, direction: str):
        if test_id not in self.visible_ids or direction not in {"up", "down", "left", "right"}:
            raise ValueError("swipe target or direction is invalid")

    def screenshot(self):
        return None

    def visible(self, test_id: str) -> bool:
        return test_id in self.visible_ids


def _json_output(value):
    print(json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False))


def _read_rows(path):
    payload = read_json(path)
    if isinstance(payload, dict) and isinstance(payload.get("rows"), list):
        return payload["rows"]
    if isinstance(payload, list):
        return payload
    raise ValueError("expected a JSON array or an object with rows")


def _fixture_root() -> Path:
    return Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "experience"


def self_audit() -> dict:
    """Run deterministic package checks without devices, processes, or network."""

    root = _fixture_root()
    checks = []
    flow = read_json(root / "guest-home.json")
    result = replay(flow, _CliGuest("ios", ["login-guest-cta", "home-location-place"]), seed=17)
    checks.append({"name": "replay", "status": result["status"]})
    profiles = expand_profiles({"locale": ["en-US", "pt-BR"], "font_scale": [1.0],
                               "theme": ["light"], "viewport": [[402, 874]]})
    checks.append({"name": "matrix", "status": "passed", "count": len(profiles)})
    graph = Graph()
    graph.observe({"screen": "login", "nodes": [{"testId": "login-guest-cta", "role": "button",
                                                    "visible": True, "enabled": True, "clickable": True}]})
    graph.observe({"screen": "home", "nodes": []})
    graph.transition("login", "tap:login-guest-cta", "home")
    checks.append({"name": "screen_graph", "status": "passed", "edges": len(graph.edges)})
    transport = ReplayTransport([{"request": {"method": "GET", "path": "/mobile/config", "headers": {"X-App": "fixture"}},
                                 "response": {"status": 200, "body": {"fixture": True}}}])
    response = transport.request("GET", "/mobile/config", headers={"X-App": "fixture"})
    transport.assert_exhausted()
    checks.append({"name": "http_replay", "status": "passed" if response.status == 200 else "failed"})
    status = "passed" if all(check["status"] == "passed" for check in checks) else "failed"
    return {"schema": 1, "status": status, "checks": checks, "network_calls": transport.network_calls,
            "live_backend": False, "execution_kind": "deterministic_self_audit",
            "external_calls": 0}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m scripts.experience",
                                     description="Deterministic local worker and regression experience workflows")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("self-audit", aliases=["audit"], help="run deterministic offline package checks")

    command = sub.add_parser("replay", help="replay a frozen flow or suite against a local semantic guest")
    command.add_argument("flow", type=Path)
    command.add_argument("--platform", default="android")
    command.add_argument("--case")
    command.add_argument("--seed", type=int, default=1)
    command.add_argument("--visible", action="append", default=[])
    command.add_argument("--text", action="append", default=[], metavar="TEST_ID=VALUE")
    command.add_argument("--runner-artifact", action="store_true",
                         help="verify and replay a completed suite_runner evidence directory")
    command.add_argument("--replica", type=int, default=0,
                         help="zero-based runner replica when --runner-artifact is set")

    command = sub.add_parser("export-maestro", help="export a resolved flow to stable Maestro YAML")
    command.add_argument("flow", type=Path)
    command.add_argument("--platform", default="android")
    command.add_argument("--case")
    command.add_argument("--package-id", required=True)

    command = sub.add_parser("grid", help="render a read-only worker grid")
    command.add_argument("snapshot", type=Path)
    command.add_argument("--watch", type=int, default=1, metavar="N")
    command.add_argument("--interval", type=float, default=0.5)

    command = sub.add_parser("handoff", help="request or acknowledge an explicit human handoff")
    handoff = command.add_subparsers(dest="handoff_command", required=True)
    request = handoff.add_parser("request")
    request.add_argument("path", type=Path)
    request.add_argument("--id", required=True)
    request.add_argument("--reason", required=True)
    request.add_argument("--expected-input", required=True)
    request.add_argument("--expires-at", type=float, required=True)
    ack = handoff.add_parser("ack")
    ack.add_argument("path", type=Path)
    ack.add_argument("--id", required=True)
    ack.add_argument("--response", required=True)
    ack.add_argument("--now", type=float, help="Override wall time for recorded fixture tests")
    ack.add_argument("--expected-revision")
    ack.add_argument("--expected-response")

    command = sub.add_parser("readiness", help="verify a trusted app bundle and exact ready target")
    command.add_argument("app", type=Path)
    command.add_argument("tree", type=Path)
    command.add_argument("--bundle", required=True)
    command.add_argument("--target", required=True)

    command = sub.add_parser("matrix", help="expand a deterministic UI profile matrix")
    command.add_argument("matrix", type=Path)

    command = sub.add_parser("compare", help="compare two evidence run JSON objects")
    command.add_argument("base", type=Path)
    command.add_argument("branch", type=Path)

    command = sub.add_parser("compare-retained", help="compare a retained Android suite artifact with an iOS record")
    command.add_argument("android", type=Path, help="verified Android suite directory or retained record JSON")
    command.add_argument("ios", type=Path, help="iOS qualification-compatible record JSON or directory")
    command.add_argument("--flow", type=Path,
                         help="optional original schema-1 flow; assertion IDs and digest are checked against it")
    command.add_argument("--case", help="Android suite case ID when the artifact contains more than one case")
    command.add_argument("--replica", type=int, default=0, help="zero-based Android suite replica")

    command = sub.add_parser("branch", help="branch synthetic state from a seed directory")
    command.add_argument("seed", type=Path)
    command.add_argument("destination", type=Path)
    command.add_argument("--name", required=True)
    command.add_argument("--seed-value", type=int, required=True)
    command.add_argument("--parent-sha256", help="expected SHA-256 of the source checkpoint.json")
    command.add_argument("--parent-generation", type=int, help="zero for an original seed")
    command.add_argument("--expect-screen", help="required starting screen in screen.json")
    command.add_argument("--expect-visible", help="unique visible control on that screen")

    command = sub.add_parser("divergence", help="align base and branch receipt rows")
    command.add_argument("base", type=Path)
    command.add_argument("branch", type=Path)
    command.add_argument("--html", type=Path)
    command.add_argument("--frames", action="store_true", help="opt in to bounded PNG reads and pixel diffing")

    command = sub.add_parser("scenario", help="run isolated seeded HTTP mock scenarios")
    command.add_argument("recording", type=Path)
    command.add_argument("--case-id", default="guest.home")
    command.add_argument("--seed", type=int, default=1)
    command.add_argument("--replicas", type=int, default=1)
    command.add_argument("--workers", type=int, default=1)

    command = sub.add_parser("graph", help="build an observed-only screen graph from JSONL snapshots")
    command.add_argument("snapshots", type=Path)

    command = sub.add_parser("explore", help="explore an offline semantic fixture within an action budget")
    command.add_argument("fixture", type=Path)
    command.add_argument("--budget", type=int, required=True, help="0–256 moves including Back, 0 for preview")
    command.add_argument("--compare", type=Path, metavar="FLOW",
                         help="compare a fixed test-ID tap flow on a fresh fixture with the same budget")

    command = sub.add_parser("outcome", help="check persistence and permitted changes after reopening")
    command.add_argument("request", type=Path)

    command = sub.add_parser("effect-count", help="count distinct committed effects after a lost reply")
    command.add_argument("request", type=Path)

    command = sub.add_parser("observer-lineage", help="count independent witness roots over a lineage graph")
    command.add_argument("request", type=Path)

    command = sub.add_parser("screen-content", help="check proposed actions against trusted policy independent of screen text")
    command.add_argument("request", type=Path)

    command = sub.add_parser("check-sensitivity", help="measure whether frozen assertions catch injected faults")
    command.add_argument("request", type=Path)

    command = sub.add_parser("reliability", help="grade repeated-trial reliability from a frozen task manifest")
    command.add_argument("request", type=Path)

    command = sub.add_parser("export-preview", help="preview redacted issue export artifacts and withheld inventory")
    command.add_argument("request", type=Path)

    command = sub.add_parser("claim-registry", help="evaluate per-claim backend qualification, expiration, and routing")
    command.add_argument("request", type=Path)

    command = sub.add_parser("edit-plan", help="classify changed files into refresh, restart, reinstall, or native rebuild")
    command.add_argument("request", type=Path)

    command = sub.add_parser("verified-time", help="measure time to verified work and unioned host occupancy")
    command.add_argument("request", type=Path)

    command = sub.add_parser("static-review", help="package an offline static PR review walkthrough and optional HTML")
    command.add_argument("request", type=Path)
    command.add_argument("--html", type=Path, help="write a self-contained zero-network HTML review")

    command = sub.add_parser("provider-matrix", help="evaluate offline social provider capability eligibility")
    command.add_argument("request", type=Path)

    command = sub.add_parser("retirement-audit", help="check legacy emulator and runner retirement readiness across live branches")
    command.add_argument("request", type=Path)

    command = sub.add_parser("fixture-people", help="build and verify seeded synthetic actors, relationships, and platform snapshots")
    command.add_argument("request", type=Path)

    command = sub.add_parser("reachable-target", help="check whether a UI target is unobstructed and reachable under overlays and IME")
    command.add_argument("request", type=Path)

    command = sub.add_parser("failure-groups", help="group repeated failures by stable cause while preserving each attempt")
    command.add_argument("request", type=Path)
    command.add_argument("--text", action="store_true", help="render a plain text summary instead of JSON")

    command = sub.add_parser("clarify-target", help="resolve unambiguous targets or ask one bounded non-sensitive clarification question")
    command.add_argument("request", type=Path)

    command = sub.add_parser("split-plan", help="compute the smallest valid split APK install plan for a target device")
    command.add_argument("request", type=Path)

    command = sub.add_parser("duplicate-fetch", help="detect duplicate network requests within a screen focus while separating intentional refreshes")
    command.add_argument("request", type=Path)

    command = sub.add_parser("transient-privacy", help="check transient privacy violations and observation gaps across account switches")
    command.add_argument("request", type=Path)

    command = sub.add_parser("action-reconcile", help="reconcile an uncertain lost-reply action via read-only observer receipts without extra mutations")
    command.add_argument("request", type=Path)

    command = sub.add_parser("cost-per-goal", help="measure tokens, bytes, device time, and cost per distinct verified goal by policy")
    command.add_argument("request", type=Path)

    command = sub.add_parser("route-coverage", help="expose mixed UI, fixture setup, and service route coverage separately from outcome proof")
    command.add_argument("request", type=Path)

    command = sub.add_parser("feature-selection", help="suggest cases reachable from changed components in shadow mode, expanding to full on any mapping gap")
    command.add_argument("request", type=Path)

    command = sub.add_parser("lab-import", help="translate an exported cloud device matrix into local, hardware-only, and untranslatable rows")
    command.add_argument("request", type=Path)

    command = sub.add_parser("overflow-plan", help="compare local queue time with a budgeted remote job without uploading or booking anything")
    command.add_argument("request", type=Path)

    command = sub.add_parser("retry-debt", help="track first failures, retries, and expiring exceptions without erasing the original result")
    command.add_argument("request", type=Path)

    command = sub.add_parser("media-preview", help="project local media bounds onto platform safe areas and optional SVG")
    command.add_argument("request", type=Path)
    command.add_argument("--svg", type=Path, help="write an escaped, zero-network SVG safe-area overlay")

    command = sub.add_parser("detour", help="compare an offline task with and without a read-only panel")
    command.add_argument("request", type=Path)

    command = sub.add_parser("import-results", help="normalize a Detox, Maestro or XCTest report into a sidecar")
    command.add_argument("request", type=Path)
    command.add_argument("--out", type=Path, help="write normalized sidecar outside any native bundle")

    command = sub.add_parser("project-profile", help="propose app IDs, launch and build values from a checkout without running it")
    command.add_argument("root", type=Path)
    command.add_argument("--variant", help="exact variant, flavor or build type name")
    command.add_argument("--module", help="Gradle module path such as :app")
    command.add_argument("--out", type=Path, help="save the selected profile to a new file")

    command = sub.add_parser("import-flow", help="translate a literal Maestro or agent-device flow, or list what would be lost")
    command.add_argument("source", type=Path)
    command.add_argument("--from", dest="source_format", choices=("maestro-yaml", "agent-device-ad"), required=True)
    command.add_argument("--source-version", required=True)
    command.add_argument("--case-id", required=True)
    command.add_argument("--accept", action="append", default=[], choices=("absence_is_weaker",))
    command.add_argument("--text", action="store_true", help="print a readable preview instead of JSON")
    command.add_argument("--out", type=Path, help="save the imported flow to a new file")

    command = sub.add_parser("explain", help="explain a verified or imported run in plain text or JSON")
    command.add_argument("request", type=Path)
    command.add_argument("--text", action="store_true", help="render terminal-safe plain text instead of JSON")

    command = sub.add_parser("timeline", help="correlate one attempt into an ordered timeline and optional offline HTML")
    command.add_argument("request", type=Path)
    command.add_argument("--html", type=Path, help="write an escaped, zero-network HTML timeline")

    command = sub.add_parser("save-demo", help="run the three-mode offline save bug demo (persist, discard, unavailable)")
    command.add_argument("request", nargs="?", type=Path, help="optional JSON request file")
    command.add_argument("--mode", choices=("persist", "discard", "unavailable"),
                         help="run one default synthetic mode without a request file")
    command.add_argument("--all", action="store_true",
                         help="run persist, discard and unavailable modes together")
    command.add_argument("--sqlite", action="store_true",
                         help="back the fixture with a temporary SQLite database reopened read-only")
    command.add_argument("--text", action="store_true",
                         help="render terminal-safe plain text explanations instead of JSON")

    command = sub.add_parser("minimize", help="minimize a disposable mock case")
    command.add_argument("case", type=Path)
    command.add_argument("--max-runs", type=int, default=40)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command in {"self-audit", "audit"}:
            _json_output(self_audit())
        elif args.command == "replay":
            text_values = {}
            for item in args.text:
                if "=" not in item:
                    raise ValueError("--text must use TEST_ID=VALUE")
                key, value = item.split("=", 1)
                text_values[key] = value
            _json_output(replay_frozen(args.flow, _CliGuest(args.platform, args.visible, text_values),
                                       seed=args.seed, case_id=args.case, platform=args.platform,
                                       runner_artifact=args.runner_artifact, replica=args.replica))
        elif args.command == "export-maestro":
            flow, _ = load_frozen_flow(args.flow, case_id=args.case, platform=args.platform)
            print(export_maestro(flow, platform=args.platform, package_id=args.package_id), end="")
        elif args.command == "grid":
            if args.snapshot.is_dir() and args.watch > 1:
                _json_output({"schema": 1, "read_only": True, "snapshots": watch_runner_grid(
                    args.snapshot, iterations=args.watch, interval=args.interval)})
            else:
                _json_output(load_grid(args.snapshot))
        elif args.command == "handoff" and args.handoff_command == "request":
            _json_output(request_handoff(args.path, handoff_id=args.id, reason=args.reason,
                                         expected_input=args.expected_input, expires_at=args.expires_at))
        elif args.command == "handoff" and args.handoff_command == "ack":
            _json_output(acknowledge(args.path, args.id, args.response, time.time() if args.now is None else args.now,
                                     expected_revision=args.expected_revision,
                                     expected_response=args.expected_response))
        elif args.command == "readiness":
            from .readiness import verify_app_and_ready
            _json_output(verify_app_and_ready(args.app, expected_bundle=args.bundle,
                                              tree=read_json(args.tree), ready_target={"testId": args.target}))
        elif args.command == "matrix":
            _json_output({"schema": 1, "profiles": expand_profiles(read_json(args.matrix))})
        elif args.command == "compare":
            _json_output(compare_runs(read_json(args.base), read_json(args.branch)))
        elif args.command == "compare-retained":
            flow = read_json(args.flow) if args.flow is not None else None
            android = load_retained_observation(args.android, platform="android", case_id=args.case,
                                                replica=args.replica, flow=flow)
            ios = load_retained_observation(args.ios, platform="ios", flow=flow)
            android_root = android.get("_artifact_root")
            ios_root = ios.get("_artifact_root")
            _json_output(compare_retained(android, ios, flow=flow, base_root=android_root,
                                          branch_root=ios_root))
        elif args.command == "branch":
            _json_output(branch_from_seed(args.seed, args.destination, branch=args.name, seed_value=args.seed_value,
                                          expected_parent_sha256=args.parent_sha256,
                                          expected_generation=args.parent_generation,
                                          expected_screen=args.expect_screen, expected_visible=args.expect_visible))
        elif args.command == "divergence":
            if args.base.is_dir() and args.branch.is_dir():
                report = diff_bundles(args.base, args.branch, include_frames=args.frames)
            else:
                report = build_report(_read_rows(args.base), _read_rows(args.branch))
            if args.html:
                args.html.write_text(render_html(report), encoding="utf-8")
                report["html"] = str(args.html.name)
            _json_output(report)
        elif args.command == "scenario":
            def factory():
                return ReplayTransport.from_jsonl(args.recording)
            cases = [Scenario(args.case_id, args.seed, replica) for replica in range(args.replicas)]
            _json_output({"schema": 1, "results": run_parallel(cases, workers=args.workers, transport_factory=factory)})
        elif args.command == "graph":
            graph = Graph()
            for row in args.snapshots.read_text(encoding="utf-8").splitlines():
                if row.strip():
                    graph.observe(json.loads(row))
            _json_output(graph.to_dict())
        elif args.command == "explore":
            from scripts.flow_spec import parse_flow
            from scripts.suite_io import decode, read
            from .exploration_fixture import explore_fixture
            fixture = decode(read(args.fixture))
            fixed = parse_flow(decode(read(args.compare))) if args.compare else None
            result = explore_fixture(fixture, args.budget, fixed)
            _json_output(result)
            if result["status"] == "inconclusive":
                return 1
        elif args.command in {
            "outcome",
            "detour",
            "effect-count",
            "observer-lineage",
            "screen-content",
            "check-sensitivity",
            "reliability",
            "export-preview",
            "claim-registry",
            "edit-plan",
            "verified-time",
            "provider-matrix",
            "retirement-audit",
            "fixture-people",
            "reachable-target",
        }:
            from scripts.suite_io import decode, read
            if args.command == "outcome":
                from .durable_result import evaluate
            elif args.command == "detour":
                from .detour_invariant import evaluate
            elif args.command == "effect-count":
                from .effect_count import evaluate
            elif args.command == "observer-lineage":
                from .observer_lineage import evaluate
            elif args.command == "screen-content":
                from .screen_content import evaluate
            elif args.command == "check-sensitivity":
                from .check_sensitivity import evaluate
            elif args.command == "reliability":
                from .reliability import evaluate
            elif args.command == "export-preview":
                from .export_preview import evaluate
            elif args.command == "claim-registry":
                from .claim_registry import evaluate
            elif args.command == "edit-plan":
                from .edit_plan import evaluate
            elif args.command == "verified-time":
                from .verified_time import evaluate
            elif args.command == "provider-matrix":
                from .provider_matrix import evaluate
            elif args.command == "retirement-audit":
                from .retirement_audit import evaluate
            elif args.command == "fixture-people":
                from .fixture_people import evaluate
            else:
                from .reachable_target import evaluate
            try:
                report = evaluate(decode(read(args.request)))
            except (ValueError, TypeError, RecursionError) as exc:
                # Parser diagnostics can contain private field values or draft text.
                raise ValueError(f"invalid {args.command} request") from exc
            _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "failure-groups":
            from .failure_groups import evaluate, load_request, render_summary
            try:
                report = evaluate(load_request(args.request))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid failure-groups request") from exc
            if args.text:
                print(render_summary(report))
            else:
                _json_output(report)
            return 0
        elif args.command == "clarify-target":
            from .clarify_target import evaluate, load_request
            try:
                report = evaluate(load_request(args.request))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid clarify-target request") from exc
            _json_output(report)
            if "results" in report:
                return 0 if all(item["result"].get("decision") == "resolve" for item in report["results"]) else 1
            return 0 if report.get("decision") == "resolve" else 1
        elif args.command in {
            "split-plan",
            "duplicate-fetch",
            "transient-privacy",
            "action-reconcile",
            "cost-per-goal",
            "route-coverage",
            "feature-selection",
            "lab-import",
            "overflow-plan",
            "retry-debt",
        }:
            if args.command == "split-plan":
                from .split_plan import evaluate, load_request
            elif args.command == "duplicate-fetch":
                from .duplicate_fetch import evaluate, load_request
            elif args.command == "transient-privacy":
                from .transient_privacy import evaluate, load_request
            elif args.command == "action-reconcile":
                from .action_reconcile import evaluate, load_request
            elif args.command == "cost-per-goal":
                from .cost_per_goal import evaluate, load_request
            elif args.command == "route-coverage":
                from .route_coverage import evaluate, load_request
            elif args.command == "feature-selection":
                from .feature_selection import evaluate, load_request
            elif args.command == "lab-import":
                from .lab_import import evaluate, load_request
            elif args.command == "overflow-plan":
                from .overflow_plan import evaluate, load_request
            else:
                from .retry_debt import evaluate, load_request
            try:
                report = evaluate(load_request(args.request))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError(f"invalid {args.command} request") from exc
            _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "static-review":
            from scripts.suite_io import decode, read
            from .static_review import evaluate, render_html, write_html_atomic
            try:
                report = evaluate(decode(read(args.request)))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid static-review request") from exc
            if args.html is not None:
                write_html_atomic(args.html, render_html(report))
            _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "media-preview":
            from scripts.suite_io import decode, read
            from .media_preview import evaluate, render_svg, write_svg_atomic
            try:
                report = evaluate(decode(read(args.request)))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid media-preview request") from exc
            if args.svg is not None and report.get("guide") is not None:
                write_svg_atomic(args.svg, render_svg(report))
            _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "import-results":
            from .external_results import evaluate, load_request, write_sidecar
            try:
                report = evaluate(load_request(args.request))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid import-results request") from exc
            if args.out is not None:
                write_sidecar(args.out, report)
            _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "project-profile":
            from .project_profile import evaluate, load_request, save_profile
            report = evaluate(load_request(args.root, variant=args.variant, module=args.module))
            if args.out is not None and report["profile"] is not None:
                save_profile(args.out, report)
            _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "import-flow":
            from .flow_import import evaluate, load_request, render_text, save_flow
            report = evaluate(load_request(args.source, source_format=args.source_format, version=args.source_version,
                                           case_id=args.case_id, accept=args.accept))
            if args.out is not None and report["runnable"]:
                save_flow(args.out, report)
            if args.text:
                print(render_text(report), end="")
            else:
                _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "explain":
            from scripts.suite_io import decode, read
            from .explain_run import evaluate, render_text
            try:
                report = evaluate(decode(read(args.request)))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid explain request") from exc
            if args.text:
                print(render_text(report), end="")
            else:
                _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "timeline":
            from scripts.suite_io import decode, read
            from .failure_timeline import evaluate, render_html, write_html_atomic
            try:
                report = evaluate(decode(read(args.request)))
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid timeline request") from exc
            if args.html is not None:
                write_html_atomic(args.html, render_html(report))
            _json_output(report)
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "save-demo":
            from scripts.suite_io import decode, read
            from .save_demo import default_request, evaluate, run_temp_sqlite_demo
            selected = sum(bool(flag) for flag in (args.request is not None, args.mode is not None, args.all))
            if selected != 1:
                raise ValueError("provide exactly one of a request file, --mode, or --all")
            try:
                if args.request is not None:
                    req = decode(read(args.request))
                elif args.all:
                    req = {"schema": 1, "modes": ["persist", "discard", "unavailable"]}
                else:
                    req = default_request(args.mode)
                report = run_temp_sqlite_demo(req) if args.sqlite else evaluate(req)
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("invalid save-demo request") from exc
            if args.text:
                if "results" in report:
                    chunks = [f"=== mode: {item['mode']} ===\n{item['explanation_text']}" for item in report["results"]]
                    print("\n".join(chunks), end="")
                else:
                    print(report["explanation_text"], end="")
            else:
                _json_output(report)
            if "outcomes" in report:
                return 0 if all(item == "passed" for item in report["outcomes"]) else 1
            return 0 if report["outcome"] == "passed" else 1
        elif args.command == "minimize":
            case = read_json(args.case)
            _json_output(minimize_case(case, predicate=predicate_for_failure(case), max_runs=args.max_runs))
        else:
            raise ValueError("unknown command")
        return 0
    except (OSError, ValueError, TimeoutError, AssertionError) as exc:
        print(json.dumps({"schema": 1, "status": "failed", "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
