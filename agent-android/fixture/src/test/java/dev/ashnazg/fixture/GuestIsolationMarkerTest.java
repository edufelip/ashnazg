package dev.ashnazg.fixture;

import static dev.ashnazg.fixture.GuestIsolationMarker.State.*;
import static dev.ashnazg.fixture.GuestIsolationMarker.summary;
import static dev.ashnazg.fixture.GuestIsolationMarker.validEpoch;
import static org.junit.Assert.*;

import org.junit.Test;

public class GuestIsolationMarkerTest {
    @Test public void onlyLowercaseFixedWidthEpochIsAccepted() {
        String valid = "0123456789abcdef0123456789abcdef";
        assertTrue(validEpoch(valid));
        assertFalse(validEpoch(null));
        assertFalse(validEpoch(valid.substring(1)));
        assertFalse(validEpoch(valid + "0"));
        assertFalse(validEpoch(valid.replace('b', 'B')));
        assertFalse(validEpoch(valid.replace('b', 'x')));
    }

    @Test public void allFiveChannelsAreRequired() {
        assertEquals("empty", summary(true, EMPTY, EMPTY, EMPTY, EMPTY, EMPTY));
        assertEquals("all_match", summary(true, OWN, OWN, OWN, OWN, OWN));
        assertEquals("incomplete", summary(true, OWN, OWN, OWN, OWN));
        assertEquals("incomplete", summary(false, OWN, OWN, OWN, OWN, OWN));
        assertEquals("incomplete", summary(true, OWN, OWN, OWN, OWN, null));
        assertEquals("incomplete", summary(true, EMPTY, EMPTY, EMPTY, EMPTY, OWN));
    }

    @Test public void aSingleForeignOrMissingValuePreventsASuccess() {
        for (int i = 0; i < 5; i++) {
            GuestIsolationMarker.State[] values = {OWN, OWN, OWN, OWN, OWN};
            values[i] = FOREIGN;
            assertEquals("foreign", summary(true, values));
            values[i] = EMPTY;
            assertEquals("incomplete", summary(true, values));
            values[i] = INCOMPLETE;
            values[(i + 1) % 5] = FOREIGN;
            assertEquals("incomplete", summary(true, values));
        }
    }
}
