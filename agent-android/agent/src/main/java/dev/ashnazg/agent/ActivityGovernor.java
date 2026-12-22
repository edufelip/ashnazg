package dev.ashnazg.agent;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.function.LongSupplier;
import java.util.regex.Pattern;

/**
 * Optional guest-side activity policy for an owned HWC adapter.
 *
 * <p>The agent deliberately starts with this policy disabled.  A caller must
 * construct the policy with {@code enabled == true} after the guest capability
 * audit has proved the HWC adapter and its acknowledgement path.  The policy
 * never treats a missing or malformed acknowledgement as success.</p>
 *
 * <p>This class has no Android or shell dependency.  The small bounded lease
 * table mirrors the service policy constants because the Android agent module
 * is built independently from the display-governor service.</p>
 */
public final class ActivityGovernor {
    public static final int IDLE_CONFIG = 0;
    public static final int ACTIVE_CONFIG = 1;

    private static final long SECOND = 1_000_000_000L;
    private static final long LEASE_TTL_NANOS = 30L * SECOND;
    private static final long QUIET_GRACE_NANOS = 2L * SECOND;
    private static final int MAX_ACTIVE_LEASES = 16;
    private static final Pattern CANONICAL_UUID = Pattern.compile(
            "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}");

    /** The only display operation the guest policy is allowed to request. */
    public interface Display {
        ModeAcknowledgement requestConfig(int config);
    }

    /** Explicit result from the HWC policy adapter; null is never an ack. */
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

    private final LongSupplier clock;
    private final Display display;
    private final LeaseTable leases;
    private final boolean enabled;
    private boolean available;
    private int selectedConfig = IDLE_CONFIG;
    private long lastAcknowledgedSequence;
    private String failureReason;

    /** Creates a safe no-op governor.  Opt-in requires the three-argument form. */
    public ActivityGovernor(LongSupplier clock, Display display) {
        this(clock, display, false);
    }

    /** Creates a governor only when the caller has explicitly enabled it. */
    public ActivityGovernor(LongSupplier clock, Display display, boolean enabled) {
        this.clock = Objects.requireNonNull(clock, "clock");
        this.display = display;
        this.enabled = enabled;
        this.available = enabled && display != null;
        this.leases = new LeaseTable(clock);
        if (enabled && display == null) {
            failureReason = "display adapter is unavailable";
        }
    }

    /**
     * Starts or renews an authenticated action.  This overload is for the
     * trusted guest control adapter; untrusted callers must use the overload
     * carrying an explicit authentication result.
     */
    public synchronized boolean actionStarted(String actionId) {
        return actionStarted(actionId, true);
    }

    /** Starts or renews an action only when the control adapter authenticated it. */
    public synchronized boolean actionStarted(String actionId, boolean authenticated) {
        if (!enabled || !available || !authenticated || !isActionId(actionId)) {
            return false;
        }
        if (isNeutralAction(actionId)) {
            return false;
        }

        boolean wasIdle = leases.isEmpty();
        LeaseTable.StartResult result = leases.start(actionId, clock.getAsLong());
        if (result == LeaseTable.StartResult.CAPACITY
                || result == LeaseTable.StartResult.EXPIRED
                || result == LeaseTable.StartResult.UNKNOWN_RENEWAL) {
            return false;
        }
        if (result == LeaseTable.StartResult.EXISTING) {
            return false;
        }
        if (!wasIdle || selectedConfig == ACTIVE_CONFIG) {
            return false;
        }
        if (!requestConfig(ACTIVE_CONFIG)) {
            // A failed mode transition must not leave a lease that suggests
            // the guest is active.  The UI action itself remains unaffected.
            leases.clear();
            return false;
        }
        return true;
    }

    /** Releases only the matching action after its settle barrier. */
    public synchronized boolean actionSettled(String actionId) {
        if (!enabled || !available || !isActionId(actionId) || isNeutralAction(actionId)) {
            return false;
        }
        return leases.release(actionId, clock.getAsLong());
    }

    /** Failure release is intentionally the same bounded operation as settle. */
    public synchronized boolean actionFailed(String actionId) {
        return actionSettled(actionId);
    }

    /** Applies an already-due quiet or expiry transition; never starts a timer. */
    public synchronized boolean tick() {
        if (!enabled || !available) {
            return false;
        }
        long now = clock.getAsLong();
        leases.purgeExpired(now);
        if (!leases.isEmpty() || !leases.quietDeadlineReached(now)) {
            return false;
        }
        if (selectedConfig == IDLE_CONFIG) {
            return false;
        }
        if (!requestConfig(IDLE_CONFIG)) {
            leases.clear();
            return false;
        }
        leases.clearQuietDeadline();
        return true;
    }

    public synchronized int activeCount() {
        if (!enabled) {
            return 0;
        }
        leases.purgeExpired(clock.getAsLong());
        return leases.size();
    }

    public synchronized int selectedConfig() {
        return selectedConfig;
    }

    /** False for the default-off instance and permanently false after an ack failure. */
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
        leases.clear();
    }

    private static boolean isActionId(String actionId) {
        return actionId != null && CANONICAL_UUID.matcher(actionId).matches();
    }

    private static boolean isNeutralAction(String actionId) {
        return "snapshot".equals(actionId) || "ui_snapshot".equals(actionId)
                || "ping".equals(actionId);
    }

    private static boolean deadlineReached(long now, long deadline) {
        return now - deadline >= 0;
    }

    private static final class LeaseTable {
        private enum StartResult { ACQUIRED, EXISTING, EXPIRED, UNKNOWN_RENEWAL, CAPACITY }

        private static final class Lease {
            private long expiresAt;
            private long sequence;

            private Lease(long expiresAt) {
                this.expiresAt = expiresAt;
            }
        }

        private final Map<String, Lease> values = new HashMap<>();
        private final Set<String> expiredTokens = new HashSet<>();
        private long quietDeadline;

        private LeaseTable(LongSupplier clock) {
            quietDeadline = clock.getAsLong() + QUIET_GRACE_NANOS;
        }

        private StartResult start(String actionId, long now) {
            purgeExpired(now);
            if (expiredTokens.contains(actionId)) return StartResult.EXPIRED;
            Lease lease = values.get(actionId);
            if (lease != null) {
                if (deadlineReached(now, lease.expiresAt)) {
                    values.remove(actionId);
                    if (values.isEmpty()) quietDeadline = lease.expiresAt + QUIET_GRACE_NANOS;
                    return StartResult.EXPIRED;
                }
                if (lease.sequence == Long.MAX_VALUE) return StartResult.UNKNOWN_RENEWAL;
                lease.sequence++;
                lease.expiresAt = now + LEASE_TTL_NANOS;
                quietDeadline = Long.MAX_VALUE;
                return StartResult.EXISTING;
            }
            if (values.size() >= MAX_ACTIVE_LEASES) return StartResult.CAPACITY;
            values.put(actionId, new Lease(now + LEASE_TTL_NANOS));
            quietDeadline = Long.MAX_VALUE;
            return StartResult.ACQUIRED;
        }

        private boolean release(String actionId, long now) {
            purgeExpired(now);
            if (values.remove(actionId) == null) return false;
            if (values.isEmpty()) quietDeadline = now + QUIET_GRACE_NANOS;
            return true;
        }

        private void purgeExpired(long now) {
            if (values.isEmpty()) return;
            Iterator<Map.Entry<String, Lease>> iterator = values.entrySet().iterator();
            long latestExpiredAt = 0;
            boolean expired = false;
            while (iterator.hasNext()) {
                Map.Entry<String, Lease> entry = iterator.next();
                Lease lease = entry.getValue();
                if (deadlineReached(now, lease.expiresAt)) {
                    if (!expired || lease.expiresAt - latestExpiredAt > 0) {
                        latestExpiredAt = lease.expiresAt;
                    }
                    rememberExpired(entry.getKey());
                    expired = true;
                    iterator.remove();
                }
            }
            if (expired && values.isEmpty()) quietDeadline = latestExpiredAt + QUIET_GRACE_NANOS;
        }

        private boolean quietDeadlineReached(long now) {
            return deadlineReached(now, quietDeadline);
        }

        private boolean isEmpty() {
            return values.isEmpty();
        }

        private int size() {
            return values.size();
        }

        private void clearQuietDeadline() {
            quietDeadline = Long.MAX_VALUE;
        }

        private void clear() {
            values.clear();
            expiredTokens.clear();
            quietDeadline = Long.MAX_VALUE;
        }

        private void rememberExpired(String actionId) {
            // Keep stale-token rejection bounded by the active lease cap.
            if (expiredTokens.size() == MAX_ACTIVE_LEASES) {
                Iterator<String> tokens = expiredTokens.iterator();
                if (tokens.hasNext()) {
                    tokens.next();
                    tokens.remove();
                }
            }
            expiredTokens.add(actionId);
        }
    }
}
