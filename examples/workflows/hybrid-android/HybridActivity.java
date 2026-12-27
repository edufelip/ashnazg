package dev.ashnazg.hybrid;

import android.app.Activity;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Bundle;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.util.UUID;
import java.util.concurrent.*;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.json.*;

/** Disposable, one-connection fixture. No INTERNET permission or JavaScript interface. */
public final class HybridActivity extends Activity {
    private static final String ORIGIN = "https://help.example.test";
    private static final String PAGE = "<!doctype html><title>Help</title>"
        + "<h1>Help center</h1><button id='returns' onclick=\"this.outerHTML="
        + "'<p id=policy>Returns are accepted within 14 days.</p>'\">Return policy</button>";
    private final String session = UUID.randomUUID().toString();
    private final byte[] key = new byte[32];
    private FrameLayout stack;
    private Button help;
    private WebView web;
    private boolean committed;
    private LocalServerSocket server;
    private volatile LocalSocket client;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        stack = new FrameLayout(this);
        help = new Button(this);
        help.setText("Settings — Open Help");
        help.setOnClickListener(v -> openHelp());
        stack.addView(help);
        setContentView(stack);
        new SecureRandom().nextBytes(key);
        try {
            server = new LocalServerSocket(getPackageName() + ".debug");
            try (FileOutputStream out = openFileOutput("hybrid.json", MODE_PRIVATE)) {
                out.write(bytes(identity().put("key", hex(key)).toString()));
            }
        } catch (Exception unavailable) {
            finish();
            return;
        }
        new Thread(this::serve, "hybrid-test").start();
    }

    private void openHelp() {
        if (web != null) return;
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        web.setWebViewClient(new WebViewClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                boolean allowed = r.isForMainFrame() && (ORIGIN + "/").equals(r.getUrl().toString());
                return new WebResourceResponse("text/html", "UTF-8",
                    new ByteArrayInputStream(bytes(allowed ? PAGE : "")));
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return true;
            }
            @Override public void onPageCommitVisible(WebView v, String url) {
                committed = v == web && (ORIGIN + "/").equals(url);
            }
        });
        stack.addView(web);
        web.loadUrl(ORIGIN + "/");
    }

    @Override public void onBackPressed() {
        if (web == null) {
            super.onBackPressed();
            return;
        }
        stack.removeView(web);
        web.destroy();
        web = null;
        committed = false;
    }

    private JSONObject identity() throws JSONException {
        return new JSONObject().put("app", getPackageName()).put("session_id", session);
    }

    // Fixed, reviewable page logic only. A caller cannot supply a script or selector.
    private static final String GUARD = "window===top && frames.length===0 && location.origin==='"
        + ORIGIN + "' && document.readyState==='complete'";
    private static final String READ = "(" + GUARD + ") ? "
        + "(document.querySelectorAll('#returns').length===1 ? 'help' : "
        + "(document.querySelectorAll('#policy').length===1 ? 'returns_policy' : 'unknown')) : 'unknown'";

    private <T> T ui(Callable<T> work) throws Exception {
        FutureTask<T> task = new FutureTask<>(work);
        runOnUiThread(task);
        try {
            return task.get(2, TimeUnit.SECONDS);
        } finally {
            task.cancel(false);
        }
    }

    private boolean ready() {
        return hasWindowFocus() && !isFinishing() && !isDestroyed();
    }

    private boolean owned(WebView view) {
        return ready() && view == web && committed && (ORIGIN + "/").equals(view.getUrl())
            && stack.getChildCount() == 2 && stack.getChildAt(1) == view && view.isShown();
    }

    private JSONObject observe() throws Exception {
        long until = android.os.SystemClock.elapsedRealtime() + 5000;
        do {
            CompletableFuture<String> page = new CompletableFuture<>();
            WebView view = ui(() -> {
                if (web != null && owned(web)) web.evaluateJavascript(READ, page::complete);
                else page.complete("");
                return web;
            });
            String result = page.get(1, TimeUnit.SECONDS);
            JSONObject state = ui(() -> {
                JSONObject s = identity().put("depth", stack.getChildCount());
                if (view == null && web == null && ready() && help.isShown() && help.isEnabled())
                    return s.put("surface", "native").put("marker", "settings")
                        .put("controls", new JSONArray().put("tap:open_help"));
                if (view == null || !owned(view)) return null;
                boolean index = "\"help\"".equals(result);
                if (!index && !"\"returns_policy\"".equals(result)) return null;
                return s.put("surface", "web").put("frame", "top").put("context", "support")
                    .put("committed", true).put("origin", ORIGIN).put("redirects", new JSONArray())
                    .put("marker", index ? "help" : "returns_policy")
                    .put("controls", new JSONArray().put(index ? "tap:returns" : "back"));
            });
            if (state != null) return state;
            Thread.sleep(40);
        } while (android.os.SystemClock.elapsedRealtime() < until);
        throw new IOException();
    }

    private void act(JSONObject cmd, String expected) throws Exception {
        JSONObject actual = observe();
        check(expected.equals(actual.getString("marker")));
        check(expected.equals(cmd.getJSONObject("expected").getString("marker")));
        if (!"returns_policy".equals(expected)) {
            JSONArray scope = cmd.getJSONArray("navigation");
            check(scope.length() == 1 && ORIGIN.equals(scope.getString(0)));
            check("tap".equals(cmd.getString("op")));
        }
        CompletableFuture<String> done = new CompletableFuture<>();
        ui(() -> {
            check(ready());
            if ("settings".equals(expected)) {
                check(web == null && stack.getChildCount() == 1 && help.isShown()
                    && help.isEnabled() && "open_help".equals(cmd.getString("target")));
                check(help.performClick());
            } else {
                check(web != null && owned(web));
                if ("help".equals(expected)) {
                    check("returns".equals(cmd.getString("target")));
                    web.evaluateJavascript("if ((" + READ + ")==='help') {"
                        + "document.getElementById('returns').click(); true; }", done::complete);
                } else {
                    check("back".equals(cmd.getString("op")));
                    onBackPressed();
                }
            }
            return null;
        });
        if ("help".equals(expected)) check("true".equals(done.get(1, TimeUnit.SECONDS)));
    }

    private static void check(boolean ok) throws IOException {
        if (!ok) throw new IOException();
    }

    private static byte[] bytes(String value) { return value.getBytes(StandardCharsets.UTF_8); }

    private static String hex(byte[] value) {
        StringBuilder out = new StringBuilder();
        for (byte b : value) out.append(String.format(java.util.Locale.ROOT, "%02x", b & 255));
        return out.toString();
    }

    private String sign(String message) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return hex(mac.doFinal(bytes(message)));
    }

    private static String line(InputStream in) throws IOException {
        StringBuilder out = new StringBuilder();
        while (out.length() < 16384) {
            int c = in.read();
            if (c == '\n') return out.toString();
            check(c >= 32 && c < 127);
            out.append((char)c);
        }
        throw new IOException();
    }

    private void serve() {
        try (LocalSocket socket = server.accept()) {
            client = socket;
            socket.setSoTimeout(12000);
            InputStream in = new BufferedInputStream(socket.getInputStream());
            OutputStream out = socket.getOutputStream();
            String chain = line(in);
            check(chain.matches("[0-9a-f]{64}"));
            String[] route = {"settings", "help", "returns_policy", "settings"};
            for (int i = 0; i < route.length; ++i) {
                JSONObject state = observe();
                check(route[i].equals(state.getString("marker")));
                String body = state.toString();
                chain = sign("S" + chain + body);
                out.write(bytes(chain + body + "\n"));
                if (i == route.length - 1) return;
                String frame = line(in);
                check(frame.length() > 64);
                chain = sign("C" + chain + frame.substring(64));
                check(MessageDigest.isEqual(bytes(chain), bytes(frame.substring(0, 64))));
                act(new JSONObject(frame.substring(64)), route[i]);
            }
        } catch (Exception ignored) {
            // Disconnect, stale context or an invalid command ends this one-use session.
        } finally {
            try { server.close(); } catch (IOException ignored) {}
        }
    }

    @Override protected void onDestroy() {
        try { if (server != null) server.close(); } catch (IOException ignored) {}
        try { if (client != null) client.close(); } catch (IOException ignored) {}
        if (web != null) web.destroy();
        super.onDestroy();
    }
}
