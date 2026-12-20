"""引擎子进程已撤销。

本模块在 FCR2.0.2（core 2.1.0）的壳重构里被**删除**，这个文件只是"路标"：
它不提供任何实现，import 它会立刻得到下面这条中文错误。

新位置：``mixai.engine.providers``
原因：2.1.0 起不再有 `MixAI-Engine.exe` 这个独立进程，推理在服务进程内由
`ProviderManager` 直接管理 `llama-server`。

如果你是在读旧代码/旧文档时看到 ``from .server import ...``，那是 2.0.x 的结构，
在 2.1.0 里已经不存在了。
"""
raise ImportError(
    "引擎子进程已撤销：本模块已在 FCR2.0.2（core 2.1.0）删除，改用 mixai.engine.providers。"
    "详见 docs/ARCHITECTURE.md 的「单进程壳」一节。"
)
