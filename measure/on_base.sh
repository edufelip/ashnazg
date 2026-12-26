#!/usr/bin/env bash
# The new tests of a branch must fail once only the old behaviour is put back.
set -u
git worktree add --detach "$RUNNER_TEMP/old" origin/10wh/download-window
cd "$RUNNER_TEMP/old"
cargo test --locked --lib runtime_download:: 2>&1 | tail -40
sed -i '/http2_initial_stream_window_size/d; /http2_initial_connection_window_size/d; /pool_idle_timeout/d' src/runtime_download.rs
git diff
cargo test --locked --lib runtime_download:: 2>&1 | tail -60
