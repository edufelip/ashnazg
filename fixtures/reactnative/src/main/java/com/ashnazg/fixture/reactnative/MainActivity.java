package com.ashnazg.fixture.reactnative;

import com.facebook.react.ReactActivity;
import com.facebook.react.ReactActivityDelegate;
import com.facebook.react.defaults.DefaultNewArchitectureEntryPoint;
import com.facebook.react.defaults.DefaultReactActivityDelegate;

public final class MainActivity extends ReactActivity {
    private static void note(String what) { android.util.Log.i("ACT", "t=" + System.nanoTime() / 10000 / 100.0 + " " + what); }

    @Override
    public boolean dispatchTouchEvent(android.view.MotionEvent e) {
        int a = e.getActionMasked();
        if (a == android.view.MotionEvent.ACTION_DOWN) note("down down=" + e.getDownTime());
        if (a == android.view.MotionEvent.ACTION_UP) note("up down=" + e.getDownTime() + " ev=" + e.getEventTime());
        boolean r = super.dispatchTouchEvent(e);
        if (a == android.view.MotionEvent.ACTION_UP) note("updone down=" + e.getDownTime());
        return r;
    }

    @Override
    protected void onCreate(android.os.Bundle state) {
        super.onCreate(state);
        String name = getIntent().getStringExtra("case");
        if (name != null) dev.ashnazg.late.LateUi.attach(this, name);
    }

    @Override
    protected String getMainComponentName() {
        return "AshnazgRNFixture";
    }

    @Override
    protected ReactActivityDelegate createReactActivityDelegate() {
        return new DefaultReactActivityDelegate(
                this,
                getMainComponentName(),
                DefaultNewArchitectureEntryPoint.getFabricEnabled());
    }
}
