package dev.ashnazg.fixture;

import android.app.Activity;
import android.os.Bundle;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/**
 * Shows a message for a moment, exactly while the agent is taking a snapshot. The message is at the
 * top, so the agent has already read it when a row further down starts the change.
 */
public final class WaitActivity extends Activity {
    private static final int ROWS = 400, TRIGGER_ROW = 200;
    private static final long SHOWN_MS = 1500, ARM_LATER_MS = 1000;
    private TextView message;
    private int round;
    private boolean armed;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(24, 120, 24, 24);
        LinearLayout rows = new LinearLayout(this);
        rows.setOrientation(LinearLayout.VERTICAL);
        root.addView(button("Show during expect", () -> armed = true));
        // For a separate ui_wait: the new row makes its first snapshot read the list from the app again.
        root.addView(button("Show during wait", () -> root.postDelayed(() -> {
            rows.addView(text("Added row"));
            armed = true;
        }, ARM_LATER_MS)));
        message = text("No message");
        root.addView(message);
        for (int i = 0; i < ROWS; i++) rows.addView(i == TRIGGER_ROW ? triggerRow() : text("Row " + i));
        ScrollView scroll = new ScrollView(this);
        scroll.addView(rows);
        root.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1f));
        setContentView(root);
    }

    private Button button(String label, Runnable arm) {
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setText(label);
        button.setOnClickListener(view -> {
            round++;
            message.setText("No message");
            arm.run();
        });
        return button;
    }

    private TextView text(String value) {
        TextView view = new TextView(this);
        view.setText(value);
        return view;
    }

    private TextView triggerRow() {
        TextView row = new TextView(this) {
            @Override public void onInitializeAccessibilityNodeInfo(AccessibilityNodeInfo info) {
                super.onInitializeAccessibilityNodeInfo(info);
                if (!armed) return;
                armed = false;
                int current = round;
                post(() -> message.setText("Message " + current));
                postDelayed(() -> { if (current == round) message.setText("No message"); }, SHOWN_MS);
            }
        };
        row.setText("Row " + TRIGGER_ROW);
        return row;
    }
}
