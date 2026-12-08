# 第三方组件声明

本仓库构建并分发 EasyTier 的 FFI 动态库。

## EasyTier

- 项目主页：https://github.com/EasyTier/EasyTier
- 源码路径：`easytier-contrib/easytier-ffi`
- 许可证：GNU Lesser General Public License v3.0（LGPL-3.0）
- 使用方式：从官方源码构建 `libeasytier_ffi.so`，未修改 EasyTier 源代码
- 源码获取：https://github.com/EasyTier/EasyTier
- 许可证全文：[LICENSE-EasyTier.txt](LICENSE-EasyTier.txt)

构建时使用 GitHub Actions 临时 checkout 对应 tag 的 EasyTier 源码。
如需替换或重新链接该动态库，可自行构建对应 ABI 的 `libeasytier_ffi.so`。