package ai.yujianwo.mobile;

import android.Manifest;
import android.content.ContentResolver;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.util.Base64;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.RandomAccessFile;

/**
 * 本机文件桥（Android）：让云端能「按需读取用户选中的本机文件字节」，
 * 而不是把几 G 的文件整个上传到服务器。
 *
 * ## 为什么必须有原生插件（2026-12-05）
 *
 * Web 的安全模型在 Android WebView 里同样成立：`<input type=file>` 拿到的只是一个
 * 不透明的 `File` 对象，**没有真实路径**。而「不上传原文件、就地解析」需要一个服务端
 * 能引用的稳定标识，所以必须由原生侧把 content URI 解析成可读的路径。
 *
 * 桌面端对应能力是 Electron 的 `webUtils.getPathForFile()`（配套的
 * `/desktop/get-path-for-file` IPC）。这里是它在 Android 上的等价物。
 *
 * ## 为什么不在这里做解析
 *
 * 解析（PDF 逐页渲染、PPT 提图、音视频抽帧）全部在服务端完成，**只有一份实现**。
 * 手机端只负责「给出字节」，避免两套解析逻辑漂移。服务端按 `local://<路径>`
 * 经设备网关下发 `read_chunk` 来取数据。
 *
 * ## 安全边界
 *
 * - 只能读取**用户主动通过文件选择器选中**的 URI（由前端把 URI 传进来）；
 * - 不做目录枚举、不提供写/删能力；
 * - 服务端侧还会把「该文件所在目录」登记为会话级授权根（带 TTL），双重限制。
 */
@CapacitorPlugin(
    name = "LocalFile",
    permissions = {
        // Android 13+ 走 SAF（Storage Access Framework），选中的文件自带读权限，
        // 不需要 READ_EXTERNAL_STORAGE；这里只声明相机等已由其它插件处理的权限占位，
        // 保持与既有配置一致即可（不额外申请宽泛存储权限，符合最小权限原则）。
    }
)
public class LocalFilePlugin extends Plugin {

    /**
     * 把前端拿到的 `File` 对应的 URI 解析成可读路径。
     *
     * 入参由 JS 侧通过 `getUriForFile()` 之外的途径提供：Android WebView 的
     * `File` 对象没有 `path`，但 Capacitor 的 `File` 会在 `webkitRelativePath`
     * 之外保留原始 URI（见 TS 侧 `LocalFile.resolvePath`）。
     *
     * 返回：`{ path, name, size }`；无法解析时 `path` 为空串（调用方退回上传链路）。
     */
    @PluginMethod
    public void resolvePath(PluginCall call) {
        String uriString = call.getString("uri", "");
        if (uriString == null || uriString.trim().isEmpty()) {
            call.reject("缺少文件 URI");
            return;
        }

        JSObject result = new JSObject();
        try {
            Uri uri = Uri.parse(uriString);
            ContentResolver resolver = getContext().getContentResolver();

            String displayName = null;
            long size = -1;

            // 1) 优先从 ContentResolver 查显示名与大小（SAF 的 content:// URI）
            if ("content".equals(uri.getScheme())) {
                try (Cursor cursor = resolver.query(uri, null, null, null, null)) {
                    if (cursor != null && cursor.moveToFirst()) {
                        int nameIndex = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                        if (nameIndex >= 0) {
                            displayName = cursor.getString(nameIndex);
                        }
                        int sizeIndex = cursor.getColumnIndex(OpenableColumns.SIZE);
                        if (sizeIndex >= 0 && !cursor.isNull(sizeIndex)) {
                            size = cursor.getLong(sizeIndex);
                        }
                    }
                }
            }

            // 2) 尝试把 URI 落到真实文件路径（file:// 或可映射的 content://）
            String realPath = resolveToRealPath(uri);

            result.put("uri", uriString);
            result.put("path", realPath == null ? "" : realPath);
            result.put("name", displayName == null ? "" : displayName);
            result.put("size", size);
            // 是否需要通过本插件读字节：有真实路径时服务端可经网关按路径拉；
            // 只有 content:// 且无法映射路径时，只能由 App 侧读字节后上传。
            result.put("needsUpload", realPath == null || realPath.isEmpty());
            call.resolve(result);
        } catch (Exception e) {
            call.reject("解析文件路径失败：" + e.getMessage(), e);
        }
    }

    /**
     * 读取文件的一个片段（分段读，避免 GB 级文件把内存打爆）。
     *
     * 入参：`{ uri, offset, length }`；返回 `{ data(base64), bytesRead, eof, size }`。
     *
     * 为什么由 App 读而不是服务端直读路径：Android 10+ 的 Scoped Storage 下，
     * 很多文件（如图库、下载目录）只有 `content://` URI 可访问，没有稳定文件路径。
     * 这类文件只能通过 ContentResolver 读字节——此方法是它们的唯一通道。
     */
    @PluginMethod
    public void readChunk(PluginCall call) {
        String uriString = call.getString("uri", "");
        int offset = call.getInt("offset", 0);
        int length = call.getInt("length", 8 * 1024 * 1024);
        if (uriString == null || uriString.trim().isEmpty()) {
            call.reject("缺少文件 URI");
            return;
        }
        if (length <= 0) length = 8 * 1024 * 1024;

        try {
            Uri uri = Uri.parse(uriString);
            ContentResolver resolver = getContext().getContentResolver();
            byte[] buffer = new byte[length];
            int bytesRead;

            try (java.io.InputStream input = resolver.openInputStream(uri)) {
                if (input == null) {
                    call.reject("无法打开文件");
                    return;
                }
                // 跳到指定偏移：InputStream.skip 可能一次跳不满，循环补齐
                long remainingSkip = Math.max(0, offset);
                while (remainingSkip > 0) {
                    long skipped = input.skip(remainingSkip);
                    if (skipped <= 0) break;
                    remainingSkip -= skipped;
                }
                bytesRead = input.read(buffer);
                if (bytesRead < 0) bytesRead = 0;
            }

            long totalSize = -1;
            try (Cursor cursor = resolver.query(uri, null, null, null, null)) {
                if (cursor != null && cursor.moveToFirst()) {
                    int sizeIndex = cursor.getColumnIndex(OpenableColumns.SIZE);
                    if (sizeIndex >= 0 && !cursor.isNull(sizeIndex)) {
                        totalSize = cursor.getLong(sizeIndex);
                    }
                }
            }

            JSObject result = new JSObject();
            result.put("data", Base64.encodeToString(buffer, 0, bytesRead, Base64.NO_WRAP));
            result.put("bytesRead", bytesRead);
            result.put("size", totalSize);
            result.put("eof", totalSize >= 0 ? (offset + bytesRead >= totalSize) : bytesRead < length);
            call.resolve(result);
        } catch (Exception e) {
            call.reject("分段读取失败：" + e.getMessage(), e);
        }
    }

    /**
     * 把 content:// 或 file:// URI 解析成真实文件路径；无法解析返回 null。
     *
     * Android 上可映射的情况有限（多为 `file://` 或 `MediaStore` 的 `_data` 列），
     * 解析不到就让调用方回退到「App 读字节」路径（readChunk）。
     */
    private String resolveToRealPath(Uri uri) {
        try {
            if ("file".equals(uri.getScheme())) {
                return uri.getPath();
            }
            if (!"content".equals(uri.getScheme())) {
                return null;
            }
            // MediaStore 等 provider 的 _data 列（Android 10 起多数场景已不可用，
            // 但外置存储上的普通文件仍可能命中）
            try (Cursor cursor = getContext().getContentResolver()
                    .query(uri, new String[]{"_data"}, null, null, null)) {
                if (cursor != null && cursor.moveToFirst()) {
                    int dataIndex = cursor.getColumnIndex("_data");
                    if (dataIndex >= 0) {
                        String path = cursor.getString(dataIndex);
                        if (path != null && !path.isEmpty() && new File(path).canRead()) {
                            return path;
                        }
                    }
                }
            }
        } catch (Exception ignored) {
            // 权限/Provider 不支持：按无法映射处理
        }
        return null;
    }
}
