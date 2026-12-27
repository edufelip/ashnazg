package com.ashnazg.fixture.compose

import android.os.Bundle
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.ComposeView

/** A screen of plain views that adds an empty Compose view later. Its text comes and changes without an event. */
class HostActivity : ComponentActivity() {
    private var round = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setPadding(24, 160, 24, 24)
        val slot = LinearLayout(this)
        root.addView(Button(this).apply {
            isAllCaps = false
            text = "Add Compose later"
            setOnClickListener {
                slot.removeAllViews()
                val number = ++round
                var shown by mutableStateOf("")
                postDelayed({
                    slot.addView(ComposeView(this@HostActivity).apply {
                        setContent { if (shown.isNotEmpty()) BasicText(shown, Modifier.fillMaxSize()) }
                    }, LinearLayout.LayoutParams(-1, 200))
                }, 1000)
                postDelayed({ shown = "Hosted text $number" }, 2000)
                postDelayed({ shown = "Changed text $number" }, 3000)
            }
        })
        repeat(5) { root.addView(TextView(this).apply { text = "Native row $it" }) }
        root.addView(slot)
        setContentView(root)
    }
}
