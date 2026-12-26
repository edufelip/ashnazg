"""Adds the same logging to either arm: every event received, and all thread stacks when a wait ends after a long silence."""
import re, sys
path = sys.argv[1] + "/agent-android/agent/src/main/java/dev/ashnazg/agent/UiController.java"
s = open(path).read()
a = "            lastAccessibilityEventAtMs.set(SystemClock.elapsedRealtime());\n"
assert s.count(a) == 1
s = s.replace(a, a + '            Log.i("WAITDIAG", "event t=" + SystemClock.uptimeMillis() + " type=" + event.getEventType());\n')
a = "        Snapshot finalSample = target.id != null ? sample : capture(false);\n"
assert s.count(a) == 1
s = s.replace(a, """        long silent = SystemClock.elapsedRealtime() - lastAccessibilityEventAtMs.get();
        Log.i("WAITDIAG", "deadline t=" + SystemClock.uptimeMillis() + " silent=" + silent);
        if (silent > 500) for (Map.Entry<Thread, StackTraceElement[]> e : Thread.getAllStackTraces().entrySet()) {
            StringBuilder out = new StringBuilder("stack " + e.getKey().getName() + ":");
            for (StackTraceElement f : e.getValue()) out.append(" < ").append(f.getClassName()).append('.').append(f.getMethodName());
            Log.i("WAITDIAG", out.toString());
        }
""" + a)
a = "        long deadline = started + timeoutMs;\n"
assert s.count(a) == 1
s = s.replace(a, a + '        Log.i("WAITDIAG", "wait t=" + SystemClock.uptimeMillis());\n')
open(path, "w").write(s)
