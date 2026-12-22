import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "agent-android/agent/src/main/java/dev/ashnazg/agent/ActivityGovernor.java"


HARNESS = r"""
import dev.ashnazg.agent.ActivityGovernor;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

public final class ActivityGovernorHarness {
    private static final long SECOND = 1_000_000_000L;
    private static final String FIRST = "00000000-0000-0000-0000-000000000001";
    private static final String SECOND_ACTION = "00000000-0000-0000-0000-000000000002";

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

    private static void defaultOff() {
        AtomicLong clock = new AtomicLong();
        Display display = new Display();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display);
        check(!governor.actionStarted(FIRST), "default governor is off");
        check(!governor.actionStarted("snapshot"), "snapshot is neutral");
        check(!governor.actionStarted("ping"), "ping is neutral");
        governor.tick();
        checkEquals(List.of(), display.requests, "disabled governor makes no requests");
    }

    private static void burstAndQuiet() {
        AtomicLong clock = new AtomicLong();
        Display display = new Display();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);
        check(governor.actionStarted(FIRST), "first action enters active mode");
        check(!governor.actionStarted(FIRST), "repeat renews without another request");
        checkEquals(List.of(1), display.requests, "active mode requested once");
        check(governor.actionSettled(FIRST), "matching action settles");
        clock.set(2 * SECOND - 1);
        check(!governor.tick(), "quiet grace has not elapsed");
        clock.set(2 * SECOND);
        check(governor.tick(), "idle mode requested at grace deadline");
        checkEquals(List.of(1, 0), display.requests, "active then idle modes");
    }

    private static void renewsAndIgnoresForeign() {
        AtomicLong clock = new AtomicLong();
        Display display = new Display();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);
        check(governor.actionStarted(FIRST), "first action starts");
        check(!governor.actionStarted(SECOND_ACTION), "overlap keeps active mode without another request");
        clock.set(29 * SECOND);
        check(!governor.actionStarted(FIRST), "repeat renews lease");
        clock.set(30 * SECOND);
        check(governor.activeCount() == 1, "renewed lease remains active");
        check(!governor.actionSettled("00000000-0000-0000-0000-000000000099"), "foreign token ignored");
        check(governor.activeCount() == 1, "foreign settle cannot release active action");
        clock.set(59 * SECOND + 1);
        check(governor.activeCount() == 0, "lease expires after renewed ttl");
        check(!governor.actionStarted(FIRST), "expired token is ignored");
        checkEquals(List.of(1), display.requests, "expired token makes no mode request");
    }

    private static void failsClosedWithoutAck() {
        AtomicLong clock = new AtomicLong();
        Display display = new Display();
        display.acknowledge = false;
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);
        check(!governor.actionStarted(FIRST), "unacknowledged request is rejected");
        check(governor.selectedConfig() == ActivityGovernor.IDLE_CONFIG, "selection is not synthesized");
        check(!governor.isAvailable(), "governor becomes unavailable after missing ack");
        display.acknowledge = true;
        clock.set(2 * SECOND);
        check(!governor.tick(), "unavailable governor does not retry implicitly");
        checkEquals(List.of(1), display.requests, "no implicit mode request after failure");
    }

    public static void main(String[] args) {
        defaultOff();
        burstAndQuiet();
        renewsAndIgnoresForeign();
        failsClosedWithoutAck();
        System.out.println("ActivityGovernor contract passed");
    }
}
"""


class ActivityGovernorJavaTests(unittest.TestCase):
    def test_guest_activity_governor_contract(self):
        javac = shutil.which("javac")
        java = shutil.which("java")
        if not javac or not java:
            self.skipTest("JDK is unavailable")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            harness = root / "ActivityGovernorHarness.java"
            harness.write_text(HARNESS, encoding="utf-8")
            classes = root / "classes"
            classes.mkdir()
            compiled = subprocess.run(
                [javac, "--release", "17", "-d", str(classes), str(SOURCE), str(harness)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [java, "-ea", "-cp", str(classes), "ActivityGovernorHarness"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "ActivityGovernor contract passed")


if __name__ == "__main__":
    unittest.main()
