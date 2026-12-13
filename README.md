# hppet_kernel

hppet 的 EasyTier 内核构建仓库。

本仓库负责编译 **EasyTier FFI 动态库**（`libeasytier_ffi.so`）和 **Android JNI 动态库**（`libeasytier_android_jni.so`），不包含 hppet 应用源码。

- FFI：`.github/workflows/build-ffi.yml`，发布 `ffi-<tag>` Release
- Android JNI：`.github/workflows/build-jni.yml`，发布 `kernel-<tag>` Release

hppet 的 Android 客户端从本仓库的 `kernel-*` Release 下载内核。

## 触发 FFI 构建

1. 打开 **Actions → Build EasyTier FFI → Run workflow**
2. 填入 EasyTier 的 tag，例如 `v2.7.1`
3. 构建完成后会自动创建 `ffi-<tag>` Release

## 触发 Android JNI 构建

1. 打开 **Actions → Build EasyTier JNI → Run workflow**
2. 填入 EasyTier 的 tag，例如 `v2.7.1`
3. 构建完成后会自动创建 `kernel-<tag>` Release

Android JNI 对 EasyTier 2.6.x 会在构建时静态合并 FFI，因此运行时不需要额外的 FFI sidecar；v2.7.x 仍使用对应的 JNI 构建。

## 实例事件回调补丁

`build-jni.yml` / `build-ffi.yml` 在构建 v2.7+ 内核时会先运行
`patches/apply_instance_events.py`，对官方
`easytier-contrib/easytier-ffi` 和 `easytier-contrib/easytier-android-jni` 源码打一个小补丁：

- FFI 新增 `set_instance_event_callback` / `subscribe_instance_events`；
- JNI 新增 `EasyTierJNI.setInstanceEventCallback` / `subscribeInstanceEvents`；
- 把 `GlobalCtxEvent` 里的 `ProxyCidrsUpdated`、`DhcpIpv4Changed`、`PeerAdded/Removed`
  等事件转发给 App。

不修改 EasyTier 核心 crate，只使用它公开的 `subscribe_native_instance_event` API。
v2.6.x 没有这些事件 API，构建时跳过补丁，App 自动回退到轮询。

当前矩阵：

- `arm64-v8a`
- `armeabi-v7a`
- `x86_64`

## Release 产物

### FFI

以 `ffi-v2.7.1` 为例，包含：

```text
libeasytier_ffi-arm64-v8a-v2.7.1.so
libeasytier_ffi-armeabi-v7a-v2.7.1.so
libeasytier_ffi-x86_64-v2.7.1.so
SHA256SUMS.txt
manifest.json
```

`manifest.json` 提供每个 ABI 的下载地址、SHA-256 和文件大小：

```json
{
  "version": "v2.7.1",
  "kind": "ffi",
  "repository": "xhaoh94/hppet_kernel",
  "assets": {
    "arm64-v8a": {
      "url": "https://github.com/xhaoh94/hppet_kernel/releases/download/ffi-v2.7.1/libeasytier_ffi-arm64-v8a-v2.7.1.so",
      "sha256": "...",
      "size": 12345678
    }
  }
}
```

### Android JNI

以 `kernel-v2.7.1` 为例，包含：

```text
libeasytier_android_jni-arm64-v8a-v2.7.1.so
libeasytier_android_jni-armeabi-v7a-v2.7.1.so
libeasytier_android_jni-x86_64-v2.7.1.so
SHA256SUMS.txt
manifest.json
```

`manifest.json` 中的下载地址指向本仓库的 `kernel-v2.7.1` Release。

## 说明

- FFI/JNI 源码来自 [EasyTier/EasyTier](https://github.com/EasyTier/EasyTier) 的 `easytier-contrib/easytier-ffi` 和 `easytier-contrib/easytier-android-jni`
- 构建使用 NDK 27.2.12479018，目标为 Android
- 产物为 LGPL-3.0 许可，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- 构建产物仅供 hppet 及兼容的 EasyTier FFI 调用方使用
- hppet App 的 v2.6.x JNI 会在自己的构建流程中静态链接 FFI，不依赖本仓库的运行时 sidecar

## License

本仓库的构建脚本使用 MIT 许可证，详见 [LICENSE](LICENSE)。EasyTier 及其 FFI 动态库遵循 LGPL-3.0。