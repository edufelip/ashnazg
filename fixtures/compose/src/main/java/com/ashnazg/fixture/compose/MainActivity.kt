package com.ashnazg.fixture.compose

import android.os.Bundle
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.unit.dp

@OptIn(ExperimentalComposeUiApi::class)
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme {
                Surface(modifier = Modifier.fillMaxSize()) {
                    val cards = intent.data?.host?.toInt() ?: intent.getIntExtra("cards", 0)
                    if (cards > 0) { Feed(cards, intent.getBooleanExtra("lazy", false)); return@Surface }
                    var count by remember { mutableIntStateOf(0) }
                    var input by remember { mutableStateOf("") }
                    Column(
                        modifier = Modifier
                            .fillMaxSize()
                            .semantics { testTagsAsResourceId = true }
                            .safeDrawingPadding()
                            .padding(24.dp),
                        verticalArrangement = Arrangement.spacedBy(20.dp),
                    ) {
                        Button(
                            onClick = { count += 1 },
                            modifier = Modifier.testTag("compose-button"),
                        ) {
                            Text("Compose count: $count")
                        }
                        BasicTextField(
                            value = input,
                            onValueChange = { input = it },
                            modifier = Modifier
                                .testTag("compose-input")
                                .semantics { contentDescription = "Compose input" },
                            decorationBox = { innerTextField ->
                                if (input.isEmpty()) Text("Compose input")
                                innerTextField()
                            },
                        )
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalComposeUiApi::class)
@Composable
private fun Feed(cards: Int, lazy: Boolean) {
    val outer = Modifier.fillMaxSize().semantics { testTagsAsResourceId = true }.safeDrawingPadding()
    if (lazy) LazyColumn(outer.testTag("feed")) { items(cards) { Item(it) } }
    else Column(outer.verticalScroll(rememberScrollState())) { repeat(cards) { Item(it) } }
}

@Composable
private fun Item(i: Int) {
    var liked by remember { mutableStateOf(false) }
    Card(onClick = {}, modifier = Modifier.padding(8.dp).testTag("card-$i")) {
        Row(Modifier.padding(8.dp)) {
            Box(Modifier.size(48.dp).semantics { contentDescription = "Picture $i" })
            Column { Text("Product $i"); Text("Short description of product $i"); Text("$ $i.90") }
        }
        Row {
            Button(onClick = { liked = !liked }) { Text(if (liked) "Unlike $i" else "Like $i") }
            TextButton(onClick = {}) { Text("Share $i") }
            if (i % 5 == 0) AndroidView(factory = { TextView(it).apply { text = "Native view $i" } })
        }
    }
}
