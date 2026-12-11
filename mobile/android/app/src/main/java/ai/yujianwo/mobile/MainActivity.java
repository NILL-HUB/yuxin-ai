package ai.yujianwo.mobile;

import android.os.Bundle;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        // 自定义插件必须在 super.onCreate 之前注册：Capacitor 在 super.onCreate
        // 里读取已注册插件列表并注入 WebView 的 bridge。放在之后注册，JS 侧拿不到。
        registerPlugin(LocalFilePlugin.class);
        registerPlugin(AppPermissionsPlugin.class);
        super.onCreate(savedInstanceState);
    }
}
