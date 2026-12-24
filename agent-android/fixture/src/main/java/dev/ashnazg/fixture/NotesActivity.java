package dev.ashnazg.fixture;

import android.app.Activity;
import android.os.Bundle;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.util.List;
import java.util.stream.Collectors;

/**
 * A disposable notes app for outcome checks. It has no launcher entry, stores only synthetic text
 * and never logs it. The "fault" extra turns on one deliberate defect that a check must catch.
 * The status line is optimistic on purpose: it says "Saved" even when the write was dropped.
 */
public final class NotesActivity extends Activity {
    private String owner;
    private int note;
    private String fault;
    private String service;
    private String screen;
    private String draft = "";
    private String stored;
    private boolean saved;
    private String query = "none";
    private String filter = NotesRules.DEFAULT_FILTER;
    private String results = "none";
    private NotesStore store;
    private NotesSync sync;
    private TextView storedLabel;
    private TextView pendingLabel;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        owner = NotesRules.name(getIntent().getStringExtra("actor"), "A");
        note = getIntent().getIntExtra("note", 17);
        fault = NotesRules.fault(getIntent().getStringExtra("fault"));
        service = NotesRules.name(getIntent().getStringExtra("service"), null);
        screen = "Search".equals(getIntent().getStringExtra("screen")) ? "Search" : "Editor";
        store = new NotesStore(this, owner, getIntent().getIntExtra("seed", 0));
        if (state != null) restore(state);
        stored = store.body(owner, note);
        if (service != null) {
            sync = new NotesSync(store, service, owner, fault, () -> runOnUiThread(this::refreshSync));
        }
        render();
        if (state != null && NotesRules.RESUBMIT_ON_RESTORE.equals(fault)) save();
    }

    private void restore(Bundle state) {
        screen = state.getString("screen", screen);
        owner = state.getString("owner", owner);
        note = state.getInt("note", note);
        draft = state.getString("draft", "");
        query = state.getString("query", query);
        filter = state.getString("filter", filter);
        results = state.getString("results", results);
        if (NotesRules.WRONG_OWNER.equals(fault)) owner = NotesRules.otherOwner(owner);
        if (NotesRules.LOSE_DRAFT.equals(fault)) draft = "";
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("screen", screen);
        state.putString("owner", owner);
        state.putInt("note", note);
        state.putString("draft", draft);
        state.putString("query", query);
        state.putString("filter", filter);
        state.putString("results", results);
    }

    @Override protected void onStart() {
        super.onStart();
        if (sync != null) sync.start();
    }

    @Override protected void onStop() {
        if (sync != null) sync.stop();
        super.onStop();
    }

    @Override protected void onDestroy() {
        if (sync != null) sync.close();
        else store.close();
        super.onDestroy();
    }

    private void save() {
        store.submit(note, draft, fault, sync != null);
        saved = true;
        stored = draft;
        render();
        if (sync != null) sync.sendSoon();
    }

    private void refreshSync() {
        if (isDestroyed() || storedLabel == null) return;
        if (!saved) stored = store.body(owner, note);
        storedLabel.setText(storedText());
        pendingLabel.setText(pendingText());
    }

    private String storedText() { return "Stored: " + (stored == null ? "none" : stored); }
    private String pendingText() { return "Pending: " + store.outbox().size(); }

    private void show(String next) {
        screen = next;
        render();
    }

    private void render() {
        storedLabel = null;
        pendingLabel = null;
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int margin = Math.round(20 * getResources().getDisplayMetrics().density);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            android.graphics.Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(margin + bars.left, margin + bars.top, margin + bars.right, margin + bars.bottom);
            return insets;
        });
        TextView title = label(root, R.id.notes_screen, screen);
        title.setTextSize(22);
        title.setAccessibilityHeading(true);
        switch (screen) {
            case "Search": case "Results": renderSearch(root); break;
            case "Help":
                label(root, R.id.notes_help_text, "Pick a word and a color, then search.");
                button(root, R.id.notes_help_back, "Back", () -> {
                    if (NotesRules.HELP_RESETS_FILTER.equals(fault)) filter = NotesRules.DEFAULT_FILTER;
                    show("Search");
                });
                break;
            default: renderEditor(root); break;
        }
        setContentView(root);
    }

    private void renderEditor(LinearLayout root) {
        label(root, R.id.notes_owner, "Owner: " + owner);
        label(root, R.id.notes_record, "Note: " + note);
        storedLabel = label(root, R.id.notes_stored, storedText());
        EditText field = new EditText(this);
        field.setId(R.id.notes_draft);
        field.setSingleLine(true);
        field.setHint("Note text");
        field.setSaveEnabled(false); // Restoring the draft is this activity's job, so a lost draft stays lost.
        field.setText(draft);
        field.addTextChangedListener(new android.text.TextWatcher() {
            @Override public void beforeTextChanged(CharSequence text, int start, int count, int after) {}
            @Override public void onTextChanged(CharSequence text, int start, int before, int count) {}
            @Override public void afterTextChanged(android.text.Editable text) { draft = text.toString(); }
        });
        root.addView(field, matchWrap());
        button(root, R.id.notes_save, "Save note", this::save);
        label(root, R.id.notes_status, saved ? "Saved" : "Not saved");
        pendingLabel = label(root, R.id.notes_pending, pendingText());
    }

    private void renderSearch(LinearLayout root) {
        label(root, R.id.notes_query, "Query: " + query);
        label(root, R.id.notes_filter, "Filter: " + filter);
        label(root, R.id.notes_results, "Results: " + results);
        button(root, R.id.notes_query_coat, "Coat", () -> { query = "coat"; show("Search"); });
        button(root, R.id.notes_filter_blue, "Blue", () -> { filter = "blue"; show("Search"); });
        // No button repeats a screen title, so a title alone proves which screen is showing.
        button(root, R.id.notes_help, "Open help", () -> show("Help"));
        button(root, R.id.notes_search, "Find notes", () -> {
            List<Integer> ids = store.search(query, filter);
            results = ids.isEmpty() ? "none" : ids.stream().map(String::valueOf).collect(Collectors.joining(","));
            show("Results");
        });
    }

    private TextView label(LinearLayout root, int id, String text) {
        TextView label = new TextView(this);
        label.setId(id);
        label.setText(text);
        root.addView(label, matchWrap());
        return label;
    }

    private void button(LinearLayout root, int id, String text, Runnable action) {
        Button button = new Button(this);
        button.setId(id);
        button.setAllCaps(false);
        button.setText(text);
        button.setOnClickListener(view -> action.run());
        root.addView(button, matchWrap());
    }

    private static LinearLayout.LayoutParams matchWrap() {
        return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
    }
}
