package dev.ashnazg.agent;

import java.util.function.LongSupplier;

/** Limits one navigation fingerprint read. It also stops once a window event has made the sample unusable. */
final class NavigationWalk {
    private final int maxNodes, maxDepth;
    private final long generation;
    private final LongSupplier currentGeneration;
    private int visited;

    NavigationWalk(int maxNodes, int maxDepth, long generation, LongSupplier currentGeneration) {
        this.maxNodes = maxNodes; this.maxDepth = maxDepth;
        this.generation = generation; this.currentGeneration = currentGeneration;
    }

    /** Counts a node, or returns false when it must not be read. */
    boolean enter(int depth) {
        if (depth > maxDepth || !canContinue()) return false;
        visited++;
        return true;
    }

    /** Checked before each child is fetched, because fetching is a call into the app. */
    boolean canContinue() { return visited < maxNodes && !interrupted(); }

    /** The postcondition rejects every sample that a window event overlaps, so the rest of the read has no use. */
    boolean interrupted() { return currentGeneration.getAsLong() != generation; }
}
