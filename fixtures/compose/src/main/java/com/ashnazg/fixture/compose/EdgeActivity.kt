package com.ashnazg.fixture.compose

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.unit.dp

/** Row 3 shows only its first 6 dp, and the bottom row lies mostly under the navigation bar. */
@OptIn(ExperimentalComposeUiApi::class)
class EdgeActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            var last by remember { mutableStateOf("Nothing") }
            Box(Modifier.fillMaxSize().semantics { testTagsAsResourceId = true }) {
                Column(Modifier.safeDrawingPadding().padding(24.dp)) {
                    Text("$last was tapped")
                    LazyColumn(Modifier.fillMaxWidth().height(150.dp)) {
                        items(20) { row ->
                            Text("Row $row", Modifier.testTag("edge-row-$row").fillMaxWidth().height(48.dp).clickable { last = "Row $row" })
                        }
                    }
                    Text("Below the list", Modifier.fillMaxWidth().height(48.dp).clickable { last = "Below the list" })
                }
                Text("Bottom", Modifier.testTag("edge-bottom").align(Alignment.BottomCenter).fillMaxWidth().height(60.dp)
                    .clickable { last = "Bottom" })
            }
        }
    }
}
