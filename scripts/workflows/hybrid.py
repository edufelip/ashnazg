"""One bounded native → app-owned WebView → native journey."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import sys
import time
from urllib.parse import urlsplit

from .output import require_new_path, write_json_new

MAX_ACTIONS = 32
MAX_FRAME = 16384
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class Blocked(Exception):
    """Only fixed reason codes cross the reporting boundary."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def origin(value):
    """Accept only an HTTPS origin tuple, never a URL with page data."""
    require(isinstance(value, str) and len(value) <= 270 and
            re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[1-9][0-9]{0,4})?", value),
            "origin_mismatch")
    parts = urlsplit(value)
    host = parts.hostname
    labels = host.split(".")
    require(len(host) <= 253 and len(labels) >= 2 and labels[-1][:1].isalpha()
            and all(LABEL.fullmatch(label) for label in labels), "origin_mismatch")
    try:
        port = parts.port or 443
    except ValueError:
        raise Blocked("origin_mismatch") from None
    return "https://" + host + (f":{port}" if port != 443 else "")


def redirects(values):
    require(isinstance(values, list) and len(values) <= 8, "redirect_mismatch")
    return [origin(item) for item in values]


def validate(plan):
    require(isinstance(plan, dict) and set(plan) == {"app", "context", "budget", "steps"}
            and identifier(plan["app"]) and identifier(plan["context"]), "invalid_plan")
    steps = plan["steps"]
    require(isinstance(steps, list) and len(steps) >= 3 and
            all(isinstance(step, dict) and identifier(step.get("marker")) for step in steps),
            "invalid_plan")
    require(type(plan["budget"]) is int and len(steps) - 1 <= plan["budget"] <= MAX_ACTIONS,
            "invalid_budget")
    require(steps[-1] == {"marker": steps[0]["marker"]}, "invalid_return")
    for i, step in enumerate(steps[:-1]):
        fields = {"op", "marker"}
        if i:
            require(steps[i - 1]["marker"] != step["marker"], "indistinguishable_state")
            fields.add("origin")
            origin(step.get("origin"))
            if "redirects" in step:
                fields.add("redirects")
                redirects(step["redirects"])
        if i == len(steps) - 2:
            require(step.get("op") == "back", "invalid_return")
        else:
            fields.add("target")
            require(step.get("op") in (("tap", "choose") if i else ("tap",))
                    and identifier(step.get("target")), "unsupported_action")
        require(set(step) == fields, "invalid_plan")


def check_state(plan, step, state, session):
    require(isinstance(state, dict), "invalid_observation")
    require(state.get("app") == plan["app"], "owner_mismatch")
    require(identifier(state.get("session_id")) and
            (session is None or state["session_id"] == session), "session_mismatch")
    web = "origin" in step
    require(state.get("surface") == ("web" if web else "native"), "surface_mismatch")
    require(type(state.get("depth")) is int and state["depth"] == (2 if web else 1),
            "stack_mismatch")
    observation = {"surface": state["surface"], "depth": state["depth"], "marker": step["marker"]}
    if web:
        require(state.get("context") == plan["context"] and state.get("frame") == "top"
                and state.get("committed") is True, "context_mismatch")
        expected = origin(step["origin"])
        require(origin(state.get("origin")) == expected, "origin_mismatch")
        chain = redirects(state.get("redirects"))
        require(chain == redirects(step.get("redirects", [])), "redirect_mismatch")
        observation.update(context=plan["context"], origin=expected, redirects=chain)
    else:
        require(not {"context", "frame", "committed", "origin", "redirects"}.intersection(state),
                "context_mismatch")
    require(state.get("marker") == step["marker"], "marker_mismatch")
    return observation


def command_for(step, following, observation, state):
    op = step["op"]
    control = op if op == "back" else op + ":" + step["target"]
    controls = state.get("controls")
    require(isinstance(controls, list) and controls.count(control) == 1, "control_unavailable")
    command = {"op": op, "expected": observation}
    if op != "back":
        command["target"] = step["target"]
        command["navigation"] = redirects(following.get("redirects", [])) + [origin(following["origin"])]
    return command


def run(request, adapter):
    """Each authenticated exchange consumes one state. Never retry a lost action."""
    live = isinstance(adapter, DebugBridge)
    report = {"schema": 1, "operation": "hybrid", "mode": "live" if live else "fixture",
              "passed": False, "returned": False, "actions": 0, "web_actions": 0,
              "observations": [], "reason": "adapter_failure"}
    try:
        validate(request)
        report.update(app=request["app"], budget=request["budget"])
        if not callable(getattr(adapter, "exchange", None)) or not callable(getattr(adapter, "close", None)):
            raise Blocked("unsupported_driver")
        session = None
        steps = request["steps"]
        command = {"op": "observe"}
        for index, step in enumerate(steps):
            if index:
                report["actions"] += 1
                if index > 1:
                    report["web_actions"] += 1
            try:
                state = adapter.exchange(command)
            except Blocked:
                if live:
                    raise
                raise Blocked("adapter_failure") from None
            observation = check_state(request, step, state, session)
            session = state["session_id"]
            report["session_sha256"] = hashlib.sha256(session.encode()).hexdigest()
            report["observations"].append(observation)
            if "op" in step:
                command = command_for(step, steps[index + 1], observation, state)
        report.update(passed=True, returned=True, reason="verified_return")
    except Blocked as error:
        report["reason"] = str(error)
    except Exception:
        # A driver exception may contain a private URL, key or page text.
        report["reason"] = "adapter_failure"
    finally:
        if callable(getattr(adapter, "close", None)):
            try:
                adapter.close()
            except Exception:
                report.update(passed=False, reason="cleanup_failure")
    report["status"] = "passed" if report["passed"] else "failed"
    return report


class Fixture:
    def __init__(self, states):
        self.states = iter(states)

    def exchange(self, command):
        # A replay describes one edge per state. Extra choices would let a
        # different action claim an unrelated recorded transition.
        state = next(self.states)
        if isinstance(state, dict) and isinstance(state.get("controls"), list) and len(state["controls"]) > 1:
            raise ValueError("ambiguous fixture")
        return state

    def close(self):
        pass


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate_field")
    return result


def decode(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)


def load(path, private=False):
    require(not any(p.is_symlink() for p in path.parents), "unsafe_path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_size <= 256 * 1024, "invalid_file")
        if private:
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "unsafe_proof")
        return decode(stream.read(256 * 1024 + 1))


class DebugBridge:
    """An explicitly forwarded, authenticated debug app. No discovery or device setup."""

    def __init__(self, port, proof, app):
        require(1024 <= port <= 65535 and isinstance(proof, dict) and
                proof.get("app") == app and identifier(proof.get("session_id")) and
                isinstance(proof.get("key"), str) and re.fullmatch("[a-f0-9]{64}", proof["key"]),
                "invalid_binding")
        self.port = port
        self.key = bytes.fromhex(proof["key"])
        self.session = proof["session_id"]
        self.sock = None

    def exchange(self, command):
        if self.sock is None:
            require(command["op"] == "observe", "missing_observation")
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(5)
            self.sock.connect(("127.0.0.1", self.port))
            self.chain = secrets.token_hex(32).encode()
            self.sock.sendall(self.chain + b"\n")
        else:
            body = json.dumps(command, separators=(",", ":")).encode()
            self.chain = self.sign(b"C", body)
            self.sock.settimeout(5)
            self.sock.sendall(self.chain + body + b"\n")
        deadline = time.monotonic() + 8
        frame = bytearray()
        while not frame.endswith(b"\n"):
            remaining = deadline - time.monotonic()
            require(remaining > 0 and len(frame) < MAX_FRAME, "bridge_timeout_or_oversize")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(MAX_FRAME - len(frame))
            require(chunk, "bridge_disconnected")
            frame.extend(chunk)
        signature, body = bytes(frame[:64]), bytes(frame[64:-1])
        require(hmac.compare_digest(signature, self.sign(b"S", body)), "unauthenticated_bridge")
        self.chain = signature
        state = decode(body)
        require(isinstance(state, dict) and state.get("session_id") == self.session, "session_mismatch")
        return state

    def sign(self, direction, body):
        return hmac.new(self.key, direction + self.chain + body, "sha256").hexdigest().encode()

    def close(self):
        if self.sock is not None:
            self.sock.close()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Unknown switches and malformed values can contain private data.
        raise Blocked("invalid_arguments")


def main(argv: list[str]) -> int:
    parser = Parser(prog="ashnazg workflow hybrid", description=__doc__, allow_abbrev=False)
    parser.add_argument("plan", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", type=Path, help="offline observations")
    mode.add_argument("--live", action="store_true", help="connect to a trusted debug app")
    parser.add_argument("--port", type=int, help="explicit loopback forward for --live")
    parser.add_argument("--proof-file", type=Path, help="private session binding for --live")
    parser.add_argument("--output", type=Path, help="new JSON receipt")
    try:
        args = parser.parse_args(argv[1:])
        if args.output:
            args.output = args.output.expanduser()
            require(not any(p.is_symlink() or (p.exists() and not p.is_dir())
                            for p in args.output.parents), "unsafe_path")
            require_new_path(args.output)
        plan = load(args.plan)
        validate(plan)
        if args.live:
            require(args.port is not None and args.proof_file is not None, "missing_binding")
            adapter = DebugBridge(args.port, load(args.proof_file, private=True), plan["app"])
        else:
            require(args.port is None and args.proof_file is None, "unexpected_binding")
            states = load(args.fixture)
            require(isinstance(states, list) and len(states) == len(plan["steps"]), "invalid_fixture")
            adapter = Fixture(states)
        result = run(plan, adapter)
        if args.output:
            write_json_new(args.output, result)
    except SystemExit as exc:
        return exc.code
    except Blocked as exc:
        print(f"hybrid: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError):
        print("hybrid: invalid input or unavailable receipt path", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 1
