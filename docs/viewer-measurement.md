# Independent viewer measurement

`android_viewer_probe.py` measures read-only viewer traffic while a separate
worker performs the same semantic actions. It does not send input through the
viewer channel. Each run creates a fresh worker lease and fresh read-only MCP
viewer, so the counter starts at zero and a previous viewer cannot affect the
next run.

Run it only with an already-built release binary, the pinned Android agent and
fixture APKs, and an explicitly approved disposable emulator:

```sh
python3 -B scripts/android_viewer_probe.py \
  --binary target/release/ashnazg \
  --disposable-serial emulator-5554 \
  --agent agent-android/agent/build/outputs/apk/debug/agent-debug.apk \
  --fixture agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk \
  --rates 0 5 30 --runs 3 --blocks 3 \
  --block-seconds 1.5 --actions-per-group 2 > viewer.json
```

The command does not auto-select a device or silently use another guest; it
starts only the explicitly supplied disposable guest through the owned worker.
It never retries an ambiguous action. The serial must match the
disposable-emulator pattern. Exit status 0 means the complete receipt is
claimable; any missing, short, changed, or unclean observation returns exit
status 1 and `status: "inconclusive"`.

## Balance and workload

There are three rates by default: idle (`0`), low (`5`) and high (`30`) Hz.
Within every run, the three cyclic block orders put each rate in each block
position exactly once. Every rate therefore receives the same number of
groups, and every group performs the same number of counter taps. `--runs`
repeats the balanced schedule with a new lease; it is not a longer sample on
one guest. The safe bounds are 1–5 runs, 3 or 6 blocks, 0.1–4 seconds per
block, and 1–4 actions per group. The pacing-time budget is capped at 120
seconds:

```
runs × blocks × number_of_rates × block_seconds
```

Startup, semantic actions, final pixel confirmation and cleanup are outside
that pacing-time budget and remain visible in the per-run receipt.

## What is measured

`by_rate[rate].semantic_latency_ms` describes the monotonic duration of the
worker MCP `ui_act` request through its accepted, settled semantic snapshot.
It is not a tap-to-pixel latency and no pass/fail threshold is invented for
it. The receipt retains count, min, p50, p95, max and mean for the matched
actions.

`by_rate[rate].traffic_bytes` is the sum of bytes returned by successful viewer
`ui_screenshot` calls during pacing blocks. `viewer_requests` also counts
failed attempts. `screenshots` counts structurally valid PNG responses.
`late_frames` counts captures that finished after a block's deadline. A block
can have at most one. It is never shown, but its bytes and time are included
because the guest did that work. Shown frames equal `screenshots` minus
`late_frames`.
Confirmation screenshots used to verify the final counter are deliberately
excluded from pacing traffic. `traffic_bytes_per_second` uses the observed
elapsed pacing time, not the requested FPS; requested rates are controls, not
delivered-FPS claims.

## Fail-closed controls

A group is not claimable when any of the following occurs:

- a viewer response is missing, not a PNG, structurally short, or truncated;
- a semantic tree is missing, has `truncated != false`, lacks a positive
  snapshot ID, or has a missing/ambiguous counter node;
- an action response does not advance the snapshot ID, changes the counter
  node identity, or does not show the exact expected count;
- a group has too few actions, viewer samples, or traffic accounting fields;
- a run has missing/short blocks, a changed order, an unclean release, or a
  failed pixel confirmation.

The aggregator never substitutes zero for a missing group. It returns
`status: "inconclusive"` and leaves that rate's aggregate values null unless
all requested runs and groups are complete. A passed receipt means every rate
has the same number of matched semantic actions, every pacing response is
valid, and every worker release is clean; it does not establish that one rate
is faster or better than another.

The focused offline checks are:

```sh
python3 -B -m unittest discover -s tests -p 'test_android_viewer_probe.py' -v
python3 -B -m unittest discover -s tests -p 'test_experience_viewer_pacing.py' -v
```
