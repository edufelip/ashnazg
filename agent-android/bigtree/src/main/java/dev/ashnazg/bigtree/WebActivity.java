package dev.ashnazg.bigtree;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebView;

public final class WebActivity extends Activity {
    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        StringBuilder html = new StringBuilder("<html><head><meta name=viewport content='width=device-width'></head><body style='padding-top:60px'><h1>News</h1>");
        for (int i = 0; i < getIntent().getIntExtra("cards", 10); i++)
            html.append("<article id=a").append(i).append("><h2>Story ").append(i).append("</h2><p>Some words about story ").append(i)
                    .append(" with a <a href='#a").append(i).append("'>link ").append(i).append("</a></p><ul><li>First ").append(i).append("</li><li>Second</li></ul><button>Save ").append(i).append("</button></article>");
        WebView web = new WebView(this);
        setContentView(web);
        web.loadDataWithBaseURL("https://example.invalid/", html.append("</body></html>").toString(), "text/html", "utf-8", null);
    }
}
