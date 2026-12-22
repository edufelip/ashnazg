package dev.ashnazg.fixture;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.res.Configuration;
import android.graphics.Color;
import android.view.ContextThemeWrapper;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.Locale;

/** Isolated Views testing context. Never writes the emulator's global configuration. */
final class ProfileFixture {
    private ProfileFixture() {}

    static void render(Activity activity, Intent intent) {
        String locale = intent.getStringExtra("profileLocale");
        String theme = intent.getStringExtra("profileTheme");
        float scale = intent.getFloatExtra("profileScale", 0);
        if (!("en-US".equals(locale) || "pt-BR".equals(locale))
                || !("light".equals(theme) || "dark".equals(theme))
                || !(scale == 1f || scale == 1.25f) || !intent.hasExtra("profileMissing")) {
            activity.finish();
            return;
        }
        Configuration override = new Configuration();
        override.setLocale(Locale.forLanguageTag(locale));
        override.fontScale = scale;
        override.uiMode = "dark".equals(theme) ? Configuration.UI_MODE_NIGHT_YES : Configuration.UI_MODE_NIGHT_NO;
        Context localized = activity.createConfigurationContext(override);
        Configuration actual = localized.getResources().getConfiguration();
        boolean dark = (actual.uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
        Context context = new ContextThemeWrapper(localized, dark
                ? android.R.style.Theme_Material_NoActionBar : android.R.style.Theme_Material_Light_NoActionBar);
        LinearLayout root = new LinearLayout(context);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(dark ? Color.rgb(24, 24, 24) : Color.WHITE);
        int margin = Math.round(20 * context.getResources().getDisplayMetrics().density);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            android.graphics.Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(margin + bars.left, margin + bars.top, margin + bars.right, margin + bars.bottom);
            return insets;
        });
        TextView title = new TextView(context);
        title.setId(R.id.fixture_title);
        title.setAccessibilityHeading(true);
        String prefix = actual.getLocales().get(0).toLanguageTag() + "-" + actual.fontScale
                + (dark ? "-dark-" : "-light-");
        root.addOnLayoutChangeListener((view, left, top, right, bottom, l, t, r, b) -> {
            String profile = prefix + (right - left) + "x" + (bottom - top);
            if (!profile.contentEquals(title.getText())) title.setText(profile);
        });
        root.addView(title, ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        if (!intent.getBooleanExtra("profileMissing", false)) {
            Button next = new Button(context);
            next.setId(R.id.profile_continue);
            next.setAllCaps(false);
            next.setText(R.string.profile_continue);
            next.setOnClickListener(v -> next.setEnabled(false));
            root.addView(next, ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        }
        activity.setContentView(root);
    }
}
