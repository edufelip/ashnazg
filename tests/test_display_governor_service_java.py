import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCES = [
    ROOT / "runtime/display-governor/service/src/com/ashnazg/displaygovernor/LeasePolicy.java",
    ROOT / "runtime/display-governor/service/src/com/ashnazg/displaygovernor/ActivityGovernor.java",
]


HARNESS = r"""
import com.ashnazg.displaygovernor.ActivityGovernor;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

public final class DisplayGovernorServiceHarness {
    private static final long SECOND = 1_000_000_000L;
    private static final String FIRST = "00000000-0000-0000-0000-000000000001";

    private static final class Display implements ActivityGovernor.Display {
        final List<Integer> requests = new ArrayList<>();
        boolean acknowledge = true;

        @Override public ActivityGovernor.ModeAcknowledgement requestConfig(int config) {
            requests.add(config);
            return acknowledge
                    ? ActivityGovernor.ModeAcknowledgement.acknowledged(config, requests.size())
                    : ActivityGovernor.ModeAcknowledgement.rejected(requests.size());
        }
    }

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }

    private static void checkEquals(Object expected, Object actual, String message) {
        if (!expected.equals(actual)) throw new AssertionError(message + ": " + actual);
    }

    private static void policyUsesLeaseTtlAndQuietGrace() {
        AtomicLong clock = new AtomicLong();
        Display display = new Display();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);
        check(governor.actionStarted(FIRST), "first action starts");
        clock.set(29 * SECOND);
        check(!governor.actionStarted(FIRST), "repeat renews existing lease");
        clock.set(30 * SECOND);
        check(governor.activeCount() == 1, "renewed lease remains active");
        clock.set(59 * SECOND);
        check(governor.activeCount() == 0, "renewed lease expires at ttl");
        check(!governor.actionStarted(FIRST), "expired action token is ignored");
        checkEquals(List.of(1), display.requests, "expired token makes no mode request");
        check(!governor.actionStarted("00000000-0000-0000-0000-000000000003"), "new action keeps active mode");
        checkEquals(List.of(1), display.requests, "new action reuses active mode");
        check(governor.actionSettled("00000000-0000-0000-0000-000000000003"), "new action settles");
        clock.set(61 * SECOND);
        check(governor.tick(), "new action settles after quiet grace");
        checkEquals(List.of(1, 0), display.requests, "new action returns to idle");
    }

    private static void missingAckIsNotSuccess() {
        AtomicLong clock = new AtomicLong();
        Display display = new Display();
        display.acknowledge = false;
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);
        check(!governor.actionStarted(FIRST), "missing acknowledgement fails closed");
        check(governor.selectedConfig() == ActivityGovernor.IDLE_CONFIG, "selection stays idle");
        check(!governor.isAvailable(), "service becomes unavailable");
    }

    public static void main(String[] args) {
        policyUsesLeaseTtlAndQuietGrace();
        missingAckIsNotSuccess();
        System.out.println("DisplayGovernor service contract passed");
    }
}
"""


class DisplayGovernorServiceJavaTests(unittest.TestCase):
    def test_service_activity_governor_contract(self):
        javac = shutil.which("javac")
        java = shutil.which("java")
        if not javac or not java:
            self.skipTest("JDK is unavailable")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            harness = root / "DisplayGovernorServiceHarness.java"
            harness.write_text(HARNESS, encoding="utf-8")
            classes = root / "classes"
            classes.mkdir()
            compiled = subprocess.run(
                [javac, "--release", "17", "-d", str(classes), *(str(source) for source in SOURCES), str(harness)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [java, "-ea", "-cp", str(classes), "DisplayGovernorServiceHarness"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "DisplayGovernor service contract passed")


if __name__ == "__main__":
    unittest.main()
