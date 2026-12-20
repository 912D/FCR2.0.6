"""引擎监管器已撤销。

本模块在 FCR2.0.2（core 2.1.0）的壳重构里被**删除**，这个文件只是"路标"：
它不提供任何实现，import 它会立刻得到下面这条中文错误。

新位置：``mixai.engine.manager``
原因：2.1.0 起引擎状态由一个 `ProviderManager` 统一持有（单进程），
不再需要跨进程的懒启动 + 崩溃重启逻辑。

如果你是在读旧代码/旧文档时看到 ``from .supervisor import ...``，那是 2.0.x 的结构，
在 2.1.0 里已经不存在了。
"""
raise ImportError(
    "引擎监管器已撤销：本模块已在 FCR2.0.2（core 2.1.0）删除，改用 mixai.engine.manager。"
    "详见 docs/ARCHITECTURE.md 的「单进程壳」一节。"
)
