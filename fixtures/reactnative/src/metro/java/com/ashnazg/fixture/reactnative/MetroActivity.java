package com.ashnazg.fixture.reactnative;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.widget.TextView;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/** Test launcher. The harness supplies a one-time digest in private app storage.
 * Neither a URL nor a digest can be supplied by an Intent or the HTTP server.
 */
public final class MetroActivity extends Activity {
    private static final int LIMIT = 16 * 1024 * 1024;
    private static final Object GATE = new Object();

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        TextView status = new TextView(this);
        status.setText("Checking Metro");
        setContentView(status);
        new Thread(() -> {
            String outcome;
            try {
                synchronized (GATE) {
                    outcome = download();
                }
            } catch (IOException | NoSuchAlgorithmException e) {
                outcome = "Metro unavailable";
            }
            String result = outcome;
            runOnUiThread(() -> {
                if (isFinishing() || isDestroyed()) return;
                if (result != null) {
                    status.setText(result);
                    return;
                }
                startActivity(new Intent(this, MainActivity.class));
                finish();
            });
        }, "fixture-metro").start();
    }

    private String download() throws IOException, NoSuchAlgorithmException {
        File root = getFilesDir();
        File pin = new File(root, "branch.sha256");
        File bundle = new File(root, "branch.js");
        if (bundle.exists() || !pin.isFile() || pin.length() != 64) return "Metro pin missing";
        byte[] expected = new byte[64];
        try (FileInputStream stream = new FileInputStream(pin)) {
            if (stream.read(expected) != 64 || stream.read() != -1) return "Metro pin missing";
        }
        String hex = new String(expected, StandardCharsets.US_ASCII);
        if (!pin.delete() || !hex.matches("[0-9a-f]{64}")) return "Metro pin missing";

        HttpURLConnection connection = (HttpURLConnection)
                new URL("http://127.0.0.1:18081/index.bundle").openConnection(Proxy.NO_PROXY);
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(4000);
        connection.setReadTimeout(5000);
        connection.setUseCaches(false);
        File scratch = File.createTempFile("incoming-", ".js", root);
        try {
            if (connection.getResponseCode() != 200) return "Metro unavailable";
            int size = connection.getContentLength();
            if (size <= 0 || size > LIMIT) return "Metro size rejected";
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            int total = 0;
            try (InputStream input = connection.getInputStream();
                 FileOutputStream out = new FileOutputStream(scratch)) {
                if (!scratch.setReadOnly()) throw new IOException("read-only bundle required");
                byte[] block = new byte[65536];
                int n;
                while ((n = input.read(block)) != -1) {
                    total += n;
                    if (total > size) return "Metro size rejected";
                    digest.update(block, 0, n);
                    out.write(block, 0, n);
                }
                out.getFD().sync();
            }
            StringBuilder actual = new StringBuilder();
            for (byte b : digest.digest()) actual.append(String.format("%02x", b & 255));
            if (total != size || !actual.toString().equals(hex)) return "Metro digest rejected";
            if (!scratch.renameTo(bundle)) throw new IOException("unable to publish verified file");
            return null;
        } finally {
            connection.disconnect();
            if (scratch.exists()) scratch.delete();
        }
    }
}
