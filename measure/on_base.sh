#!/usr/bin/env bash
# Each branch's new tests, as they are, and again with only the old behaviour put back.
set -u
rm -rf "$RUNNER_TEMP/old"; git worktree prune
case "$1" in
extract)
  git worktree add --detach "$RUNNER_TEMP/old" origin/10wh/runtime-extract && cd "$RUNNER_TEMP/old"
  cargo test --locked --lib runtime_ 2>&1 | tail -60
  sed -i 's/if \*block == ZEROS\[..block.len()\]/if false/' src/runtime_extract.rs; git diff
  cargo test --locked --lib runtime_extract:: 2>&1 | grep -E "^test |panicked|allocated" ;;
template)
  git worktree add --detach "$RUNNER_TEMP/old" origin/10wh/template-hash && cd "$RUNNER_TEMP/old"
  swift test --package-path platform/macos 2>&1 | tail -30
  echo "== hash the template on every start again"
  sed -i '' 's/^        try requireHash(kernel, .*/&; try requireHash(rootfs, file: manifest.files["rootfs.ext4"]!)/' platform/macos/Sources/AshnazgVM/Assets.swift; git diff
  swift test --package-path platform/macos 2>&1 | grep -E "error:|Executed"
  git checkout -q .
  echo "== never check the template"
  sed -i '' '/try Self.requireHash(rootfs/d' platform/macos/Sources/AshnazgVM/Assets.swift; git diff
  swift test --package-path platform/macos 2>&1 | grep -E "error:|Executed" ;;
offline)
  git worktree add --detach "$RUNNER_TEMP/old" origin/10wh/offline-start && cd "$RUNNER_TEMP/old"
  python3 -m unittest tests.test_redroid 2>&1 | tail -15
  git checkout -q origin/main -- scripts/redroid.py
  python3 -m unittest tests.test_redroid.LocalImageTests 2>&1 | tail -40 ;;
slow)
  git worktree add --detach "$RUNNER_TEMP/old" origin/10wh/slow-link-start && cd "$RUNNER_TEMP/old"
  python3 -m unittest tests.test_redroid 2>&1 | tail -5
  git checkout -q origin/main -- scripts/redroid.py
  python3 -m unittest tests.test_redroid.ImagePullTests 2>&1 | tail -12 ;;
esac
exit 0
