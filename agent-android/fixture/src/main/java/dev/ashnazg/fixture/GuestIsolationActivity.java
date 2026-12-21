package dev.ashnazg.fixture;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.file.Files;

/**
 * Disposable, opt-in storage-isolation probe. It has no launcher entry point
 * and never displays or logs marker contents.
 */
public final class GuestIsolationActivity extends Activity {
    private static final String EPOCH_EXTRA = "epoch";
    private static final String MARKER_FILE = "guest_isolation_marker";
    private static final String ACCOUNT_PREFS = "guest_isolation_synthetic_account";
    private static final String ACCOUNT_KEY = "epoch";
    private static final String STATE_PREFS = "guest_isolation_preferences";
    private static final String STATE_KEY = "epoch";
    private static final String TOKEN_PREFS = "guest_isolation_mock_token";
    private static final String TOKEN_KEY = "epoch";
    private static final String CLIPBOARD_LABEL = "guest-isolation-marker";

    private String expectedEpoch;
    private boolean validEpoch;
    private File markerFile;
    private SharedPreferences accountPreferences;
    private SharedPreferences statePreferences;
    private SharedPreferences tokenPreferences;
    private ClipboardManager clipboard;
    private TextView status;
    private LinearLayout root;
    private boolean resumed;
    private boolean foregroundInspection;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        Window window = getWindow();
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_NOTHING);
        configure(getIntent());
        accountPreferences = getSharedPreferences(ACCOUNT_PREFS, MODE_PRIVATE);
        statePreferences = getSharedPreferences(STATE_PREFS, MODE_PRIVATE);
        tokenPreferences = getSharedPreferences(TOKEN_PREFS, MODE_PRIVATE);
        clipboard = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        render();
    }

    @Override protected void onNewIntent(android.content.Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        configure(intent);
        refreshStatus();
    }

    @Override protected void onResume() {
        super.onResume();
        resumed = true;
        if (hasWindowFocus()) inspectForeground();
    }

    @Override protected void onPause() {
        foregroundInspection = false;
        resumed = false;
        super.onPause();
    }

    @Override public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            if (root != null) root.requestApplyInsets();
            if (resumed) inspectForeground();
        } else {
            foregroundInspection = false;
        }
    }

    private void inspectForeground() {
        if (foregroundInspection) return;
        foregroundInspection = true;
        // One foreground refresh keeps the status current without tying reads
        // to layout or repeated focus callbacks.
        refreshStatus();
    }

    private void configure(android.content.Intent intent) {
        expectedEpoch = intent == null ? null : intent.getStringExtra(EPOCH_EXTRA);
        validEpoch = GuestIsolationMarker.validEpoch(expectedEpoch);
        markerFile = new File(getFilesDir(), MARKER_FILE);
    }

    private void render() {
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.TOP);
        int margin = dp(20);
        root.setPadding(margin, margin, margin, margin);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            android.graphics.Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(margin + bars.left, margin + bars.top,
                    margin + bars.right, margin + bars.bottom);
            return insets;
        });

        TextView title = new TextView(this);
        title.setText("Guest isolation");
        title.setTextSize(22);
        title.setAccessibilityHeading(true);
        root.addView(title, matchWrap());

        status = new TextView(this);
        status.setId(R.id.guest_isolation_status);
        status.setText(GuestIsolationMarker.INCOMPLETE_SUMMARY);
        status.setTextSize(18);
        root.addView(status, matchWrap());

        Button inspect = action(R.id.guest_isolation_inspect, "Inspect", view -> refreshStatus());
        Button seed = action(R.id.guest_isolation_seed, "Seed", view -> seedMarkers());
        Button clear = action(R.id.guest_isolation_clear, "Clear", view -> clearMarkers());
        root.addView(inspect, matchWrap());
        root.addView(seed, matchWrap());
        root.addView(clear, matchWrap());
        setContentView(root);
    }

    private Button action(int id, String label, View.OnClickListener listener) {
        Button button = new Button(this);
        button.setId(id);
        button.setAllCaps(false);
        button.setText(label);
        button.setOnClickListener(listener);
        return button;
    }

    private void refreshStatus() {
        if (status == null) return;
        if (!validEpoch) {
            status.setText(GuestIsolationMarker.INCOMPLETE_SUMMARY);
            return;
        }
        status.setText(GuestIsolationMarker.summary(true,
                readFileMarker(),
                readPreferenceMarker(accountPreferences, ACCOUNT_KEY),
                readPreferenceMarker(statePreferences, STATE_KEY),
                readPreferenceMarker(tokenPreferences, TOKEN_KEY),
                readClipboardMarker().state));
    }

    private void seedMarkers() {
        if (!validEpoch) {
            refreshStatus();
            return;
        }
        seedFileMarker();
        seedPreferenceMarker(accountPreferences, ACCOUNT_KEY);
        seedPreferenceMarker(statePreferences, STATE_KEY);
        seedPreferenceMarker(tokenPreferences, TOKEN_KEY);
        ClipboardObservation clipboardState = seedClipboardMarker();
        refreshStatus(clipboardState.state);
    }

    private void clearMarkers() {
        if (!validEpoch) {
            refreshStatus();
            return;
        }
        clearFileMarker();
        clearPreferenceMarker(accountPreferences, ACCOUNT_KEY);
        clearPreferenceMarker(statePreferences, STATE_KEY);
        clearPreferenceMarker(tokenPreferences, TOKEN_KEY);
        ClipboardObservation clipboardState = clearClipboardMarker();
        refreshStatus(clipboardState.state);
    }

    private void refreshStatus(GuestIsolationMarker.State knownClipboardState) {
        if (status == null) return;
        if (!validEpoch) {
            status.setText(GuestIsolationMarker.INCOMPLETE_SUMMARY);
            return;
        }
        status.setText(GuestIsolationMarker.summary(true,
                readFileMarker(),
                readPreferenceMarker(accountPreferences, ACCOUNT_KEY),
                readPreferenceMarker(statePreferences, STATE_KEY),
                readPreferenceMarker(tokenPreferences, TOKEN_KEY),
                knownClipboardState));
    }

    private GuestIsolationMarker.State readFileMarker() {
        if (markerFile == null || !markerFile.exists()) return GuestIsolationMarker.State.EMPTY;
        if (isSymbolicLink(markerFile)) return GuestIsolationMarker.State.INCOMPLETE;
        try (RandomAccessFile file = new RandomAccessFile(markerFile, "r")) {
            return compareFileMarker(file);
        } catch (IOException | RuntimeException ignored) {
            return GuestIsolationMarker.State.INCOMPLETE;
        }
    }

    private void seedFileMarker() {
        if (readFileMarker() != GuestIsolationMarker.State.EMPTY || isSymbolicLink(markerFile)) return;
        try (RandomAccessFile file = new RandomAccessFile(markerFile, "rw");
             FileChannel channel = file.getChannel();
             FileLock lock = channel.lock()) {
            if (file.length() != 0) return;
            file.seek(0);
            writeEpoch(file);
            file.getFD().sync();
        } catch (IOException | RuntimeException ignored) {
            // The next inspect reports incomplete without exposing the cause.
        }
    }

    private void clearFileMarker() {
        if (readFileMarker() != GuestIsolationMarker.State.OWN || isSymbolicLink(markerFile)) return;
        try (RandomAccessFile file = new RandomAccessFile(markerFile, "rw");
             FileChannel channel = file.getChannel();
             FileLock lock = channel.lock()) {
            if (compareFileMarker(file) != GuestIsolationMarker.State.OWN) return;
            file.setLength(0);
            file.getFD().sync();
        } catch (IOException | RuntimeException ignored) {
            // Leave the marker in place when ownership cannot be rechecked.
        }
    }

    private GuestIsolationMarker.State compareFileMarker(RandomAccessFile file) throws IOException {
        file.seek(0);
        int first = file.read();
        if (first < 0) return GuestIsolationMarker.State.EMPTY;
        if (first != expectedEpoch.charAt(0)) return GuestIsolationMarker.State.FOREIGN;
        for (int i = 1; i < expectedEpoch.length(); i++) {
            if (file.read() != expectedEpoch.charAt(i)) return GuestIsolationMarker.State.FOREIGN;
        }
        return file.read() < 0 ? GuestIsolationMarker.State.OWN : GuestIsolationMarker.State.FOREIGN;
    }

    private void writeEpoch(RandomAccessFile file) throws IOException {
        for (int i = 0; i < expectedEpoch.length(); i++) file.writeByte(expectedEpoch.charAt(i));
    }

    private GuestIsolationMarker.State readPreferenceMarker(SharedPreferences preferences, String key) {
        if (preferences == null) return GuestIsolationMarker.State.INCOMPLETE;
        try {
            if (!preferences.contains(key)) return GuestIsolationMarker.State.EMPTY;
            String marker = preferences.getString(key, null);
            if (marker == null || marker.isEmpty()) return GuestIsolationMarker.State.EMPTY;
            return expectedEpoch.equals(marker)
                    ? GuestIsolationMarker.State.OWN : GuestIsolationMarker.State.FOREIGN;
        } catch (RuntimeException ignored) {
            return GuestIsolationMarker.State.INCOMPLETE;
        }
    }

    private void seedPreferenceMarker(SharedPreferences preferences, String key) {
        if (readPreferenceMarker(preferences, key) != GuestIsolationMarker.State.EMPTY) return;
        try {
            preferences.edit().putString(key, expectedEpoch).commit();
        } catch (RuntimeException ignored) {
            // The next inspect reports incomplete without exposing the cause.
        }
    }

    private void clearPreferenceMarker(SharedPreferences preferences, String key) {
        if (readPreferenceMarker(preferences, key) != GuestIsolationMarker.State.OWN) return;
        try {
            preferences.edit().remove(key).commit();
        } catch (RuntimeException ignored) {
            // Leave the marker in place when ownership cannot be rechecked.
        }
    }

    private ClipboardObservation readClipboardMarker() {
        if (clipboard == null) return ClipboardObservation.incomplete();
        try {
            ClipData clip = clipboard.getPrimaryClip();
            if (clip == null) return ClipboardObservation.empty(true);
            if (clip.getItemCount() != 1) return ClipboardObservation.foreign();
            CharSequence text = clip.getItemAt(0).getText();
            if (text == null) return ClipboardObservation.foreign();
            if (text.length() == 0) return ClipboardObservation.empty(false);
            if (expectedEpoch.contentEquals(text)) return ClipboardObservation.own();
            return ClipboardObservation.foreign();
        } catch (RuntimeException ignored) {
            return ClipboardObservation.incomplete();
        }
    }

    private ClipboardObservation seedClipboardMarker() {
        ClipboardObservation current = readClipboardMarker();
        if (current.state != GuestIsolationMarker.State.EMPTY || !current.canSeed) return current;
        try {
            clipboard.setPrimaryClip(ClipData.newPlainText(CLIPBOARD_LABEL, expectedEpoch));
            return readClipboardMarker();
        } catch (RuntimeException ignored) {
            return ClipboardObservation.incomplete();
        }
    }

    private ClipboardObservation clearClipboardMarker() {
        ClipboardObservation current = readClipboardMarker();
        if (current.state != GuestIsolationMarker.State.OWN) return current;
        try {
            clipboard.clearPrimaryClip();
            return readClipboardMarker();
        } catch (RuntimeException ignored) {
            return ClipboardObservation.incomplete();
        }
    }

    private boolean isSymbolicLink(File file) {
        try { return Files.isSymbolicLink(file.toPath()); }
        catch (RuntimeException ignored) { return true; }
    }

    private LinearLayout.LayoutParams matchWrap() {
        return new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density + .5f);
    }

    private static final class ClipboardObservation {
        final GuestIsolationMarker.State state;
        final boolean canSeed;

        private ClipboardObservation(GuestIsolationMarker.State state, boolean canSeed) {
            this.state = state;
            this.canSeed = canSeed;
        }

        static ClipboardObservation empty(boolean canSeed) {
            return new ClipboardObservation(GuestIsolationMarker.State.EMPTY, canSeed);
        }

        static ClipboardObservation own() {
            return new ClipboardObservation(GuestIsolationMarker.State.OWN, false);
        }

        static ClipboardObservation foreign() {
            return new ClipboardObservation(GuestIsolationMarker.State.FOREIGN, false);
        }

        static ClipboardObservation incomplete() {
            return new ClipboardObservation(GuestIsolationMarker.State.INCOMPLETE, false);
        }
    }
}
