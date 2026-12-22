package dev.ashnazg.fixture;

import android.app.Activity;
import android.os.Bundle;
import android.text.InputType;
import android.content.Intent;
import android.view.Gravity;
import android.view.WindowInsets;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.util.Log;

public final class MainActivity extends Activity {
    private static final String LOG_TAG = "AshnazgFixture";
    private int count;
    private LinearLayout content;
    private boolean deepLink;
    private boolean exploration;
    private int explorationStage;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        lifecycle("onCreate");
        getWindow().getDecorView().setSystemUiVisibility(0);
        deepLink = isFixtureDeepLink(getIntent());
        exploration = getIntent().getBooleanExtra("ashnazgExplore", false);
        if (deepLink) Log.i(LOG_TAG, "intent=fixture-deep-link");
        render();
    }

    @Override protected void onStart() {
        super.onStart();
        lifecycle("onStart");
    }

    @Override protected void onRestart() {
        super.onRestart();
        lifecycle("onRestart");
    }

    @Override protected void onResume() {
        super.onResume();
        lifecycle("onResume");
    }

    @Override protected void onPause() {
        lifecycle("onPause");
        super.onPause();
    }

    @Override protected void onStop() {
        lifecycle("onStop");
        super.onStop();
    }

    @Override protected void onDestroy() {
        lifecycle("onDestroy");
        super.onDestroy();
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        lifecycle("onNewIntent");
        setIntent(intent);
        deepLink = isFixtureDeepLink(intent);
        exploration = intent.getBooleanExtra("ashnazgExplore", false);
        if (deepLink) Log.i(LOG_TAG, "intent=fixture-deep-link");
        count = 0;
        explorationStage = 0;
        render();
    }

    private void render() {
        if (getIntent().hasExtra("profileLocale")) {
            ProfileFixture.render(this, getIntent());
            return;
        }
        if (exploration) {
            renderExploration();
            return;
        }
        Log.i(LOG_TAG, "fixture-opened");
        LinearLayout outer = new LinearLayout(this);
        outer.setOrientation(LinearLayout.VERTICAL);
        int margin = dp(20);
        outer.setPadding(margin, margin, margin, margin);
        outer.setOnApplyWindowInsetsListener((view, insets) -> {
            // API 35 enforces edge-to-edge. Keep the first semantic node below
            // the status bar even when a launch or rotation changes the insets.
            android.graphics.Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(margin + bars.left, margin + bars.top,
                    margin + bars.right, margin + bars.bottom);
            return insets;
        });
        TextView title = new TextView(this);
        title.setId(R.id.fixture_title);
        title.setAccessibilityHeading(true);
        title.setText("Ashnazg fixture");
        title.setTextSize(22);
        outer.addView(title);
        if (deepLink) {
            TextView route = new TextView(this);
            route.setId(R.id.deep_link_route);
            route.setText("Deep link");
            outer.addView(route, matchWrap());
        }

        FrameMarker marker = new FrameMarker(this);
        marker.setId(R.id.frame_marker);
        marker.setCount(count);
        Button increment = new Button(this);
        increment.setId(R.id.increment);
        increment.setAllCaps(false);
        increment.setText("Count: " + count);
        increment.setOnClickListener(view -> {
            count++;
            increment.setText("Count: " + count);
            marker.setCount(count);
            Log.i("AshnazgFixture", "count=" + count);
        });
        if (getIntent().getBooleanExtra("movingCounter", false)) {
            // Opt-in negative control. Do not rely on system animator scale, which CI can disable.
            outer.addView(increment, new LinearLayout.LayoutParams(dp(150), ViewGroup.LayoutParams.WRAP_CONTENT));
            increment.postOnAnimation(new Runnable() {
                final long start = android.os.SystemClock.uptimeMillis();

                @Override public void run() {
                    if (!increment.isAttachedToWindow()) return;
                    long elapsed = android.os.SystemClock.uptimeMillis() - start;
                    if (elapsed >= 30000) {
                        increment.setTranslationX(0);
                        return;
                    }
                    int travel = Math.min(dp(100), Math.max(0, outer.getWidth() - 2 * margin - increment.getWidth()));
                    increment.setTranslationX(travel * Math.abs(elapsed % 1000 - 500) / 500f);
                    increment.postOnAnimation(this);
                }
            });
        } else outer.addView(increment, matchWrap());
        outer.addView(marker, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(12)));

        EditText input = new EditText(this);
        input.setId(R.id.input); input.setSingleLine(true); input.setHint("Input"); outer.addView(input, matchWrap());

        EditText password = new EditText(this);
        password.setId(R.id.password); password.setSingleLine(true); password.setHint("Password");
        password.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        password.setText("secret-fixture-sentinel"); outer.addView(password, matchWrap());

        TextView duplicate1 = new TextView(this); duplicate1.setText("Duplicate target"); outer.addView(duplicate1, matchWrap());
        TextView duplicate2 = new TextView(this); duplicate2.setText("Duplicate target"); outer.addView(duplicate2, matchWrap());
        TextView longPress = new TextView(this); longPress.setText("Long press target"); longPress.setPadding(0, dp(14), 0, dp(14));
        longPress.setLongClickable(true);
        longPress.setOnLongClickListener(view -> { ((TextView) view).setText("Long press complete"); return true; });
        outer.addView(longPress, matchWrap());

        LinearLayout panels = new LinearLayout(this);
        addSavePanel(panels, R.id.left_panel, "left");
        addSavePanel(panels, R.id.right_panel, "right");
        outer.addView(panels, matchWrap());

        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(false);
        content = new LinearLayout(this); content.setOrientation(LinearLayout.VERTICAL);
        for (int i = 0; i < 18; i++) {
            TextView filler = new TextView(this); filler.setText("Scrollable row " + i); filler.setPadding(0, dp(14), 0, dp(14));
            content.addView(filler, matchWrap());
        }
        TextView target = new TextView(this); target.setText("Scroll target"); target.setPadding(0, dp(14), 0, dp(14)); content.addView(target, matchWrap());
        scroll.addView(content);
        outer.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        setContentView(outer);
    }

    /** A tiny opt-in state graph used only by the live exploration CI check. */
    private void renderExploration() {
        Log.i(LOG_TAG, "exploration-screen=" + explorationStage);
        LinearLayout outer = new LinearLayout(this);
        outer.setOrientation(LinearLayout.VERTICAL);
        int margin = dp(20);
        outer.setPadding(margin, margin, margin, margin);
        if (explorationStage == 0) {
            TextView marker = explorationMarker(R.id.explore_home, "Explore Home");
            outer.addView(marker, matchWrap());
            Button open = explorationButton(R.id.explore_open_details, "Open details", () -> {
                explorationStage = 1;
                render();
            });
            outer.addView(open, matchWrap());
            // This control remains visible and safe, but the two-tap plan intentionally leaves it untried.
            Button untried = explorationButton(R.id.explore_untried, "Stay here", () -> render());
            outer.addView(untried, matchWrap());
        } else if (explorationStage == 1) {
            TextView marker = explorationMarker(R.id.explore_details, "Explore Details");
            outer.addView(marker, matchWrap());
            Button finish = explorationButton(R.id.explore_open_empty, "Open empty state", () -> {
                explorationStage = 2;
                render();
            });
            outer.addView(finish, matchWrap());
        } else {
            outer.addView(explorationMarker(R.id.explore_empty, "Explore Empty"), matchWrap());
        }
        setContentView(outer);
    }

    private TextView explorationMarker(int id, String label) {
        TextView marker = new TextView(this);
        marker.setId(id);
        marker.setText(label);
        marker.setTextSize(22);
        marker.setAccessibilityHeading(true);
        return marker;
    }

    private Button explorationButton(int id, String label, Runnable action) {
        Button button = new Button(this);
        button.setId(id);
        button.setAllCaps(false);
        button.setText(label);
        button.setOnClickListener(view -> action.run());
        return button;
    }

    private void addSavePanel(LinearLayout parent, int id, String name) {
        LinearLayout panel = new LinearLayout(this);
        panel.setId(id);
        panel.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_YES);
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setText("Save");
        button.setOnClickListener(view -> {
            panel.removeView(button);
            TextView saved = new TextView(this);
            saved.setId(R.id.saved_label);
            saved.setText("Saved " + name);
            panel.addView(saved, matchWrap());
            // Off-screen rows exercise the explicit includeInvisible and byte budget paths.
            if (id == R.id.right_panel) {
                for (int i = 0; i < 140; i++) {
                    TextView row = new TextView(this);
                    row.setText("Budget row " + i + " • São Paulo");
                    content.addView(row, matchWrap());
                }
            }
        });
        panel.addView(button, matchWrap());
        parent.addView(panel, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
    }

    private LinearLayout.LayoutParams matchWrap() { return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT); }
    private int dp(int value) { return (int) (value * getResources().getDisplayMetrics().density + .5f); }
    private void lifecycle(String event) { Log.i(LOG_TAG, "lifecycle=" + event); }
    private boolean isFixtureDeepLink(Intent intent) {
        return intent != null && intent.getData() != null && "ashnazg".equals(intent.getData().getScheme()) && "fixture".equals(intent.getData().getHost());
    }
}
