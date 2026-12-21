package dev.ashnazg.agent;

/** What is known about one mutating dispatch at the guest boundary. */
enum DispatchOutcome {
    NOT_ATTEMPTED,
    ACCEPTED,
    REJECTED,
    UNKNOWN;

    static DispatchOutcome beforeDispatch() { return NOT_ATTEMPTED; }

    static DispatchOutcome fromInjection(boolean accepted) {
        return accepted ? ACCEPTED : REJECTED;
    }

    static DispatchOutcome combine(DispatchOutcome first, DispatchOutcome second) {
        if (first == null || second == null) return UNKNOWN;
        if (first == UNKNOWN || second == UNKNOWN) return UNKNOWN;
        if (first == NOT_ATTEMPTED) return second;
        if (second == NOT_ATTEMPTED) return first;
        if (first == second) return first;
        return UNKNOWN;
    }

    String wireName() { return name().toLowerCase(java.util.Locale.ROOT); }
}
