"""命名管道已撤销。

FCR2.0.2（core 2.1.0）是单进程壳，不再有 A/B 之间的命名管道，
`mixai.rpc` 整包删除。推理状态见 `mixai.engine.manager`。
"""
raise ImportError("mixai.rpc 已在 FCR2.0.2（core 2.1.0）删除：单进程壳没有命名管道。")
