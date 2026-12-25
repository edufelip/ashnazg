package dev.ashnazg.agent;

import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Remembers since when each node has shown its current bounds, as read from the accessibility tree.
 * A tap may count that time toward the required exposure, so it does not observe it a second time.
 * Any doubt drops the credit; the caller then observes the full interval itself.
 *
 * Only a sample that cleared the accessibility cache first may add credit. A cached read can return
 * where a node used to be, so it says nothing about where the node was when the read happened.
 */
final class ExposureLedger {
    /** Samples this close together count as continuous observation, like the navigation sampler. */
    static final long CONTINUOUS_SAMPLE_MS = 100;

    /** Everything on screen that must be identical for two samples to describe the same situation. */
    static final class Scene {
        final int windowId;
        final long windowGeneration;
        final List<Window> windows;
        Scene(int windowId, long windowGeneration, List<Window> windows) {
            this.windowId = windowId;
            this.windowGeneration = windowGeneration;
            this.windows = List.copyOf(windows);
        }
        boolean sameAs(Scene other) {
            return other != null && windowId >= 0 && windowId == other.windowId
                    && windowGeneration == other.windowGeneration
                    && !windows.isEmpty() && windows.equals(other.windows);
        }
    }

    /** One window of any type, read from the window list rather than inferred from events. */
    static final class Window {
        final int id, type, layer;
        final boolean active, focused;
        final WindowGeometryStability.Bounds bounds;
        Window(int id, int type, int layer, boolean active, boolean focused, WindowGeometryStability.Bounds bounds) {
            this.id = id; this.type = type; this.layer = layer;
            this.active = active; this.focused = focused; this.bounds = bounds;
        }
        @Override public boolean equals(Object value) {
            if (!(value instanceof Window)) return false;
            Window other = (Window) value;
            return id == other.id && type == other.type && layer == other.layer
                    && active == other.active && focused == other.focused && bounds.equals(other.bounds);
        }
        @Override public int hashCode() { return ((id * 31 + type) * 31 + layer) * 31 + bounds.hashCode(); }
    }

    static final class Node {
        final int source;
        final WindowGeometryStability.Bounds bounds;
        private long since;
        /** source identifies the underlying view, so a replacement at the same path earns no credit. */
        Node(int source, WindowGeometryStability.Bounds bounds) { this.source = source; this.bounds = bounds; }
        private boolean sameAs(Node other) {
            return other != null && source == other.source && !bounds.isEmpty() && bounds.equals(other.bounds);
        }
    }

    private Scene scene;
    private long eventGeneration, sampledAtMs;
    private Map<String, Node> nodes = Collections.emptyMap();

    /**
     * Adds one sample whose nodes were read after clearing the accessibility cache.
     * eventGeneration must be read before the sample starts, so an event during it breaks a later gap.
     */
    void recordFresh(Scene sampled, long eventGeneration, long startedMs, long finishedMs, Map<String, Node> sampledNodes) {
        boolean connected = connected(sampled, eventGeneration, startedMs);
        for (Map.Entry<String, Node> entry : sampledNodes.entrySet()) {
            Node node = entry.getValue();
            Node prior = connected ? nodes.get(entry.getKey()) : null;
            node.since = node.sameAs(prior) ? prior.since : finishedMs;
        }
        scene = sampled;
        this.eventGeneration = eventGeneration;
        sampledAtMs = startedMs;
        nodes = sampledNodes;
    }

    /**
     * Applies nodes that may come from the accessibility cache. They can only remove credit: a node
     * that moved, was replaced or is missing loses it, and a matching node gains nothing.
     */
    void retainMatching(Map<String, Node> possiblyCached) {
        Map<String, Node> retained = new HashMap<>();
        for (Map.Entry<String, Node> entry : nodes.entrySet())
            if (entry.getValue().sameAs(possiblyCached.get(entry.getKey()))) retained.put(entry.getKey(), entry.getValue());
        nodes = retained;
    }

    /** How long this node is known to have shown these bounds before a sample that started at startedMs. */
    long exposedMs(Scene sampled, long eventGeneration, long startedMs, String path, Node node) {
        if (!connected(sampled, eventGeneration, startedMs)) return 0;
        Node prior = nodes.get(path);
        return node.sameAs(prior) ? Math.max(0, startedMs - prior.since) : 0;
    }

    void clear() {
        scene = null;
        nodes = Collections.emptyMap();
    }

    private boolean connected(Scene sampled, long eventGeneration, long startedMs) {
        long gap = startedMs - sampledAtMs;
        // Between distant samples, any accessibility event at all means something may have moved unseen.
        return sampled != null && sampled.sameAs(scene) && gap >= 0
                && (gap <= CONTINUOUS_SAMPLE_MS || eventGeneration == this.eventGeneration);
    }
}
