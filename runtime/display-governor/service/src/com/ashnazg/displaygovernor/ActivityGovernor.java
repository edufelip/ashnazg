package com.ashnazg.displaygovernor;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.function.LongSupplier;
import java.util.regex.Pattern;

/**
 * Bounded activity-to-HWC policy adapter.
 *
 * <p>The two-argument constructor is deliberately disabled.  The explicit
 * three-argument constructor is required only after the pinned guest has
 * passed its HWC capability audit.  Mode changes are accepted only with an
 * explicit acknowledgement for the requested config; a missing, rejected or
 * mismatched acknowledgement permanently disables this instance.</p>
 */
public final class ActivityGovernor {
    public static final int IDLE_CONFIG = 0;
    public static final int ACTIVE_CONFIG = 1;
    private static final int MAX_ACTIVE_LEASES = 16;

    private static final Pattern CANONICAL_UUID = Pattern.compile(
            "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}");

    /** Narrow HWC policy boundary; callers must not route this through a shell. */
    public interface Display {
        ModeAcknowledgement requestConfig(int config);
    }

    /** Readback returned by the HWC adapter after a bounded request. */
    public static final class ModeAcknowledgement {
        private final boolean acknowledged;
        private final int selectedConfig;
        private final long requestSequence;

        private ModeAcknowledgement(boolean acknowledged, int selectedConfig, long requestSequence) {
            this.acknowledged = acknowledged;
            this.selectedConfig = selectedConfig;
            this.requestSequence = requestSequence;
        }

        public static ModeAcknowledgement acknowledged(int selectedConfig, long requestSequence) {
            return new ModeAcknowledgement(true, selectedConfig, requestSequence);
        }

        public static ModeAcknowledgement rejected(long requestSequence) {
            return new ModeAcknowledgement(false, -1, requestSequence);
        }

        public boolean acknowledged() {
            return acknowledged;
        }

        public int selectedConfig() {
            return selectedConfig;
        }

        public long requestSequence() {
            return requestSequence;
        }
    }

    private final LeasePolicy policy;
    private final Display display;
    private final boolean enabled;
    private final Map<String, Long> sequences = new HashMap<>();
    private final Set<String> expiredTokens = new HashSet<>();
    private boolean available;
    private int selectedConfig = IDLE_CONFIG;
    private long lastAcknowledgedSequence;
    private String failureReason;

    /** Creates a safe no-op governor. */
    public ActivityGovernor(LongSupplier clock, Display display) {
        this(clock, display, false);
    }

    /** Creates an explicitly enabled governor for an already-qualified guest. */
    public ActivityGovernor(LongSupplier clock, Display display, boolean enabled) {
        Objects.requireNonNull(clock, "clock");
        this.policy = new LeasePolicy(clock);
        this.display = display;
        this.enabled = enabled;
        this.available = enabled && display != null;
        if (enabled && display == null) {
            failureReason = "display adapter is unavailable";
        }
    }

    /** Starts a trusted action from the guest control adapter. */
    public synchronized boolean actionStarted(String actionId) {
        return actionStarted(actionId, true);
    }

    /** Starts an action only when its control envelope was authenticated. */
    public synchronized boolean actionStarted(String actionId, boolean authenticated) {
        if (!enabled || !available || !authenticated || !validActionId(actionId)
                || neutralAction(actionId)) {
            return false;
        }
        if (expiredTokens.contains(actionId)) {
            return false;
        }

        Long sequence = sequences.get(actionId);
        if (sequence != null) {
            // remainingNanos purges expired leases.  An expired token is not
            // silently turned into a fresh action with the same identifier.
            if (policy.remainingNanos(actionId) <= 0) {
                rememberExpired(actionId);
                sequences.remove(actionId);
                return false;
            }
            long next = sequence == Long.MAX_VALUE ? Long.MAX_VALUE : sequence + 1;
            if (next == Long.MAX_VALUE || !policy.renew(actionId, next)) {
                sequences.remove(actionId);
                return false;
            }
            sequences.put(actionId, next);
            return false;
        }

        boolean wasIdle = policy.activeCount() == 0;
        if (!policy.acquire(actionId)) {
            // A lease not owned by this adapter is a foreign token.  It must
            // not be renewed, released or used to infer HWC activity.
            return false;
        }
        sequences.put(actionId, 0L);
        if (!wasIdle || selectedConfig == ACTIVE_CONFIG) {
            return false;
        }
        if (!requestConfig(ACTIVE_CONFIG)) {
            policy.release(actionId);
            sequences.remove(actionId);
            return false;
        }
        return true;
    }

    /** Releases only the matching action after its settle barrier. */
    public synchronized boolean actionSettled(String actionId) {
        if (!enabled || !available || !validActionId(actionId) || neutralAction(actionId)
                || !sequences.containsKey(actionId)) {
            return false;
        }
        sequences.remove(actionId);
        boolean released = policy.release(actionId);
        if (!released) {
            rememberExpired(actionId);
        }
        return released;
    }

    /** Failed actions use the same matching-token release path. */
    public synchronized boolean actionFailed(String actionId) {
        return actionSettled(actionId);
    }

    /** Applies a due quiet transition and never creates a background timer. */
    public synchronized boolean tick() {
        if (!enabled || !available) {
            return false;
        }
        removeExpiredTokens();
        if (policy.activeCount() != 0 || policy.nanosUntilNextChange() != 0
                || selectedConfig == IDLE_CONFIG) {
            return false;
        }
        if (!requestConfig(IDLE_CONFIG)) {
            return false;
        }
        return true;
    }

    public synchronized int activeCount() {
        if (!enabled) {
            return 0;
        }
        removeExpiredTokens();
        return policy.activeCount();
    }

    public synchronized int selectedConfig() {
        return selectedConfig;
    }

    public synchronized boolean isAvailable() {
        return available;
    }

    public synchronized String failureReason() {
        return failureReason;
    }

    public boolean isEnabled() {
        return enabled;
    }

    private boolean requestConfig(int config) {
        if (display == null || (config != IDLE_CONFIG && config != ACTIVE_CONFIG)) {
            failClosed("display adapter is unavailable");
            return false;
        }
        ModeAcknowledgement acknowledgement;
        try {
            acknowledgement = display.requestConfig(config);
        } catch (RuntimeException failure) {
            failClosed("display request failed");
            return false;
        }
        if (acknowledgement == null || !acknowledgement.acknowledged()
                || acknowledgement.selectedConfig() != config
                || acknowledgement.requestSequence() <= lastAcknowledgedSequence) {
            failClosed("display request was not acknowledged");
            return false;
        }
        lastAcknowledgedSequence = acknowledgement.requestSequence();
        selectedConfig = acknowledgement.selectedConfig();
        return true;
    }

    private void failClosed(String reason) {
        available = false;
        failureReason = reason;
        for (String actionId : sequences.keySet()) {
            policy.release(actionId);
        }
        sequences.clear();
    }

    private void removeExpiredTokens() {
        for (String actionId : new HashMap<>(sequences).keySet()) {
            if (policy.remainingNanos(actionId) <= 0) {
                rememberExpired(actionId);
                sequences.remove(actionId);
            }
        }
    }

    private void rememberExpired(String actionId) {
        if (expiredTokens.size() == MAX_ACTIVE_LEASES) {
            String first = expiredTokens.iterator().next();
            expiredTokens.remove(first);
        }
        expiredTokens.add(actionId);
    }

    private static boolean validActionId(String actionId) {
        return actionId != null && CANONICAL_UUID.matcher(actionId).matches();
    }

    private static boolean neutralAction(String actionId) {
        return "snapshot".equals(actionId) || "ui_snapshot".equals(actionId)
                || "ping".equals(actionId);
    }
}
