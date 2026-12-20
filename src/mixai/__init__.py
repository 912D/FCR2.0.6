"""MixAI 2.0 —— 内核 Python 包。

子包：
  contracts  契约层（唯一共享类型）
  pack       pack 目录装载与校验
  engine     会话管理 / 模型端口
  rpc        Content-Length 帧与 JSON-RPC 路由
"""
from __future__ import annotations

__all__ = ["contracts"]
