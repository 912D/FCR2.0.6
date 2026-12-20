"""UI 形状模块已合并。

本模块在 FCR2.0.2（core 2.1.0）的壳重构里被**删除**，这个文件只是"路标"：
它不提供任何实现，import 它会立刻得到下面这条中文错误。

新位置：``mixai.ui_shapes``
原因：2.1.0 起 `adapter.py` 与 B 侧的界面形状合并为 `ui_shapes.py`，
且必须是唯一来源——旧壳里两份形状会漂移。

如果你是在读旧代码/旧文档时看到 ``from .adapter import ...``，那是 2.0.x 的结构，
在 2.1.0 里已经不存在了。
"""
raise ImportError(
    "UI 形状模块已合并：本模块已在 FCR2.0.2（core 2.1.0）删除，改用 mixai.ui_shapes。"
    "详见 docs/ARCHITECTURE.md 的「单进程壳」一节。"
)
