package dev.ashnazg.fixture;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Intent;
import android.os.Bundle;
import android.view.View;

import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;

import com.google.android.apps.common.testing.accessibility.framework.AccessibilityCheckPreset;
import com.google.android.apps.common.testing.accessibility.framework.AccessibilityCheckResult.AccessibilityCheckResultType;
import com.google.android.apps.common.testing.accessibility.framework.AccessibilityHierarchyCheck;
import com.google.android.apps.common.testing.accessibility.framework.AccessibilityHierarchyCheckResult;
import com.google.android.apps.common.testing.accessibility.framework.uielement.AccessibilityHierarchyAndroid;
import com.google.android.apps.common.testing.accessibility.framework.uielement.ViewHierarchyElement;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import org.junit.Test;
import org.junit.runner.RunWith;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;

/**
 * Runs Google's Accessibility Test Framework over the audit fixture and reports
 * each finding as one JSON line in the instrumentation status stream. Only rule
 * names, resource entry names and fixed keys leave the device: never screen
 * text, bounds or messages.
 */
@RunWith(AndroidJUnit4.class)
public final class AccessibilityAuditTest {
    static final String STATUS_KEY = "ashnazgAudit";
    static final String SOURCE = "android-atf";
    static final String SCOPE = "activity-content";
    static final int MAX_FINDINGS = 100;
    private static final int STATUS_IN_PROGRESS = 2;
    private static final String LABEL_RULE = "SpeakableTextPresentCheck";

    private final Instrumentation instrumentation = InstrumentationRegistry.getInstrumentation();

    @Test public void notesMissingLabelIsReported() throws Exception {
        assertSeededIssueFound(AccessibilityAuditActivity.SCREEN_NOTES, "audit_notes_save");
    }

    @Test public void notesCorrectedLabelIsNotReported() throws Exception {
        assertLabelRuleQuiet(AccessibilityAuditActivity.SCREEN_NOTES);
    }

    @Test public void queueMissingLabelIsReported() throws Exception {
        assertSeededIssueFound(AccessibilityAuditActivity.SCREEN_QUEUE, "audit_queue_retry");
    }

    @Test public void queueCorrectedLabelIsNotReported() throws Exception {
        assertLabelRuleQuiet(AccessibilityAuditActivity.SCREEN_QUEUE);
    }

    private void assertSeededIssueFound(String screen, String target) throws Exception {
        Audit audit = audit(screen, AccessibilityAuditActivity.VARIANT_MISSING_LABEL);
        assertEquals("the seeded missing label was not found", 1, audit.count(LABEL_RULE, target));
    }

    private void assertLabelRuleQuiet(String screen) throws Exception {
        Audit audit = audit(screen, AccessibilityAuditActivity.VARIANT_CORRECTED);
        assertTrue("the label rule did not run", audit.evaluatedRules.contains(LABEL_RULE));
        assertFalse("the corrected label was reported", audit.rules().contains(LABEL_RULE));
    }

    private Audit audit(String screen, String variant) throws Exception {
        Intent intent = new Intent(instrumentation.getTargetContext(), AccessibilityAuditActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(AccessibilityAuditActivity.SCREEN_EXTRA, screen)
                .putExtra(AccessibilityAuditActivity.VARIANT_EXTRA, variant);
        Activity activity = instrumentation.startActivitySync(intent);
        try {
            instrumentation.waitForIdleSync();
            Audit audit = new Audit();
            instrumentation.runOnMainSync(
                    () -> audit.scan(activity.findViewById(android.R.id.content)));
            report(audit, screen, variant);
            return audit;
        } finally {
            instrumentation.runOnMainSync(activity::finish);
            instrumentation.waitForIdleSync();
        }
    }

    private void report(Audit audit, String screen, String variant) throws JSONException {
        int reported = Math.min(audit.findings.size(), MAX_FINDINGS);
        for (Finding finding : audit.findings.subList(0, reported)) {
            send(line("finding", screen, variant)
                    .put("rule", finding.rule)
                    .put("target", finding.target)
                    .put("severity", finding.severity));
        }
        // Always last. Its absence, or a count that differs, marks a cut-off report.
        send(line("scan", screen, variant)
                .put("findings", reported)
                .put("truncated", reported < audit.findings.size())
                .put("evaluated_rules", new JSONArray(audit.evaluatedRules))
                .put("not_run_rules", new JSONArray(audit.notRunRules)));
    }

    private static JSONObject line(String type, String screen, String variant) throws JSONException {
        return new JSONObject().put("type", type).put("source", SOURCE)
                .put("screen", screen).put("state", variant).put("scope", SCOPE);
    }

    private void send(JSONObject line) {
        Bundle status = new Bundle();
        status.putString(STATUS_KEY, line.toString());
        instrumentation.sendStatus(STATUS_IN_PROGRESS, status);
    }

    private record Finding(String rule, String target, String severity) { }

    private static final class Audit {
        final List<Finding> findings = new ArrayList<>();
        final Set<String> evaluatedRules = new TreeSet<>();
        final Set<String> notRunRules = new TreeSet<>();

        void scan(View root) {
            AccessibilityHierarchyAndroid hierarchy =
                    AccessibilityHierarchyAndroid.newBuilder(root).build();
            int elements = hierarchy.getActiveWindow().getAllViews().size();
            assertTrue("the audited hierarchy is empty", elements > 0);
            for (AccessibilityHierarchyCheck check : AccessibilityCheckPreset
                    .getAccessibilityHierarchyChecksForPreset(
                            AccessibilityCheckPreset.VERSION_4_0_CHECKS)) {
                String rule = check.getClass().getSimpleName();
                Set<ViewHierarchyElement> notRun = new HashSet<>();
                boolean skippedScreen = false;
                int found = findings.size();
                for (AccessibilityHierarchyCheckResult result : check.runCheckOnHierarchy(hierarchy)) {
                    AccessibilityCheckResultType type = result.getType();
                    if (type == AccessibilityCheckResultType.NOT_RUN) {
                        // Without an element the rule usually skipped the screen, for example for its Android version.
                        if (result.getElement() == null) skippedScreen = true;
                        else notRun.add(result.getElement());
                    } else if (type == AccessibilityCheckResultType.ERROR
                            || type == AccessibilityCheckResultType.WARNING
                            || type == AccessibilityCheckResultType.INFO) {
                        findings.add(new Finding(rule, alias(result.getElement()),
                                type.name().toLowerCase(java.util.Locale.ROOT)));
                    }
                }
                // A rule that skipped every element checked nothing, so it cannot support "clean". A finding
                // proves that it did run: TextSizeCheck also names no element when one text has no known unit.
                boolean checkedNothing = skippedScreen || notRun.size() >= elements;
                (checkedNothing && findings.size() == found ? notRunRules : evaluatedRules).add(rule);
            }
        }

        int count(String rule, String target) {
            return (int) findings.stream()
                    .filter(item -> item.rule.equals(rule) && item.target.equals(target)).count();
        }

        Set<String> rules() {
            Set<String> rules = new TreeSet<>();
            for (Finding finding : findings) rules.add(finding.rule);
            return rules;
        }

        private static String alias(ViewHierarchyElement element) {
            String name = element == null ? null : element.getResourceName();
            return name == null ? "unidentified" : name.substring(name.lastIndexOf('/') + 1);
        }
    }
}
