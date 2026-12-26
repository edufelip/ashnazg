"""Run the harness in module-sized groups with the standard unittest runner."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import io
import os
from pathlib import Path
import sys
import time
import unittest


def run_module(filename):
    # Discover in the worker so load_tests, import failures, skips and fixtures
    # stay together and test objects never need to cross process boundaries.
    stream = io.StringIO()
    suite = unittest.TestLoader().discover("tests", pattern=filename)
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    return stream.getvalue(), result.testsRun, len(result.skipped), result.wasSuccessful()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    parser.add_argument("--jobs", type=int, default=min(cpus, 8))
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")

    # A package may define load_tests or contain duplicate filenames. Keep
    # standard recursive discovery in charge if the flat layout changes.
    tests = Path("tests")
    files = sorted(path.name for path in tests.glob("test*.py") if path.is_file() and path.stem.isidentifier())
    if args.jobs == 1 or len(files) < 2 or any(tests.glob("*/__init__.py")):
        unittest.main(module=None, argv=["unittest", "discover", "-s", "tests", "-v"])

    start = time.monotonic()
    total = skipped = 0
    success = True
    with ProcessPoolExecutor(max_workers=min(args.jobs, len(files))) as pool:
        futures = [pool.submit(run_module, name) for name in files]
        for future in as_completed(futures):
            output, count, skips, passed = future.result()
            sys.stderr.write(output)
            total += count
            skipped += skips
            success &= passed

    print(f"Ran {total} tests in {time.monotonic() - start:.3f}s across the harness",
          file=sys.stderr)
    if success and not (total or skipped):
        print("NO TESTS RAN", file=sys.stderr)
        return 5
    print("OK" if success else "FAILED", f"(skipped={skipped})", file=sys.stderr)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
