package dev.ashnazg.agent;

import android.app.Instrumentation;
import android.app.UiAutomation;
import android.os.Build;
import android.util.Log;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.io.BufferedInputStream;
import java.io.Closeable;
import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

final class RpcServer implements Closeable {
    private static final String TAG = "AshnazgAgent";
    private static final int MAX_MESSAGE = 8 * 1024 * 1024;
    private static final int IDLE_TIMEOUT_MS = 120000;
    private static final int FRAME_TIMEOUT_SECONDS = 30;
    private static final long SHUTDOWN_TIMEOUT_MS = 2000;
    private final String token;
    private final UiController ui;
    private final ServerSocket listener;
    private final AtomicBoolean closed = new AtomicBoolean();
    private final RpcShutdownGate shutdown = new RpcShutdownGate();
    private final ExecutorService clients = new ThreadPoolExecutor(4, 4, 0L, TimeUnit.MILLISECONDS, new ArrayBlockingQueue<>(4));
    private final ScheduledExecutorService deadlines = Executors.newSingleThreadScheduledExecutor(r -> { Thread t = new Thread(r, "ashnazg-rpc-deadlines"); t.setDaemon(true); return t; });
    private final Set<Socket> activeSockets = ConcurrentHashMap.newKeySet();

    RpcServer(String token, UiAutomation automation, Instrumentation instrumentation) throws IOException {
        this.token = token;
        this.ui = new UiController(automation, instrumentation, token);
        listener = new ServerSocket(7777, 4, InetAddress.getByName("127.0.0.1"));
    }

    void run() throws IOException {
        while (!closed.get()) {
            try {
                Socket socket = listener.accept();
                socket.setSoTimeout(IDLE_TIMEOUT_MS);
                if (shutdown.isStopping()) {
                    try { socket.close(); } catch (IOException ignored) { }
                    continue;
                }
                activeSockets.add(socket);
                try { clients.execute(() -> serve(socket)); }
                catch (RejectedExecutionException e) { activeSockets.remove(socket); try { socket.close(); } catch (IOException ignored) { } }
            } catch (IOException e) { if (!closed.get()) Log.w(TAG, "RPC connection ended: " + e.getMessage()); }
        }
    }

    private void serve(Socket socket) {
        try (Socket connection = socket; BufferedInputStream input = new BufferedInputStream(connection.getInputStream())) {
            while (!closed.get() && !shutdown.isStopping()) {
                AtomicReference<ScheduledFuture<?>> frameDeadline = new AtomicReference<>();
                String line;
                try {
                    line = RpcFrameReader.readLine(input, MAX_MESSAGE, () -> frameDeadline.set(deadlines.schedule(() -> {
                        try { connection.close(); } catch (IOException ignored) { }
                    }, FRAME_TIMEOUT_SECONDS, TimeUnit.SECONDS)));
                } finally {
                    ScheduledFuture<?> deadline = frameDeadline.get();
                    if (deadline != null) deadline.cancel(false);
                }
                if (line == null) break;
                long b0 = Bench.now();
                JSONObject response = dispatch(line);
                boolean timed = !line.contains("\"bench");
                if (timed) Bench.add("dispatch", b0);
                if (response != null) {
                    b0 = Bench.now();
                    String spliced = Bench.splice ? splice(response) : null;
                    byte[] bytes = spliced != null ? spliced.getBytes(StandardCharsets.ISO_8859_1) : (response.toString() + "\n").getBytes(StandardCharsets.UTF_8);
                    if (bytes.length > MAX_MESSAGE) bytes = (error(response.opt("id"), -32000, "response exceeds 8 MiB").toString() + "\n").getBytes(StandardCharsets.UTF_8);
                    if (timed) Bench.add("json", b0); b0 = Bench.now();
                    connection.getOutputStream().write(bytes);
                    connection.getOutputStream().flush();
                    if (timed) Bench.add("write", b0);
                }
            }
        } catch (IOException e) { if (!closed.get()) Log.w(TAG, "RPC connection ended: " + e.getMessage()); }
        finally { activeSockets.remove(socket); }
    }

    /** Prototype: base64 needs no JSON escaping, so splice it into the serialized rest. */
    private static String splice(JSONObject response) {
        JSONObject result = response.optJSONObject("result");
        String data = result == null ? null : result.optString("data", null);
        if (data == null) return null;
        try {
            result.put("data", "");
            String shell = response.toString(), key = "\"data\":\"";
            int at = shell.indexOf(key) + key.length();
            return new StringBuilder(shell.length() + data.length() + 1).append(shell, 0, at).append(data).append(shell, at, shell.length()).append('\n').toString();
        } catch (JSONException e) { return null; }
    }

    JSONObject dispatch(String raw) {
        Object id = JSONObject.NULL;
        boolean hasId = false;
        try {
            JSONObject request = new JSONObject(raw);
            id = request.opt("id");
            hasId = request.has("id");
            if (hasId && !validId(id)) return error(JSONObject.NULL, -32600, "invalid request id");
            if (!(request.opt("jsonrpc") instanceof String) || !"2.0".equals(request.optString("jsonrpc"))) return hasId ? error(id, -32600, "invalid JSON-RPC request") : null;
            if (!(request.opt("token") instanceof String) || !token.equals(request.optString("token"))) return hasId ? error(id, -32001, "unauthenticated") : null;
            if (!(request.opt("method") instanceof String) || request.optString("method").isEmpty()) return hasId ? error(id, -32600, "method is required") : null;
            String method = request.optString("method");
            DispatchProgress progress = ("ui_act".equals(method) || "scoped_ui_act".equals(method)
                    || "scoped_explore_tap".equals(method))
                    ? new DispatchProgress() : null;
            Object rawParams = request.opt("params");
            if (request.has("params") && !(rawParams instanceof JSONObject)) return hasId ? error(id, -32602, "params must be an object", failureData(progress)) : null;
            JSONObject params = rawParams instanceof JSONObject ? (JSONObject) rawParams : new JSONObject();
            if (!shutdown.enter()) return hasId ? error(id, -32000, "RPC server is shutting down", failureData(progress)) : null;
            try {
                try {
                    JSONObject result;
                    synchronized (ui) {
                        if (shutdown.isStopping())
                            return hasId ? error(id, -32000, "RPC server is shutting down", failureData(progress)) : null;
                        if (invalidatesExploration(method))
                            ui.invalidateExploration();
                        result = invoke(method, params, progress);
                    }
                    return hasId ? success(id, result) : null;
                } catch (UnknownMethod e) { return hasId ? error(id, -32601, e.getMessage()) : null; }
                catch (BadParams e) { return hasId ? error(id, -32602, e.getMessage(), failureData(progress)) : null; }
                catch (IllegalArgumentException | SelectorResolver.SelectorException e) { return hasId ? error(id, -32602, e.getMessage(), failureData(progress)) : null; }
                catch (Exception e) {
                    if (method.startsWith("scope"))
                        return hasId ? error(id, -32000, "scoped operation failed", failureData(progress)) : null;
                    Log.e(TAG, "RPC operation failed: " + method, e);
                    return hasId ? error(id, -32000, safeMessage(e), failureData(progress)) : null;
                }
            } finally {
                shutdown.leave();
            }
        } catch (JSONException e) { return error(id, -32700, "parse error"); }
    }

    private JSONObject invoke(String method, JSONObject params, DispatchProgress progress) throws Exception {
        switch (method) {
            case "ping": return new JSONObject().put("version", "0.1.0").put("apiLevel", Build.VERSION.SDK_INT);
            case "bench": {
                JSONObject d = Bench.drain(); Bench.flags = params.optInt("flags", Bench.flags); Bench.strategy = params.optInt("strategy", Bench.strategy);
                Bench.enc = params.optString("enc", Bench.enc); Bench.cropFirst = params.optBoolean("cropFirst", Bench.cropFirst);
                Bench.splice = params.optBoolean("splice", Bench.splice); return d;
            }
            case "bench_tags": {
                org.json.JSONArray lines = params.getJSONArray("lines"), different = new org.json.JSONArray();
                for (int i = 0; i < lines.length(); i++) {
                    String text = lines.getString(i), a = LogLine.tag(text), b = FastLogLine.tag(text);
                    if (!java.util.Objects.equals(a, b)) different.put(new JSONObject().put("line", text).put("base", a == null ? JSONObject.NULL : a).put("fix", b == null ? JSONObject.NULL : b));
                }
                return new JSONObject().put("checked", lines.length()).put("different", different);
            }
            case "bench_nav": return new JSONObject().put("nav", Bench.drainNav());
            case "bench_dump": return ui.benchDump(params.optBoolean("clear", true));
            case "bench_clear": ui.benchClear(); return new JSONObject();
            case "scope_foreground": return ui.scopeForeground(params);
            case "scoped_ui_snapshot": return ui.scopedSnapshot(params);
            case "scoped_ui_act": return ui.scopedAct(params, progress);
            case "scoped_explore_snapshot": return ui.scopedExploreSnapshot(params);
            case "scoped_explore_tap": return ui.scopedExploreTap(params, progress);
            case "ui_snapshot": return ui.snapshot(params);
            case "ui_act": return ui.act(params, progress);
            case "ui_screenshot": return ui.screenshot(params);
            case "ui_wait": return ui.waitFor(params);
            case "app_logs": return ui.logs(params);
            default: throw new UnknownMethod("unknown method: " + method);
        }
    }
    static boolean invalidatesExploration(String method) {
        return !"scoped_explore_snapshot".equals(method)
                && !"scoped_explore_tap".equals(method)
                && !"scope_foreground".equals(method);
    }
    private JSONObject success(Object id, JSONObject result) throws JSONException { return new JSONObject().put("jsonrpc", "2.0").put("id", id).put("result", result); }
    private JSONObject error(Object id, int code, String message) { return error(id, code, message, null); }
    private JSONObject error(Object id, int code, String message, JSONObject data) {
        try {
            JSONObject error = new JSONObject().put("code", code).put("message", message);
            if (data != null) error.put("data", data);
            return new JSONObject().put("jsonrpc", "2.0").put("id", id).put("error", error);
        }
        catch (JSONException ignored) { return new JSONObject(); }
    }
    private String safeMessage(Exception e) { String m = e.getMessage(); return m == null ? "operation failed" : m; }
    private boolean validId(Object id) {
        if (id == JSONObject.NULL || id instanceof String) return true;
        if (id instanceof Integer || id instanceof Long) return true;
        if (id instanceof Double) { double n = (Double) id; return Double.isFinite(n) && n == Math.rint(n); }
        return false;
    }
    @Override public void close() {
        if (!shutdown.begin()) return;
        closed.set(true);
        // Stop accepting before touching client sockets, executors, or UI state.
        try { listener.close(); } catch (IOException ignored) { }
        closeActiveSockets();
        clients.shutdownNow();
        // An accept already in flight can add a socket between the first pass
        // and shutdownNow(). Close once more so a drained queued task cannot
        // leave its socket behind after the owner has stopped.
        closeActiveSockets();
        deadlines.shutdownNow();

        long deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(SHUTDOWN_TIMEOUT_MS);
        boolean clientsStopped = awaitTermination(clients, deadline);
        boolean deadlinesStopped = awaitTermination(deadlines, deadline);
        long remaining = deadline - System.nanoTime();
        boolean dispatchesIdle = remaining > 0
                && shutdown.awaitIdle(remaining, TimeUnit.NANOSECONDS);
        if (clientsStopped && deadlinesStopped && dispatchesIdle) {
            // No client can own the UiController monitor once the executor and
            // admission gate are both idle. Never clean it concurrently with a
            // blocked action; that would turn teardown into another wait.
            ui.close();
        } else {
            Log.w(TAG, "RPC shutdown timed out before UI cleanup could be proven safe");
        }
    }
    private void closeActiveSockets() {
        for (Socket socket : activeSockets) {
            activeSockets.remove(socket);
            try { socket.close(); } catch (IOException ignored) { }
        }
    }
    private boolean awaitTermination(ExecutorService executor, long deadline) {
        long remaining = deadline - System.nanoTime();
        if (remaining <= 0) return executor.isTerminated();
        try { return executor.awaitTermination(remaining, TimeUnit.NANOSECONDS); }
        catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
    }
    private static final class UnknownMethod extends Exception { UnknownMethod(String m) { super(m); } }
    private static final class BadParams extends Exception { BadParams(String m) { super(m); } }
    private JSONObject failureData(DispatchProgress progress) throws JSONException {
        if (progress == null) return null;
        return new JSONObject().put("dispatch", new JSONObject().put("outcome", progress.outcome().wireName()));
    }
}
