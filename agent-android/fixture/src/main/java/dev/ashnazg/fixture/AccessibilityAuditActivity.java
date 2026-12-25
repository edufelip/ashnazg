package dev.ashnazg.fixture;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.ImageButton;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * Two controlled screens for the native accessibility audit. Each has one icon
 * button, either with a missing label or corrected. The screens share no text
 * or resource IDs, so a rule that fires on both cannot depend on either name.
 */
public final class AccessibilityAuditActivity extends Activity {
    public static final String SCREEN_EXTRA = "auditScreen";
    public static final String VARIANT_EXTRA = "auditVariant";
    public static final String SCREEN_NOTES = "notes";
    public static final String SCREEN_QUEUE = "queue";
    public static final String VARIANT_MISSING_LABEL = "missing_label";
    public static final String VARIANT_CORRECTED = "corrected";

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        boolean labelled = isLabelled(required(getIntent(), VARIANT_EXTRA));
        switch (required(getIntent(), SCREEN_EXTRA)) {
            case SCREEN_NOTES -> render(R.id.audit_notes_title, "Meeting notes",
                    R.id.audit_notes_save, android.R.drawable.ic_menu_save,
                    labelled ? "Save note" : null);
            case SCREEN_QUEUE -> render(R.id.audit_queue_title, "Upload queue",
                    R.id.audit_queue_retry, android.R.drawable.ic_menu_rotate,
                    labelled ? "Retry upload" : null);
            default -> throw new IllegalArgumentException("unknown " + SCREEN_EXTRA);
        }
    }

    /** A missing or misspelled extra must stop the audit, not pick a variant for it. */
    private static String required(Intent intent, String name) {
        String value = intent == null ? null : intent.getStringExtra(name);
        if (value == null) throw new IllegalArgumentException("missing " + name);
        return value;
    }

    private static boolean isLabelled(String variant) {
        return switch (variant) {
            case VARIANT_CORRECTED -> true;
            case VARIANT_MISSING_LABEL -> false;
            default -> throw new IllegalArgumentException("unknown " + VARIANT_EXTRA);
        };
    }

    private void render(int titleId, String titleText, int buttonId, int icon, String label) {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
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
        title.setId(titleId);
        title.setText(titleText);
        title.setTextSize(22);
        title.setAccessibilityHeading(true);
        root.addView(title, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        ImageButton button = new ImageButton(this);
        button.setId(buttonId);
        button.setImageResource(icon);
        button.setContentDescription(label);
        button.setOnClickListener(view -> title.setText(titleText));
        // Large enough that the touch-target rule stays quiet and the label is the only difference.
        root.addView(button, new LinearLayout.LayoutParams(dp(64), dp(64)));
        setContentView(root);
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density + .5f);
    }
}
