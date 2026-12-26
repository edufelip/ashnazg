package com.ashnazg.fixture.reactnative;

import com.facebook.react.ReactActivity;
import com.facebook.react.ReactActivityDelegate;
import com.facebook.react.defaults.DefaultNewArchitectureEntryPoint;
import com.facebook.react.defaults.DefaultReactActivityDelegate;

public final class MainActivity extends ReactActivity {
    @Override
    protected String getMainComponentName() {
        return "AshnazgRNFixture";
    }

    @Override
    protected ReactActivityDelegate createReactActivityDelegate() {
        return new DefaultReactActivityDelegate(
                this,
                getMainComponentName(),
                DefaultNewArchitectureEntryPoint.getFabricEnabled()) {
            @Override protected android.os.Bundle getLaunchOptions() {
                android.os.Bundle options = new android.os.Bundle();
                options.putInt("cards", getIntent().getData() != null ? Integer.parseInt(getIntent().getData().getHost()) : getIntent().getIntExtra("cards", 0));
                return options;
            }
        };
    }
}
