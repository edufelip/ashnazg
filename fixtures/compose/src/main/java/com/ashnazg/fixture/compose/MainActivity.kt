package com.ashnazg.fixture.compose

import android.content.Intent
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.MotionEvent
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView

/** Measurement only: the same controls and counters as measure/probe, with in-window navigation. */
@OptIn(ExperimentalComposeUiApi::class, ExperimentalFoundationApi::class)
class MainActivity : ComponentActivity() {
    private var plain by mutableIntStateOf(0)
    private var single by mutableIntStateOf(0)
    private var doubles by mutableIntStateOf(0)
    private var longs by mutableIntStateOf(0)
    private var row by mutableIntStateOf(-1)
    private var taps by mutableIntStateOf(0)
    private var rows by mutableIntStateOf(60)
    private var eager by mutableIntStateOf(0)
    private var mixed by mutableIntStateOf(0)
    private var nested by mutableIntStateOf(0)
    private var depth by mutableIntStateOf(0)
    private var edge by mutableIntStateOf(0)
    private var input by mutableStateOf("")
    private var lateText by mutableStateOf("")
    private var slow = 0
    private var late = 200

    private fun note(what: String) { Log.i("ACT", "t=" + System.nanoTime() / 10000 / 100.0 + " " + what) }
    private fun busy() { val end = SystemClock.uptimeMillis() + slow; while (SystemClock.uptimeMillis() < end) { } }

    private fun open(intent: Intent?) {
        val u = intent?.data ?: return
        fun n(key: String, fallback: Int) = u.getQueryParameter(key)?.toInt() ?: fallback
        if (n("reset", 0) == 1) { plain = 0; single = 0; doubles = 0; longs = 0; row = -1; taps = 0; input = ""; lateText = "" }
        depth = n("depth", 0); rows = n("rows", rows); eager = n("eager", eager); mixed = n("mixed", mixed); nested = n("nested", nested); edge = n("edge", edge); slow = n("slow", 0); late = n("late", 200)
    }

    override fun onNewIntent(intent: Intent) { super.onNewIntent(intent); open(intent) }

    override fun dispatchTouchEvent(e: MotionEvent): Boolean {
        val a = e.actionMasked
        if (a == MotionEvent.ACTION_DOWN) note("down down=" + e.downTime)
        if (a == MotionEvent.ACTION_UP) note("up down=" + e.downTime + " ev=" + e.eventTime)
        val r = super.dispatchTouchEvent(e)
        if (a == MotionEvent.ACTION_UP) note("updone down=" + e.downTime)
        return r
    }

    @Composable private fun Cell(label: String, tag: String, n: Int, fill: Boolean = true) {
        Text(label, Modifier.testTag(tag).then(if (fill) Modifier.fillMaxWidth() else Modifier).clickable { note("row $n"); row = n; taps += 1 }.padding(vertical = 14.dp))
    }

    @Composable private fun Item(n: Int) = Column {
        Cell("Row $n", "row-$n", n)
        if ((nested == 1 || nested == 2) && n % 4 == 3) Row(Modifier.horizontalScroll(rememberScrollState())) { for (k in 0 until 12) Cell("Cell $n.$k    ", "cell-$n-$k", 1000 + k, false) }
        if ((nested == 1 || nested == 3) && n == 14) Column(Modifier.height(110.dp).verticalScroll(rememberScrollState())) { for (k in 0 until 12) Cell("Inner $k", "inner-$k", 2000 + k) }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        open(intent)
        setContent {
            MaterialTheme {
                Surface(modifier = Modifier.fillMaxSize()) {
                    BackHandler(enabled = depth > 0) { depth -= 1 }
                    Column(Modifier.fillMaxSize().semantics { testTagsAsResourceId = true }.then(if (edge == 1) Modifier.padding(top = 60.dp, start = 8.dp, end = 8.dp) else Modifier.safeDrawingPadding().padding(8.dp))) {
                        Text("p=$plain s=$single d=$doubles l=$longs row=$row rt=$taps depth=$depth", Modifier.testTag("status"))
                        Button(onClick = { note("click"); busy(); plain += 1 }, modifier = Modifier.testTag("plain")) { Text("Plain") }
                        Box(Modifier.fillMaxWidth().height(50.dp).testTag("multi").combinedClickable(
                            onClick = { note("single"); single += 1 },
                            onDoubleClick = { note("double"); doubles += 1 },
                            onLongClick = { note("long"); longs += 1 })) { Text("Multi") }
                        BasicTextField(value = input, onValueChange = { input = it },
                            modifier = Modifier.height(40.dp).fillMaxWidth().testTag("input").semantics { contentDescription = "Input" })
                        Button(onClick = { depth += 1 }, modifier = Modifier.testTag("next")) { Text("Open next") }
                        Button(onClick = { lateText = "waiting"; window.decorView.postDelayed({ note("late"); lateText = "arrived" }, late.toLong()) },
                            modifier = Modifier.testTag("late")) { Text("Late") }
                        Text(lateText, Modifier.testTag("lateText"))
                        if (mixed == 1) AndroidView(factory = { TextView(it) }, update = { it.text = "native $lateText" })
                        if (eager == 1) Column(Modifier.fillMaxWidth().weight(1f).testTag("list").verticalScroll(rememberScrollState())) {
                            // On a mixed screen half of the rows are native views.
                            for (n in 0 until (if (mixed == 1) rows / 2 else rows)) Text("Row $n", Modifier.testTag("row-$n").fillMaxWidth().clickable { note("row $n"); row = n; taps += 1 }.padding(vertical = 14.dp))
                            if (mixed == 1) AndroidView(factory = { c -> LinearLayout(c).apply { orientation = LinearLayout.VERTICAL
                                for (n in rows / 2 until rows) addView(TextView(c).apply { text = "Row $n"; setPadding(0, 35, 0, 35) }) } })
                        } else LazyColumn(Modifier.fillMaxWidth().weight(1f).testTag("list")) {
                            items(rows) { n -> Item(n) }
                        }
                    }
                }
            }
        }
    }
}
