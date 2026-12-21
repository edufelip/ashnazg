"""Coordinate independent workers and reconstruct the verdict from durable evidence."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path
import threading
import time
import uuid
from statistics import median
from xml.etree import ElementTree

from .experience.flight_recorder import FlightRecorder
from .fleet_benchmark import HostSampler, aggregate, metrics
from .suite_evidence import check_manifest, classify, verify
from .suite_io import decode, encode, persist, read, sha
from .suite_junit import project
from .suite_plan import MAX_MANIFEST
from .suite_queue import Job, _history_dimensions, history, pick


_RECOVERABLE_RESULT_STATUSES = {
    "passed", "failed", "blocked", "inconclusive", "unsupported", "canceled",
    "infrastructure_error",
}
_SAFE_STAGE_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-")


def _safe_failure_stage(value):
    """Keep recovered diagnostics to the bounded stage vocabulary only."""

    if (not isinstance(value, str) or not value or len(value) > 96
            or any(char not in _SAFE_STAGE_CHARS for char in value)):
        return "dispatch"
    return value


def _recover_attempt_recording(root, index, record, flight, failure_stage, started):
    """Publish one crash receipt/result without replaying the guest action.

    The recorder journal is durable before an action returns.  If the worker
    thread or one of its child processes dies before the normal result path,
    recover only that immutable recording.  Existing receipts/results are
    never replaced; an incomplete recovery remains incomplete evidence.
    """

    if flight is None or record is None:
        return
    directory = root / "recordings" / str(index)
    result_path = root / f"{index}.result"
    if result_path.exists() or result_path.is_symlink():
        return
    receipt_path = directory / "receipt.json"
    try:
        if receipt_path.exists() or receipt_path.is_symlink():
            receipt = decode(read(receipt_path, 8 << 20))
        else:
            receipt = FlightRecorder.recover(
                directory, identity=record, failure_code="worker_process_crash")
        if not isinstance(receipt, dict):
            return
        recording = {name: sha(read(directory / name, 8 << 20))
                     for name in ("receipt.json", "events.jsonl", "manifest.json")}
        receipt_status = receipt.get("status")
        result_status = (receipt_status if receipt_status in _RECOVERABLE_RESULT_STATUSES
                         else "inconclusive")
        row = dict(record, status=result_status,
                   assertions=receipt.get("assertions", []),
                   failure_stage=_safe_failure_stage(failure_stage), recording=recording,
                   elapsed_ns=time.monotonic_ns() - started)
        if receipt_status == "failed_to_record":
            # Keep the strict runner result in an honest, verifiable state;
            # the recorder's failure status remains authoritative in receipt.
            row["recording_status"] = "failed_to_record"
        persist(result_path, encode(row))
    except Exception:
        # Recovery is deliberately fail-closed.  Never overwrite a malformed
        # or partial artifact in order to manufacture a terminal result.
        return


def _attempt(worker, context, case, cancel):
    root, index, identity, worker_id, inputs = context
    started = time.monotonic_ns()
    assigned = False
    status, assertions = "infrastructure_error", []
    clean = False
    release_locks = False
    record = None
    flight = None
    failure_stage = None
    try:
        try:
            lease = worker.acquire(index, case)
        except Exception:
            persist(root / f"{index}.assigned", encode(dict(identity, tombstone="infrastructure_error")))
            return "infrastructure_error"
        active = time.monotonic_ns()
        record = dict(identity, worker_id=worker_id, owner_id=lease.get("owner_id"),
                      session_id=lease["session_id"],
                      generation=lease["generation"], backend=inputs["backend"], mode=inputs["mode"])
        if (not isinstance(record["session_id"], str) or not record["session_id"]
                or type(record["generation"]) is not int or record["generation"] <= 0
                or sha(read(root / "manifest.json", MAX_MANIFEST)) != record["manifest_sha256"]):
            raise ValueError("worker identity or manifest invalid")
        persist(root / f"{index}.assigned", encode(record))
        if read(root / f"{index}.assigned") != encode(record):
            raise ValueError("assignment changed before dispatch")
        assigned = True
        directory = root / "recordings" / str(index)
        flight = FlightRecorder(directory)
        if hasattr(worker, "set_recorder"):
            worker.set_recorder(flight)
        if hasattr(worker, "bind_assignment"):
            worker.bind_assignment(root, index, record)
        if cancel.is_set():
            status = "canceled"
        else:
            try:
                status, assertions = worker.perform(case, cancel)
            except Exception:
                # A reply may have been lost after the input reached the guest.
                # No worker can be issued this work again.
                status, assertions = "inconclusive", []
                failure_stage = getattr(worker, "stage", "dispatch")
        for assertion in assertions:
            # Keep the wire receipt and result identical. Backend reason text
            # is intentionally excluded because it may contain app data.
            flight.add_assertion(assertion["id"], assertion["status"])
        receipt = flight.finish(identity=record, status=status)
        recording = {name: sha(read(directory / name, 8 << 20))
                     for name in ("receipt.json", "events.jsonl", "manifest.json")}
        row = dict(record, status=status, assertions=receipt["assertions"], failure_stage=failure_stage,
                   recording=recording,
                   elapsed_ns=time.monotonic_ns()-started)
        if "launch_protocol" in inputs:
            row["launch"] = worker.launch_hashes
        persist(root / f"{index}.result", encode(row))
    finally:
        if assigned:
            _recover_attempt_recording(
                root, index, record, flight,
                failure_stage or getattr(worker, "stage", "dispatch"), started)
        try:
            teardown = time.monotonic_ns()
            clean = worker.release() is True
        finally:
            # An acquire/setup failure did not produce an assignment, but the
            # worker may still have created a partial reservation.  The
            # runner may reuse the resource only when this explicit teardown
            # says it was cleaned.  A lost action reply remains conservative:
            # its account lock is retained even if the worker process itself
            # can be returned to the pool.
            release_locks = not assigned and clean
            setattr(worker, "_ashnazg_release_locks", release_locks)
            status_writer = getattr(worker, "normalized_status", None)
            if callable(status_writer):
                try:
                    normalized = status_writer()
                except Exception:
                    # A status projection must never replace the authoritative
                    # recorder/verifier result when an adapter has incomplete
                    # optional observations.
                    normalized = None
                if normalized is not None:
                    # Keep normalized status out of the strict result and
                    # cleanup schemas.  The wrapper binds the projection to
                    # this immutable assignment and the producer's actual
                    # lease identity.
                    try:
                        persist(root / f"{index}.status.json", encode(dict(
                            identity, worker_id=worker_id, status=normalized)))
                    except Exception:
                        # Status is an optional projection; recorder and
                        # verifier evidence remain authoritative if its write
                        # cannot be completed.
                        pass
            timing_writer = getattr(worker, "timing_snapshot", None)
            if callable(timing_writer):
                try:
                    timing = timing_writer()
                except Exception:
                    timing = None
                if timing is not None:
                    # Lifecycle timing is an optional sidecar because the
                    # strict cleanup/result receipts intentionally retain
                    # their existing schemas.  The clock and unmeasured list
                    # make absent boot/refill phases explicit.
                    try:
                        persist(root / f"{index}.timing.json", encode(dict(
                            identity, worker_id=worker_id, timing=timing)))
                    except Exception:
                        pass
            if assigned:
                end = time.monotonic_ns()
                persist(root / f"{index}.cleanup", encode(dict(
                    record, verified=clean, started_ns=active, finished_ns=end,
                    teardown=getattr(worker, "teardown", None),
                    queue_ns=active-started, cleanup_ns=end-teardown)))
    if not clean:
        return "infrastructure_error"
    return classify({(identity["case_id"], identity["replica"]): case["assertions"]}, [row])


def run_suite(manifest, output, workers, cancel=None, *, previous=None, epoch=None):
    start = epoch if epoch is not None else time.monotonic_ns()
    cancel = cancel or threading.Event()
    if not workers or len(workers) > 64:
        raise ValueError("no usable workers")
    root = Path(output)
    manifest = dict(manifest, run_id=uuid.uuid4().hex)
    data = encode(manifest)
    digest = sha(data)
    manifest = check_manifest(data, digest)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    persist(root / "manifest.json", data)
    run_id = manifest["run_id"]
    (root / "recordings").mkdir(mode=0o700)
    persist(root / "identity.json", encode(dict(run_id=run_id, manifest_sha256=digest)))

    estimates = history(manifest, previous)
    suite_median = (max(1, round(median(estimates.values())))
                    if estimates else None)
    pending, identities = {}, {}
    for i, (name, replica) in enumerate(manifest["entries"]):
        case = manifest["cases"][name]
        key = f"{name}#{replica}"
        estimate = estimates.get(name)
        if estimate is None:
            estimate = suite_median or case["estimate_ms"] or 1
        pending[key] = Job(key, estimate,
                           tuple(f"{p}#{replica}" for p in case["needs"]), tuple(case["locks"]))
        identities[key] = (i, dict(run_id=run_id, manifest_sha256=digest, case_id=name,
                                   replica=replica, attempt=1))

    available = list(enumerate(workers[:manifest["workers"]]))
    running, succeeded, held = {}, set(), set()
    refused_admissions = 0
    first = first_terminal = None
    with HostSampler() as sampler, ThreadPoolExecutor(
            max_workers=len(available), thread_name_prefix="suite") as executor:
        while running or pending:
            while available and pending and not cancel.is_set():
                job = pick(pending.values(), succeeded, held)
                if job is None:
                    break
                slot, worker = available.pop()
                held.update(job.locks)
                del pending[job.key]
                index, identity = identities[job.key]
                ctx = root, index, identity, f"w{slot}", manifest["inputs"]
                future = executor.submit(_attempt, worker, ctx,
                                         manifest["cases"][identity["case_id"]], cancel)
                running[future] = (slot, worker, job)
            if not running:
                for key in pending:
                    index, identity = identities[key]
                    unmet = [dep for dep in pending[key].needs if dep not in succeeded]
                    if cancel.is_set():
                        receipt = dict(identity, tombstone="canceled")
                    elif unmet:
                        receipt = dict(identity, tombstone="blocked", blocked_by=unmet)
                    else:
                        receipt = dict(identity, tombstone="infrastructure_error")
                    persist(root / f"{index}.assigned", encode(receipt))
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                slot, worker, job = running.pop(future)
                try:
                    state = future.result()
                except BaseException:
                    state = "infrastructure_error"
                if first_terminal is None:
                    first_terminal = time.monotonic_ns() - start
                if first is None and state in ("passed", "failed"):
                    first = time.monotonic_ns() - start
                if state in ("infrastructure_error", "inconclusive", "incomplete"):
                    # A failed setup has no durable assignment.  Once its
                    # teardown is verified, put only that undispatched
                    # reservation back and let an independent case proceed.
                    # Inconclusive work keeps its resource lock because the
                    # guest outcome is not known.  A dirty teardown also keeps
                    # both the worker and lock quarantined.
                    if state == "infrastructure_error" and getattr(
                            worker, "_ashnazg_release_locks", False):
                        held.difference_update(job.locks)
                        available.append((slot, worker))
                    if state == "infrastructure_error" and getattr(
                            worker, "capacity_refused", False):
                        refused_admissions += 1
                    continue
                if state == "passed":
                    succeeded.add(job.key)
                held.difference_update(job.locks)
                available.append((slot, worker))

    persist(root / "host-samples.json", encode(sampler.samples))
    result = verify(root, run_id, digest)
    result["host"] = aggregate(sampler.samples, result["passed"])
    result["host"]["window"] = "queue_through_cleanup"
    result["host"]["includes_boot_and_refill"] = False
    result["host"]["unmeasured"] = ["preboot", "pool_refill", "cooldown"]
    intervals, rows = [], []
    for i in range(len(manifest["entries"])):
        try:
            cleanup = decode(read(root / f"{i}.cleanup"))
            case, replica = manifest["entries"][i]
            outcome = decode(read(root / f"{i}.result"))
            owner = decode(read(root / f"{i}.assigned"))
            rows.append(dict(worker_id=cleanup["worker_id"], generation=cleanup["generation"],
                             owner_id=owner.get("owner_id"), case_id=case, replica=replica,
                             session_id=cleanup["session_id"], step_id=outcome.get("failure_stage")
                             or next((a["id"] for a in outcome["assertions"] if a.get("status") == "failed"), None),
                             status=result["cases"][f"{case}#{replica}"]))
            begin, end = cleanup["started_ns"], cleanup["finished_ns"]
            if type(begin) is type(end) is int and start <= begin < end <= time.monotonic_ns():
                intervals.append((begin, end))
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            continue
    peak = busy = 0
    for _, delta in sorted(event for a, b in intervals for event in ((a, 1), (b, -1))):
        busy += delta
        peak = max(peak, busy)
    result["host"]["requested_concurrency"] = manifest["workers"]
    result["host"]["observed_concurrency"] = peak
    result["host"]["refused_admissions"] = refused_admissions
    result["host"]["capacity_shadow"] = {
        "requested_concurrency": manifest["workers"],
        "observed_concurrency": peak,
        "refused_admissions": refused_admissions,
        "effective_concurrency": result["host"].get("effective_concurrency"),
        "source": ("host_sample" if result["host"].get("effective_concurrency") is not None
                   else "unmeasured"),
    }
    elapsed = time.monotonic_ns() - start
    result.update(schema=1, run_id=run_id, manifest_sha256=digest,
                  workload_sha256=manifest["workload_sha256"], elapsed_ns=elapsed,
                  history_cases=len(estimates), reset_mode=manifest["inputs"]["mode"], refill_ns=None,
                  worker_busy_ns=sum(end-begin for begin, end in intervals),
                  first_terminal_ns=first_terminal, first_result_ns=first, peak_workers=peak, requested_workers=manifest["workers"],
                  strategy=manifest["strategy"], verified_per_hour=(
                      metrics(result["passed"], elapsed / 1e9, None, [])[0]
                      if result["status"] == "passed" else None))
    xml = project(result["cases"].items())
    if result["status"] == "incomplete" and "incomplete" not in result["cases"].values():
        xml = project([*result["cases"].items(), ("suite-integrity", "incomplete")])
    persist(root / "junit.xml", ElementTree.tostring(xml, encoding="utf-8", xml_declaration=True))
    persist(root / "workers.json", encode({"schema": 1, "workers": rows}))
    persist(root / "summary.json", encode(result))
    history_entries = []
    for index, (case_id, replica) in enumerate(manifest["entries"]):
        try:
            cleanup = decode(read(root / f"{index}.cleanup"))
            elapsed_ns = cleanup["finished_ns"] - cleanup["started_ns"]
            if (cleanup.get("verified") is True and type(elapsed_ns) is int
                    and elapsed_ns > 0):
                history_entries.append(dict(
                    case_id=case_id, replica=replica, attempt=1,
                    elapsed_ns=elapsed_ns,
                    dimensions=_history_dimensions(manifest, case_id)))
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            continue
    # Keep the timing index separate from strict suite receipts.  It is only
    # eligible for a future run after the verdict is already passed and the
    # receipt verifier has observed every cleanup.
    try:
        persist(root / "history.json", encode(dict(
            schema=1, run_id=run_id, manifest_sha256=digest, status=result["status"],
            entries=history_entries)))
    except Exception:
        # Historical timing is an optional post-verdict index; never replace
        # the strict result or cleanup evidence with a history write failure.
        pass
    return result
