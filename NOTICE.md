# 第三方组件与来源说明（NOTICE）

本仓库（MixAI 2.0 / FCR 2.0）自身代码以 MIT 协议发布（见 LICENSE）。
下列第三方组件不改变其原有授权，仅在此说明来源与许可，便于再分发时保留归属。

## 1. Qwen3.5-0.8B（语言模型）

- 名称：Qwen3.5-0.8B
- 权利人：阿里巴巴通义千问团队（Qwen Team, Alibaba Cloud）
- 许可：Apache License 2.0
- 来源：https://huggingface.co/Qwen/Qwen3.5-0.8B
- 本仓库不包含模型权重，仅通过 `scripts/fetch-model.ps1` 按固定 SHA-256 下载。

## 2. Qwen3.5-0.8B 的 GGUF 量化（Q8_0）

- 名称：qwen3.5-0.8b-Q8_0.gguf
- 量化来源：ggml-org/Qwen3.5-0.8B-GGUF（镜像：https://hf-mirror.com/ggml-org/Qwen3.5-0.8B-GGUF）
- 许可：Apache License 2.0（与上游模型一致）
- 固定指纹：SHA-256 `49738991d8d1441056f9048043a518bf61ff8c83bb51eed9b621358f7797da30`，833,590,240 字节

## 3. llama.cpp（推理后端）

- 名称：llama.cpp / llama-server
- 权利人：ggml-org 及贡献者
- 许可：MIT License
- 来源：https://github.com/ggml-org/llama.cpp
- 本仓库使用的构建：tag `b12864`，commit `2924a0e26`，资产 `llama-b12864-bin-win-cpu-x64.zip`
- 本仓库不包含该二进制，`scripts/fetch-llama.ps1` 会从官方 Release 下载并解压到 `tools/llama/`。

## 4. 运行时依赖

- Python 3.10+：PSF License 2.0（https://www.python.org/）
- NumPy：BSD 3-Clause License（https://numpy.org/）

## 5. 科学训练营（sci-camp）内容包声明

`packs/sci-camp` 是**作者个人的学习成果**：作者学习了公开的科学智能/科研方法课程与公开文献后，
自行整理出字段体系、失败模式清单与规则实现。它：

- 不是任何训练营、主办方或课程的官方产物；
- 未获得、也不声称获得相关主办方的授权、认证或背书；
- 与“磐石·科学智能实训营”等公开活动**没有隶属或合作关系**，仅作为学习素材被参考；
- 其中的规则文本、阈值、字段命名与结论均由作者独立编写，文责由作者自负。

如需引用本内容包，请注明「MixAI 2.0 sci-camp 内容包（作者学习整理）」，不要表述为训练营官方材料。

## 6. Qwen3.5-4B（4B 母体，DLC）

- 名称：Qwen3.5-4B（GGUF 量化 Q4_K_M，文件 `qwen3.5-4b-Q4_K_M.gguf`，3.03 GB）
- 权利人：阿里巴巴通义千问团队（Qwen Team, Alibaba Cloud）
- 许可：Apache License 2.0（与上游一致）
- 来源：https://huggingface.co/Qwen/Qwen3.5-4B
- 本仓库不包含权重，仅在 `dlc/qwen4b/` 提供清单与指纹。

## 7. pypdf（读文档：PDF 文本层解析）

- 名称：pypdf 6.21.4（纯 Python；随成品的内嵌 runtime 分发，本仓库源码不包含第三方包）
- 许可：BSD-3-Clause
- 来源：https://github.com/py-pdf/pypdf
- 用途：仅用于中读取 PDF 文本层；不改写 PDF。

## 8. 说明

- 上述第三方组件不改变其原有授权；本仓库自身代码为 MIT。
- 本仓库不含模型权重与 llama.cpp 二进制；请按各项目页面获取并遵守其许可。