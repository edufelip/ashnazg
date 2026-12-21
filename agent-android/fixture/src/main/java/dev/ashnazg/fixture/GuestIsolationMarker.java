package dev.ashnazg.fixture;

/** Fixed, value-free classifications for the disposable guest-isolation probe. */
final class GuestIsolationMarker {
    enum State { EMPTY, OWN, FOREIGN, INCOMPLETE }

    static final String EMPTY_SUMMARY = "empty";
    static final String MATCH_SUMMARY = "all_match";
    static final String FOREIGN_SUMMARY = "foreign";
    static final String INCOMPLETE_SUMMARY = "incomplete";

    private GuestIsolationMarker() { }

    static boolean validEpoch(String epoch) {
        if (epoch == null || epoch.length() != 32) return false;
        for (int i = 0; i < epoch.length(); i++) {
            char c = epoch.charAt(i);
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
        }
        return true;
    }

    static String summary(boolean validEpoch, State... states) {
        if (!validEpoch || states == null || states.length != 5) return INCOMPLETE_SUMMARY;
        boolean anyOwn = false;
        boolean anyForeign = false;
        boolean anyIncomplete = false;
        boolean allEmpty = true;
        boolean allOwn = true;
        for (State state : states) {
            if (state == null || state == State.INCOMPLETE) anyIncomplete = true;
            if (state == State.OWN) anyOwn = true;
            if (state == State.FOREIGN) anyForeign = true;
            if (state != State.EMPTY) allEmpty = false;
            if (state != State.OWN) allOwn = false;
        }
        if (anyIncomplete) return INCOMPLETE_SUMMARY;
        if (anyForeign) return FOREIGN_SUMMARY;
        if (allEmpty) return EMPTY_SUMMARY;
        if (allOwn && anyOwn) return MATCH_SUMMARY;
        return INCOMPLETE_SUMMARY;
    }
}
