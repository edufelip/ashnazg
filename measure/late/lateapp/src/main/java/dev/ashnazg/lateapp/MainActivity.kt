package dev.ashnazg.lateapp

import android.os.Bundle
import androidx.activity.ComponentActivity
import dev.ashnazg.late.LateUi

class MainActivity : ComponentActivity() {
    override fun onCreate(state: Bundle?) { super.onCreate(state); LateUi.attach(this, intent.getStringExtra("case") ?: "control") }
}
