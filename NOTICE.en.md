# Third-party components and attribution notice (NOTICE)

> English translation of [NOTICE.md](NOTICE.md); the Chinese original prevails if wording differs.

This repository's own code (MixAI 2.0 / FCR 2.0) is released under the MIT License (see LICENSE).
The third-party components below retain their original licenses; their sources and licenses are described here only to make attribution easy to preserve when redistributing.

## 1. Qwen3.5-0.8B (language model)

- Name: Qwen3.5-0.8B
- Rights holder: 阿里巴巴通义千问团队 (Qwen Team, Alibaba Cloud)
- License: Apache License 2.0
- Source: https://huggingface.co/Qwen/Qwen3.5-0.8B
- This repository does not include the model weights; they are downloaded via `scripts/fetch-model.ps1` against a fixed SHA-256.

## 2. GGUF quantization of Qwen3.5-0.8B (Q8_0)

- Name: qwen3.5-0.8b-Q8_0.gguf
- Quantization source: ggml-org/Qwen3.5-0.8B-GGUF (mirror: https://hf-mirror.com/ggml-org/Qwen3.5-0.8B-GGUF)
- License: Apache License 2.0 (same as the upstream model)
- Pinned fingerprint: SHA-256 `49738991d8d1441056f9048043a518bf61ff8c83bb51eed9b621358f7797da30`, 833,590,240 bytes

## 3. llama.cpp (inference backend)

- Name: llama.cpp / llama-server
- Rights holder: ggml-org and contributors
- License: MIT License
- Source: https://github.com/ggml-org/llama.cpp
- Build used by this repository: tag `b12864`, commit `2924a0e26`, asset `llama-b12864-bin-win-cpu-x64.zip`
- This repository does not include that binary; `scripts/fetch-llama.ps1` downloads it from the official Release and extracts it to `tools/llama/`.

## 4. Runtime dependencies

- Python 3.10+: PSF License 2.0 (https://www.python.org/)
- NumPy: BSD 3-Clause License (https://numpy.org/)

## 5. Science camp (sci-camp) content-pack statement

`packs/sci-camp` is **the author's personal learning output**: after studying public science-intelligence / research-method courses and public literature, the author independently compiled the field system, the failure-mode list, and the rule implementation. It:

- is not an official product of any camp, organizer, or course;
- has not obtained, and does not claim to have obtained, authorization, certification, or endorsement from the relevant organizers;
- **has no affiliation or cooperative relationship** with public activities such as "磐石·科学智能实训营"; it was consulted only as study material;
- the rule text, thresholds, field naming, and conclusions in it were all written independently by the author, who bears sole responsibility for the content.

If you cite this content pack, please use the attribution "MixAI 2.0 sci-camp 内容包（作者学习整理）" (MixAI 2.0 sci-camp content pack, compiled by the author while learning), and do not describe it as official camp material.

## 6. Qwen3.5-4B (4B base model, DLC)

- Name: Qwen3.5-4B (GGUF quantization Q4_K_M, file `qwen3.5-4b-Q4_K_M.gguf`, 3.03 GB)
- Rights holder: 阿里巴巴通义千问团队 (Qwen Team, Alibaba Cloud)
- License: Apache License 2.0 (same as upstream)
- Source: https://huggingface.co/Qwen/Qwen3.5-4B
- This repository does not include the weights; it only provides a manifest and fingerprint in `dlc/qwen4b/`.

## 7. pypdf ("Read document": PDF text-layer parsing)

- Name: pypdf 6.21.4 (pure Python; distributed with the deliverable's embedded runtime; this repository's source does not include third-party packages)
- License: BSD-3-Clause
- Source: https://github.com/py-pdf/pypdf
- Purpose: used only to read the PDF text layer; it does not modify PDFs.

## 8. Notes

- The third-party components above retain their original licenses; this repository's own code is MIT.
- This repository does not contain model weights or llama.cpp binaries; please obtain them from the respective project pages and comply with their licenses.
