package dev.ashnazg.fixture;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/** Pure rules behind the notes fixture, kept free of Android types so the JVM can test them. */
final class NotesRules {
    static final String NO_FAULT = "none";
    /** The write is reported as saved and dropped. */
    static final String DISCARD_WRITE = "discard-write";
    /** The write lands and another owner's notes disappear. */
    static final String COLLATERAL_DELETE = "collateral-delete";
    static final String WRONG_OWNER = "wrong-owner";
    static final String LOSE_DRAFT = "lose-draft";
    static final String RESUBMIT_ON_RESTORE = "resubmit-on-restore";
    static final String HELP_RESETS_FILTER = "help-resets-filter";
    /** An uncertain write is sent again under a new operation ID. */
    static final String RESEND_NEW_OPERATION = "resend-new-operation";
    /** An uncertain write stays pending forever. */
    static final String NEVER_RECONCILE = "never-reconcile";
    static final Set<String> FAULTS = Set.of(NO_FAULT, DISCARD_WRITE, COLLATERAL_DELETE, WRONG_OWNER,
            LOSE_DRAFT, RESUBMIT_ON_RESTORE, HELP_RESETS_FILTER, RESEND_NEW_OPERATION, NEVER_RECONCILE);

    static final String DEFAULT_FILTER = "red";
    private static final Pattern NAME = Pattern.compile("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}");

    record Entry(int id, String word, String color) {}

    enum Recovery { SEND, ASK_STATUS, SEND_AS_NEW, WAIT }

    private NotesRules() {}

    static String name(String value, String fallback) {
        return value != null && NAME.matcher(value).matches() ? value : fallback;
    }

    /** An unknown fault must not look like the healthy app. */
    static String fault(String value) {
        if (value == null) return NO_FAULT;
        if (!FAULTS.contains(value)) throw new IllegalArgumentException("unknown notes fault");
        return value;
    }

    static String otherOwner(String owner) { return "B".equals(owner) ? "A" : "B"; }

    /** Each query has two blue and two red matches, so a lost filter keeps the result count. */
    static List<Entry> catalog(int seed) {
        int base = Math.floorMod(seed, 7) * 10;
        List<Entry> entries = new ArrayList<>();
        entries.add(new Entry(base + 1, "coat", "red"));
        entries.add(new Entry(base + 2, "coat", "blue"));
        entries.add(new Entry(base + 7, "coat", "blue"));
        entries.add(new Entry(base + 8, "coat", "red"));
        entries.add(new Entry(base + 9, "boot", "blue"));
        return entries;
    }

    /** A write that may have reached the service is asked about before it is sent again. */
    static Recovery recovery(boolean uncertain, String fault) {
        if (!uncertain) return Recovery.SEND;
        if (NEVER_RECONCILE.equals(fault)) return Recovery.WAIT;
        return RESEND_NEW_OPERATION.equals(fault) ? Recovery.SEND_AS_NEW : Recovery.ASK_STATUS;
    }
}
