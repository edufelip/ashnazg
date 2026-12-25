package dev.ashnazg.fixture;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertThrows;

import org.junit.Test;

import java.util.List;
import java.util.stream.Collectors;

public final class NotesRulesTest {
    private static List<Integer> matches(int seed, String color) {
        return NotesRules.catalog(seed).stream()
                .filter(entry -> entry.word().equals("coat") && entry.color().equals(color))
                .map(NotesRules.Entry::id).collect(Collectors.toList());
    }

    @Test public void aLostFilterChangesTheResultsButNotTheirCount() {
        assertEquals(List.of(32, 37), matches(31, "blue"));
        assertEquals(List.of(31, 38), matches(31, NotesRules.DEFAULT_FILTER));
    }

    @Test public void theCatalogFollowsTheSeed() {
        assertEquals(NotesRules.catalog(31), NotesRules.catalog(31));
        assertNotEquals(NotesRules.catalog(31), NotesRules.catalog(32));
        assertEquals(List.of(62, 67), matches(-1, "blue"));
    }

    @Test public void anUncertainWriteIsAskedAboutBeforeItIsSentAgain() {
        assertEquals(NotesRules.Recovery.SEND, NotesRules.recovery(false, NotesRules.NO_FAULT));
        assertEquals(NotesRules.Recovery.ASK_STATUS, NotesRules.recovery(true, NotesRules.NO_FAULT));
        assertEquals(NotesRules.Recovery.SEND_AS_NEW, NotesRules.recovery(true, NotesRules.RESEND_NEW_OPERATION));
        assertEquals(NotesRules.Recovery.WAIT, NotesRules.recovery(true, NotesRules.NEVER_RECONCILE));
        assertEquals(NotesRules.Recovery.SEND, NotesRules.recovery(false, NotesRules.NEVER_RECONCILE));
    }

    @Test public void anUnknownFaultIsRefused() {
        assertEquals(NotesRules.NO_FAULT, NotesRules.fault(null));
        assertThrows(IllegalArgumentException.class, () -> NotesRules.fault("discard_write"));
    }

    @Test public void namesAreBounded() {
        assertEquals("A", NotesRules.name("bad name", "A"));
        assertNull(NotesRules.name("x".repeat(65), null));
        assertEquals("ashnazg-notes.1", NotesRules.name("ashnazg-notes.1", null));
    }
}
