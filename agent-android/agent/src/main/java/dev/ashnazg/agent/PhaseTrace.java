package dev.ashnazg.agent;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.List;
import java.util.function.LongSupplier;

/** Bounded, monotonic phase timing intended for opt-in diagnostics only. */
final class PhaseTrace {
    static final int MAX_PHASES = 32;

    interface Scope extends AutoCloseable {
        @Override void close();
    }

    static final class Phase {
        final String name;
        final long startMs;
        final long durationMs;

        Phase(String name, long startMs, long durationMs) {
            this.name = name;
            this.startMs = startMs;
            this.durationMs = durationMs;
        }

        @Override public boolean equals(Object value) {
            return value instanceof Phase other && name.equals(other.name) && durationMs == other.durationMs;
        }

        @Override public int hashCode() {
            return 31 * name.hashCode() + Long.hashCode(durationMs);
        }
    }

    private final LongSupplier clockNs;
    private final List<Phase> phases = new ArrayList<>();

    PhaseTrace(LongSupplier clockNs) {
        if (clockNs == null) throw new IllegalArgumentException("clock is required");
        this.clockNs = clockNs;
    }

    Scope begin(String name) {
        if (name == null || name.isEmpty() || phases.size() >= MAX_PHASES) return () -> {};
        long start = clockNs.getAsLong();
        return new Scope() {
            private boolean closed;

            @Override public void close() {
                if (closed) return;
                closed = true;
                if (phases.size() >= MAX_PHASES) return;
                long elapsed = Math.max(0L, clockNs.getAsLong() - start) / 1_000_000L;
                phases.add(new Phase(name, 0, elapsed));
            }
        };
    }

    List<Phase> phases() {
        return List.copyOf(phases);
    }

    JSONObject toJson() throws JSONException {
        JSONArray values = new JSONArray();
        for (Phase phase : phases) {
            JSONObject value = new JSONObject();
            value.put("name", phase.name);
            value.put("durationMs", phase.durationMs);
            values.put(value);
        }
        JSONObject result = new JSONObject();
        result.put("phases", values);
        return result;
    }
}
