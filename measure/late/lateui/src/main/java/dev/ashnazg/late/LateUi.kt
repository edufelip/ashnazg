package dev.ashnazg.late


import android.content.Context
import android.content.Intent
import android.graphics.Rect
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityNodeProvider
import android.webkit.WebView
import android.widget.BaseAdapter
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.PopupWindow
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.ComponentDialog
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.lifecycle.setViewTreeLifecycleOwner
import androidx.savedstate.setViewTreeSavedStateRegistryOwner

const val STEP1 = 1500L
const val STEP2 = 3000L

/** A plain screen. After "Go", "first" appears at 1.5 s and turns into "second" at 3 s, in one of many ways. */
object LateUi {
    /** What Compose shows. Empty means that Compose shows nothing at all. */
    var shown by mutableStateOf("")

    private fun text(context: Context, sized: Boolean = false) = ComposeView(context).apply {
        setContent { if (sized) Box(Modifier.fillMaxSize()) { if (shown.isNotEmpty()) BasicText(shown) } else if (shown.isNotEmpty()) BasicText(shown) }
    }

    @JvmStatic fun attach(activity: ComponentActivity, case: String) {
        shown = ""
        val root = LinearLayout(activity)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(-1)
        val slot = FrameLayout(activity)
        val plain = TextView(activity).apply { text = "nothing yet" }
        val go = Button(activity).apply { isAllCaps = false; text = "Go" }
        root.addView(go)
        root.addView(plain)
        repeat(6) { root.addView(TextView(activity).apply { text = "Native $it" }) }
        root.addView(slot, LinearLayout.LayoutParams(-1, 600))
        activity.addContentView(root, FrameLayout.LayoutParams(-1, -1).apply { topMargin = 160 })
        var first: () -> Unit = {}
        var second: () -> Unit = {}
        when (case) {
            "control" -> { first = { plain.text = "first" }; second = { plain.text = "second" } }
            "empty" -> slot.addView(text(activity, true), FrameLayout.LayoutParams(-1, 300))
            "emptybare" -> slot.addView(text(activity), FrameLayout.LayoutParams(-1, 300))
            "wrap" -> slot.addView(text(activity), FrameLayout.LayoutParams(-2, -2))
            "added" -> first = { slot.addView(text(activity)) }
            "gone" -> { val v = text(activity); v.visibility = View.GONE; slot.addView(v); first = { v.visibility = View.VISIBLE } }
            "swap" -> first = { activity.setContentView(text(activity)) ; (root.parent as? ViewGroup)?.removeView(root) }
            "list" -> slot.addView(list(activity, 2))
            "listscroll" -> { val l = list(activity, 40); slot.addView(l); first = { l.setSelection(39) } }
            "dialog" -> first = { ComponentDialog(activity).apply { setContentView(text(activity)) }.show() }
            "popup" -> first = {
                val v = text(activity)
                PopupWindow(v, 600, 300, true).showAtLocation(root, Gravity.CENTER, 0, 0)
                v.rootView.setViewTreeLifecycleOwner(activity); v.rootView.setViewTreeSavedStateRegistryOwner(activity)
            }
            "composedialog" -> slot.addView(ComposeView(activity).apply { setContent { if (shown.isNotEmpty()) Dialog({}) { BasicText(shown) } } })
            "replace" -> first = { activity.startActivity(Intent(activity, OtherActivity::class.java)) }
            "replacelow" -> first = { activity.startActivity(Intent(activity, OtherActivity::class.java).putExtra("low", true)) }
            "interop" -> slot.addView(ComposeView(activity).apply {
                setContent { Column { AndroidView({ TextView(it).apply { text = "Inside" } }); if (shown.isNotEmpty()) BasicText(shown) } }
            }, FrameLayout.LayoutParams(-1, 300))
            "custom" -> slot.addView(SilentView(activity), FrameLayout.LayoutParams(-1, 300))
            "webview" -> {
                val web = WebView(activity)
                web.settings.javaScriptEnabled = true
                web.loadDataWithBaseURL(null, "<html><body><p id='x'>page</p></body></html>", "text/html", "utf-8", null)
                slot.addView(web, FrameLayout.LayoutParams(-1, -1))
                first = { web.evaluateJavascript("document.getElementById('x').innerText='first'", null) }
                second = { web.evaluateJavascript("document.getElementById('x').innerText='second'", null) }
            }
            else -> error(case)
        }
        go.setOnClickListener {
            go.postDelayed({ shown = "first"; first() }, STEP1)
            activity.window.decorView.postDelayed({ shown = "second"; second() }, STEP2)
        }
    }

    private fun list(context: Context, target: Int) = ListView(context).apply {
        adapter = object : BaseAdapter() {
            override fun getCount() = 60
            override fun getItem(i: Int) = i
            override fun getItemId(i: Int) = i.toLong()
            override fun getViewTypeCount() = 3
            override fun getItemViewType(i: Int) = if (i == target) 2 else if (i % 5 == 0) 1 else 0
            override fun getView(i: Int, old: View?, parent: ViewGroup): View = when (getItemViewType(i)) {
                0 -> (old as? TextView ?: TextView(context)).apply { text = "Row $i" }
                1 -> (old as? ComposeView ?: ComposeView(context)).apply { setContent { BasicText("Compose row $i") } }
                else -> old ?: ComposeView(context).apply { setContent { BasicText(if (shown.isEmpty()) "target row" else shown) } }
            }
        }
    }
}

class OtherActivity : ComponentActivity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        setContentView(ComposeView(this).apply {
            if (intent.getBooleanExtra("low", false)) setPadding(0, 400, 0, 0)
            setContent { Box(Modifier.fillMaxSize()) { BasicText(LateUi.shown) } }
        })
    }
}

/** A custom view that shows virtual nodes and never sends an event, as Compose does. */
class SilentView(context: Context) : View(context) {
    private val provider = object : AccessibilityNodeProvider() {
        @Suppress("DEPRECATION")
        override fun createAccessibilityNodeInfo(id: Int): AccessibilityNodeInfo {
            if (id == HOST_VIEW_ID) return AccessibilityNodeInfo.obtain(this@SilentView).also { onInitializeAccessibilityNodeInfo(it); it.addChild(this@SilentView, 1) }
            return AccessibilityNodeInfo.obtain(this@SilentView, id).apply {
                setParent(this@SilentView); className = "custom"; packageName = context.packageName; isVisibleToUser = true
                text = LateUi.shown.ifEmpty { "custom" }
                val r = Rect(); getGlobalVisibleRect(r); setBoundsInScreen(r)
            }
        }
    }
    override fun getAccessibilityNodeProvider() = provider
}
