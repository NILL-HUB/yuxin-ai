package ai.yujianwo.mobile;

import android.Manifest;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;

import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;

/**
 * 应用权限桥（Android）：把「危险权限」的检查 / 申请 / 去设置 收成一个原生入口。
 *
 * ## 为什么需要它（2026-12-11）
 *
 * Android 6+ 起，录音 / 相机 / 通知这类**危险权限必须运行时授权**，系统不允许
 * 「安装即授权」——这是我们无法绕过的平台规则。但可以做对两件事，避免用户
 * 「点错一次、永久用不了」：
 * 1. **首次进入一次性集中申请**（而不是用到才弹，用户不知道为什么要给）；
 * 2. **永久拒绝后给一键去设置的路径**（系统不会再弹窗，没有入口就真的死路）。
 *
 * ## 权限别名（JS 侧用语义名，避免暴露 Android 权限字符串）
 *
 * | alias | Android 权限 | 用途 |
 * | --- | --- | --- |
 * | microphone | RECORD_AUDIO | 按住说话 / 声纹录入 |
 * | camera | CAMERA | 扫一扫（面对面注册、扫一扫登录） |
 * | notifications | POST_NOTIFICATIONS | 推送提醒（Android 13+ 才有该权限） |
 *
 * ## 注意
 *
 * - `check` 返回 `granted` / `denied` / `prompt`（Capacitor 的 PermissionState 语义）；
 *   `prompt` = 还能弹系统框；`denied` = 已被拒绝（可能「不再询问」，需去设置）。
 * - `POST_NOTIFICATIONS` 在 Android 13 以下不存在，直接按 `granted` 处理。
 * - 本插件**只做权限动作**，不承载业务；业务侧通过 `ui/src/shared/utils/app-permissions.ts`
 *   调用（唯一入口）。
 */
@CapacitorPlugin(
    name = "AppPermissions",
    permissions = {
        @Permission(strings = { Manifest.permission.RECORD_AUDIO }, alias = "microphone"),
        @Permission(strings = { Manifest.permission.CAMERA }, alias = "camera"),
        @Permission(strings = { Manifest.permission.POST_NOTIFICATIONS }, alias = "notifications")
    }
)
public class AppPermissionsPlugin extends Plugin {

    /** 当前各权限状态：{ microphone: 'granted'|'denied'|'prompt', ... } */
    @PluginMethod
    public void check(PluginCall call) {
        JSObject result = new JSObject();
        result.put("microphone", stateOf("microphone"));
        result.put("camera", stateOf("camera"));
        result.put("notifications", stateOf("notifications"));
        call.resolve(result);
    }

    /**
     * 申请权限（可一次给多个 alias）。已 granted 的不重复弹；
     * 被永久拒绝的会立刻以 denied 返回（系统不再弹窗）——调用方据此引导去设置。
     */
    @PluginMethod
    public void request(PluginCall call) {
        com.getcapacitor.JSArray list = call.getArray("permissions");
        java.util.List<String> targets = new java.util.ArrayList<>();
        if (list != null) {
            for (int i = 0; i < list.length(); i++) {
                try {
                    String alias = list.getString(i);
                    if (alias != null && !alias.trim().isEmpty() && !"granted".equals(stateOf(alias.trim()))) {
                        targets.add(alias.trim());
                    }
                } catch (Exception ignored) {
                }
            }
        }
        if (targets.isEmpty()) {
            // 全部已授权：直接回当前状态
            check(call);
            return;
        }
        requestPermissionForAliases(targets.toArray(new String[0]), call, "permissionsCallback");
    }

    /** Capacitor 在系统授权对话框返回后回调这里 */
    @PluginMethod
    public void permissionsCallback(PluginCall call) {
        JSObject result = new JSObject();
        result.put("microphone", stateOf("microphone"));
        result.put("camera", stateOf("camera"));
        result.put("notifications", stateOf("notifications"));
        call.resolve(result);
    }

    /** 跳到本应用的系统设置页（用户永久拒绝后的唯一自救路径） */
    @PluginMethod
    public void openSettings(PluginCall call) {
        try {
            Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
            intent.setData(Uri.fromParts("package", getContext().getPackageName(), null));
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(intent);
            call.resolve();
        } catch (Exception error) {
            call.reject("无法打开系统设置: " + error.getMessage());
        }
    }

    /** alias → Capacitor PermissionState 字符串（Android 13 以下通知按 granted） */
    private String stateOf(String alias) {
        if ("notifications".equals(alias) && Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return "granted";
        }
        try {
            PermissionState state = getPermissionState(alias);
            return state != null ? state.toString() : "prompt";
        } catch (Exception error) {
            return "prompt";
        }
    }
}
