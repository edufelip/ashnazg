package dev.ashnazg.fixture;

import android.net.LocalSocket;
import android.net.LocalSocketAddress;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

/**
 * Sends the outbox to a test service over an abstract socket that the host reverse-forwards.
 * The fixture therefore needs no network permission. Each request uses its own connection.
 */
final class NotesSync {
    private static final long RETRY_MS = 500;
    private static final int TIMEOUT_MS = 5000;
    private static final int MAX_REPLY = 64 * 1024;

    private final NotesStore store;
    private final String service;
    private final String actor;
    private final String fault;
    private final Runnable changed;
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private ScheduledFuture<?> steps;
    private boolean pulled;

    NotesSync(NotesStore store, String service, String actor, String fault, Runnable changed) {
        this.store = store;
        this.service = service;
        this.actor = actor;
        this.fault = fault;
        this.changed = changed;
    }

    void start() {
        steps = worker.scheduleWithFixedDelay(this::step, 0, RETRY_MS, TimeUnit.MILLISECONDS);
    }

    void sendSoon() {
        worker.execute(this::step);
    }

    void stop() {
        if (steps != null) steps.cancel(false);
        steps = null;
    }

    /** A step can still be waiting for its reply, so the worker closes the store after its last step. */
    void close() {
        worker.execute(store::close);
        worker.shutdown();
    }

    private void step() {
        boolean update = false;
        try {
            if (!pulled) {
                JSONArray notes = request(new JSONObject().put("op", "list").put("actor", actor)).getJSONArray("notes");
                for (int i = 0; i < notes.length(); i++) {
                    JSONObject note = notes.getJSONObject(i);
                    store.merge(note.getInt("note"), note.getString("body"));
                }
                pulled = true;
                update = true;
            }
            for (NotesStore.Outgoing item : store.outbox()) update |= send(item);
        } catch (IOException | JSONException unavailable) {
            // Offline or cut off. The outbox keeps the edit and the next step decides what is safe.
        }
        if (update) changed.run();
    }

    private boolean send(NotesStore.Outgoing item) throws IOException, JSONException {
        String operation = item.operation();
        switch (NotesRules.recovery(item.uncertain(), fault)) {
            case WAIT: return false;
            case SEND_AS_NEW: operation = store.renameOperation(operation); break;
            case ASK_STATUS:
                JSONObject known = request(new JSONObject().put("op", "status").put("operation", operation));
                if ("committed".equals(known.getString("status"))) {
                    store.acknowledge(operation);
                    return true;
                }
                break;
            default: break;
        }
        try (LocalSocket socket = connect()) {
            store.markUncertain(operation);
            JSONObject reply = exchange(socket, new JSONObject().put("op", "put").put("operation", operation)
                    .put("actor", item.actor()).put("note", item.note()).put("body", item.body()));
            if (!"committed".equals(reply.getString("status")) || !operation.equals(reply.getString("operation"))) {
                throw new IOException("the write was not acknowledged");
            }
        }
        store.acknowledge(operation);
        return true;
    }

    private JSONObject request(JSONObject body) throws IOException, JSONException {
        try (LocalSocket socket = connect()) {
            return exchange(socket, body);
        }
    }

    private LocalSocket connect() throws IOException {
        LocalSocket socket = new LocalSocket();
        try {
            socket.connect(new LocalSocketAddress(service, LocalSocketAddress.Namespace.ABSTRACT));
            socket.setSoTimeout(TIMEOUT_MS);
            return socket;
        } catch (IOException exception) {
            socket.close();
            throw exception;
        }
    }

    private static JSONObject exchange(LocalSocket socket, JSONObject body) throws IOException, JSONException {
        socket.getOutputStream().write((body + "\n").getBytes(StandardCharsets.UTF_8));
        socket.getOutputStream().flush();
        InputStream input = socket.getInputStream();
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        for (int next = input.read(); next != '\n'; next = input.read()) {
            if (next < 0) throw new IOException("the service closed the connection without a reply");
            if (line.size() >= MAX_REPLY) throw new IOException("the reply is too large");
            line.write(next);
        }
        return new JSONObject(line.toString(StandardCharsets.UTF_8));
    }
}
