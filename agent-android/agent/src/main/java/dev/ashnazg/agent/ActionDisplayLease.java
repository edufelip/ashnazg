package dev.ashnazg.agent;

import java.util.UUID;

/** The guest owns this identifier. No client input can renew another action's lease. */
final class ActionDisplayLease implements AutoCloseable {
    private final ActivityGovernor governor;
    private String id;

    ActionDisplayLease(ActivityGovernor governor) {
        this.governor = governor;
    }

    void observe(DispatchOutcome outcome) {
        if (governor == null || outcome != DispatchOutcome.ACCEPTED || !governor.isAvailable()) return;
        if (id == null) id = UUID.randomUUID().toString();
        // The return value indicates a mode transition. A renewal can keep the same mode.
        governor.actionStarted(id);
    }

    void settled() {
        if (id != null) {
            governor.actionSettled(id);
            id = null;
        }
    }

    @Override public void close() {
        if (id != null) {
            governor.actionFailed(id);
            id = null;
        }
    }
}
