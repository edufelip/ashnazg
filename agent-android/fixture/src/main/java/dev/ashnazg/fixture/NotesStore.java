package dev.ashnazg.fixture;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/**
 * Synthetic notes in one rollback-journal database. A host-side reader copies the file after the
 * process ends, so the revision watermark advances on every submission, including a dropped one.
 */
final class NotesStore extends SQLiteOpenHelper {
    static final String DATABASE = "notes.db";
    private static final int VERSION = 1;

    record Outgoing(String operation, String actor, int note, String body, boolean uncertain) {}

    private final String actor;
    private final int seed;

    NotesStore(Context context, String actor, int seed) {
        super(context, DATABASE, VERSION, new SQLiteDatabase.OpenParams.Builder()
                .setJournalMode(SQLiteDatabase.JOURNAL_MODE_DELETE)
                .setSynchronousMode(SQLiteDatabase.SYNC_MODE_FULL).build());
        this.actor = actor;
        this.seed = seed;
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)");
        db.execSQL("CREATE TABLE notes(actor TEXT, id INTEGER, revision INTEGER, body TEXT, PRIMARY KEY(actor, id))");
        db.execSQL("CREATE TABLE submissions(sequence INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT, id INTEGER)");
        db.execSQL("CREATE TABLE outbox(operation TEXT PRIMARY KEY, actor TEXT, id INTEGER, body TEXT, uncertain INTEGER)");
        db.execSQL("CREATE TABLE catalog(id INTEGER PRIMARY KEY, word TEXT, color TEXT)");
        meta(db, "namespace", UUID.randomUUID().toString());
        meta(db, "seed", Integer.toString(seed));
        meta(db, "revision", "1");
        put(db, actor, 18, 1, "Unrelated note");
        put(db, NotesRules.otherOwner(actor), 17, 1, "Another owner's note");
        for (NotesRules.Entry entry : NotesRules.catalog(seed)) {
            ContentValues row = new ContentValues();
            row.put("id", entry.id());
            row.put("word", entry.word());
            row.put("color", entry.color());
            db.insertOrThrow("catalog", null, row);
        }
    }

    @Override public void onUpgrade(SQLiteDatabase db, int from, int to) {
        throw new IllegalStateException("the notes fixture has one schema");
    }

    void submit(int note, String body, String fault, boolean synced) {
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            ContentValues submission = new ContentValues();
            submission.put("actor", actor);
            submission.put("id", note);
            db.insertOrThrow("submissions", null, submission);
            int revision = Integer.parseInt(text(db, "SELECT value FROM meta WHERE key='revision'")) + 1;
            meta(db, "revision", Integer.toString(revision));
            if (!NotesRules.DISCARD_WRITE.equals(fault)) put(db, actor, note, revision, body);
            if (NotesRules.COLLATERAL_DELETE.equals(fault)) db.delete("notes", "actor<>?", new String[] {actor});
            if (synced) {
                ContentValues row = new ContentValues();
                row.put("operation", UUID.randomUUID().toString());
                row.put("actor", actor);
                row.put("id", note);
                row.put("body", body);
                row.put("uncertain", 0);
                db.insertOrThrow("outbox", null, row);
            }
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
    }

    /** Take the service's copy of a note unless this device still has an unsent edit for it. */
    void merge(int note, String body) {
        SQLiteDatabase db = getWritableDatabase();
        String[] key = {actor, Integer.toString(note)};
        db.beginTransaction(); // The user can save on the main thread between the question and the write.
        try {
            if ("0".equals(text(db, "SELECT count(*) FROM outbox WHERE actor=? AND id=?", key))) {
                put(db, actor, note, Integer.parseInt(text(db, "SELECT value FROM meta WHERE key='revision'")), body);
            }
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
    }

    String body(String owner, int note) {
        return text(getReadableDatabase(), "SELECT body FROM notes WHERE actor=? AND id=?",
                owner, Integer.toString(note));
    }

    List<Integer> search(String word, String color) {
        List<Integer> ids = new ArrayList<>();
        try (Cursor rows = getReadableDatabase().rawQuery(
                "SELECT id FROM catalog WHERE word=? AND color=? ORDER BY id", new String[] {word, color})) {
            while (rows.moveToNext()) ids.add(rows.getInt(0));
        }
        return ids;
    }

    List<Outgoing> outbox() {
        List<Outgoing> items = new ArrayList<>();
        try (Cursor rows = getReadableDatabase().rawQuery(
                "SELECT operation, actor, id, body, uncertain FROM outbox ORDER BY rowid", null)) {
            while (rows.moveToNext()) {
                items.add(new Outgoing(rows.getString(0), rows.getString(1), rows.getInt(2),
                        rows.getString(3), rows.getInt(4) != 0));
            }
        }
        return items;
    }

    /** Recorded before the first byte leaves, so a crash mid-send is also treated as uncertain. */
    void markUncertain(String operation) {
        getWritableDatabase().execSQL("UPDATE outbox SET uncertain=1 WHERE operation=?", new Object[] {operation});
    }

    String renameOperation(String operation) {
        String replacement = UUID.randomUUID().toString();
        getWritableDatabase().execSQL("UPDATE outbox SET operation=? WHERE operation=?",
                new Object[] {replacement, operation});
        return replacement;
    }

    void acknowledge(String operation) {
        getWritableDatabase().delete("outbox", "operation=?", new String[] {operation});
    }

    private static void put(SQLiteDatabase db, String actor, int note, int revision, String body) {
        ContentValues row = new ContentValues();
        row.put("actor", actor);
        row.put("id", note);
        row.put("revision", revision);
        row.put("body", body);
        db.replaceOrThrow("notes", null, row);
    }

    private static void meta(SQLiteDatabase db, String key, String value) {
        ContentValues row = new ContentValues();
        row.put("key", key);
        row.put("value", value);
        db.replaceOrThrow("meta", null, row);
    }

    private static String text(SQLiteDatabase db, String query, String... arguments) {
        try (Cursor row = db.rawQuery(query, arguments)) {
            return row.moveToFirst() ? row.getString(0) : null;
        }
    }
}
