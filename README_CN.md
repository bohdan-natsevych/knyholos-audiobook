<img width="475" height="467" alt="Alexandria Logo" src="https://github.com/user-attachments/assets/fa2c36d3-a5f3-49ab-9dfe-30933359dfbd" />

# Alexandria 有声书生成器

[English](README.md) | 中文

> **致新用户：** 感谢大家的关注！Alexandria 近期突然获得了大量关注，新用户涌入的速度远超预期。作为一个小型项目，我们可能无法及时回复每一个 Issue。在提交问题之前，请先仔细阅读本文档和 [Wiki](https://github.com/Finrandojin/alexandria-audiobook/wiki)，其中涵盖了大部分常见问题的解答。感谢大家的耐心与理解！

利用 AI 驱动的脚本标注和文本转语音技术，将任何书籍或小说转化为全配音有声书。内置 Qwen3-TTS 引擎，支持批量处理，并提供浏览器端编辑器，可逐行精调后导出。

## 本版本支持的功能

以下内容都在一台电脑上运行过（见[系统要求](#系统要求)）。**已测试**指：用真实模型运行，台词的文字与原书比对，音频片段经语音识别检查，成品文件由程序与台词比对。它并不表示有人完整听过：测试书籍中只有片段检查拿不准的几行被人听过。所有结果见 [qualification/results/](qualification/results/README.md)。

| 项目 | 选项 | 测试情况 |
|------|------|---------|
| 书籍语言 | 俄语、英语 | 每种语言两本短篇 |
| 旁白方式 | 单一旁白，或每个角色一个声音 | 各两本 |
| 克隆声音引擎 | Fish Audio Drama 3、Qwen3-TTS Base | Qwen 测过两种语言；Drama 3 测过俄语多角色书，单一旁白只用两段短文测过（俄语、英语各一段）；**没有用它做过英语书** |
| 声音来源 | 角色生成、自己提供的参考音频、只设计一次的声音、Qwen 预置声音 | 各至少一次 |
| 预置声音 | Aiden、Dylan、Eric、Ono_anna、Ryan、Serena、Sohee、Uncle_fu、Vivian | 每个声音两种语言各一句；Aiden 读了一本书 |
| 脚本审校 | 不审校、普通审校、上下文审校 | 普通审校用于一本英文书，上下文审校用于一本俄文书 |
| 书籍文件 | TXT、Markdown、EPUB | 每种至少一本 |
| 成品文件 | MP3、带章节的 M4B、Audacity ZIP | 与台词比对过；ZIP 未在 Audacity 中打开过 |
| 保存、取消、恢复 | 项目、取消、崩溃后重启 | 大部分使用模拟模型服务器（[G1](qualification/results/G1.md)、[G2](qualification/results/G2.md)、[G5](qualification/results/G5.md)） |
| 电脑 | Windows 10/11（在 11 上测试）、一块 12 GB NVIDIA GPU（RTX 3060）、48 GB 内存，由本地 notebook 启动 | |

### 本版本不提供的功能

- 英语和俄语以外的语言（包括中文和自动检测）、外部 Gradio TTS 服务器、LoRA 声音及其训练、逐行重新设计的声音（`design`）、数据集工具。页面不显示这些选项，API 会拒绝它们
- 指定了这些选项之一的 `config.json` 会被报告为无效；请检查设置并点击 **Save Configuration**
- 声音类型不可用的声音会保留在项目中，其卡片上会注明，直到您选择其他类型或别名，或由 **Generate Personas** 给该说话人生成新声音（日志会写明，之前做的备份里保留旧声音）。在此之前它的台词不会被渲染
- 不能在 AMD（ROCm）、Apple（MPS）或仅 CPU 上渲染
- 磁盘上已有的数据集和适配器会保留

### 本版本未测试

Pinokio、Google Colab、Kaggle、Docker、Linux、macOS、其他显卡、其他 LLM 和 LLM 服务器，以及应用内的声音设计（PyTorch）。

## 示例音频：[sample.mp3](https://github.com/user-attachments/files/25276110/sample.mp3)

## 截图

<img src="https://github.com/user-attachments/assets/874b5e30-56d2-4292-b754-4408fc53f5d6" width="30%"></img> <img src="https://github.com/user-attachments/assets/488cde02-6b93-47fa-874b-97a618ae482c" width="30%"></img> <img src="https://github.com/user-attachments/assets/4c0805a6-bb9d-42c1-a9ff-79bb29d0613c" width="30%"></img> <img src="https://github.com/user-attachments/assets/8e58a5bf-ed8f-4864-8545-1e3d9681b0cf" width="30%"></img> <img src="https://github.com/user-attachments/assets/531830da-8668-4189-a0dc-020e6661bfb6" width="30%"></img>

## 主要功能

### AI 驱动流水线
- **通过 API 使用 LLM** — 脚本、审校和角色描述来自 OpenAI 兼容服务器。已用 llama.cpp 测试；其他服务器和云端 API 未测试
- **自动脚本标注** — LLM 将文本解析为包含说话人、对话和 TTS 指令的 JSON 格式
- **LLM 脚本审校** — 可选的二次 LLM 校验，修复常见标注错误
- **角色生成** — LLM 分析脚本为每个角色创建声音描述，通过 VoiceDesign 生成参考音频并自动分配克隆声音 — 一键完成从脚本到全角色配音
- **说话人别名** — 将多个说话人名映射到同一声音（例如"年轻的艾琳娜" → "艾琳娜"），共享声音配置
- **智能分块** — 按说话人连续分组（最多 500 字符），保持自然语流
- **上下文保持** — 在分块间传递角色名单和最后几条脚本条目，确保角色和风格连贯

### 语音生成
- **内置 TTS 引擎** — Qwen3-TTS 在应用内运行，用于预置声音和 Qwen 克隆声音
- **克隆引擎** — 克隆声音由 Fish Audio Drama 3（单独的 audio.cpp 服务器）或内置的 Qwen3-TTS 渲染
- **支持的语言** — 英语和俄语
- **预置声音** — 9 种预训练声音，支持基于指令的情感/语调控制
- **声音克隆** — 用一段短参考音频及其转录文本克隆声音（Drama 3 最长 30 秒）
- **声音设计器** — 通过文字描述创建新声音（例如："温暖、低沉的男性声音，语调沉稳"）
- **批量处理** — Qwen 模型一次调用渲染多行

### Web UI 编辑器
- **简洁界面** — 5 步核心流水线（设置、脚本、声音、编辑器、结果）加高级工具（设计器）
- **分块编辑** — 编辑任意行的说话人、文本和指令
- **选择性重新生成** — 单独重新渲染某一分块
- **实时进度** — 所有操作的实时日志和状态跟踪
- **音频预览** — 单独播放或按顺序预览整本有声书

### 导出选项
- **合并有声书** — 包含所有声音和自然停顿的单个 MP3 文件
- **单独语音行** — 每行一个 WAV 文件，方便在 DAW 中编辑
- **Audacity 导出** — 一键导出 ZIP，包含按说话人分轨的 FLAC 文件、LOF 项目文件和标签
- **M4B 有声书** — 带章节标记的 M4B 格式（AAC），支持自动检测章节或逐块章节，适用于有声书播放器（本版本未测试任何播放器）

---

## 系统要求

本版本在一台电脑上测试过：

- Windows 11（Windows 10 应可运行，但未测试）
- 一块 12 GB 显存的 NVIDIA GPU（RTX 3060），驱动支持 CUDA 12.8
- 48 GB 内存：notebook 使用的 LLM（Qwen4-35B）占用最多 38 GB。单一旁白的书不需要 LLM
- notebook 内核使用 Python 3.10-3.12（在 VS Code 中）
- 磁盘空间：使用 Drama 3 的多角色书籍约需下载 70 GB，应用内的 Qwen 声音另需约 9 GB，再加 Python 环境
- 首次下载需要网络；使用网页界面时也需要（页面从网络加载样式）

### GPU 兼容性

| 硬件 | 状态 |
|------|------|
| NVIDIA 12 GB（RTX 3060），Windows | 已测试 |
| 其他 NVIDIA 显卡、Linux 上的 NVIDIA | 未测试 |
| AMD（ROCm）、Apple Silicon（MPS）、仅 CPU | 不可用：应用内的 Qwen 模型只在 NVIDIA GPU 上运行 |

---

## 安装

### 方式 A：本地 Notebook（Windows，一块 NVIDIA GPU）

这是经过测试的方式。

```bash
git clone --branch drama3 https://github.com/bohdan-natsevych/alexandria-audiobook.git
```

在 VS Code 中用 Python 3.10-3.12 内核打开 `alexandria_local_steps_run.ipynb`。运行 Step 1，首次运行 Step 2（安装应用）。Step 3 启动应用并在浏览器中打开；然后按 Step 4-10 在网页中逐步制作有声书。notebook 会安装并启动所需的 LLM 服务器（llama.cpp）、audio.cpp 服务器和应用。

### 方式 B：Pinokio（本版本未测试）

`install.js` 和 `start.js` 未随本版本运行过。原项目的 Pinokio 链接安装的是原项目，而不是本版本。请使用本地 notebook。

### 方式 C：Google Colab（本版本未测试）

[![在 Colab 中打开](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/bohdan-natsevych/alexandria-audiobook/blob/drama3/alexandria_colab_run.ipynb)

Colab notebook 的步骤和模型与本地 notebook 相同（Qwen4、Drama 3、Qwen3-TTS VoiceDesign），为此需要 High-RAM 运行时（Colab Pro）；在免费运行时上，请把 LLM 设为 Ollama 或云端 API，并会使用较小的 Drama 3 模型。建议的设置见 notebook 开头。未随本版本运行过。

### 方式 D：Kaggle（本版本未测试）

[在 Kaggle 中打开 notebook](https://kaggle.com/kernels/welcome?src=https://github.com/bohdan-natsevych/alexandria-audiobook/blob/drama3/alexandria_kaggle_run.ipynb)，加速器选择 **GPU T4 x2**。步骤和模型与本地 notebook 相同，网页通过公开的 Cloudflare 隧道打开；请先确认 Kaggle 的[可接受使用政策](https://www.kaggle.com/aup)允许您的用途。未随本版本运行过。

### 方式 E：Docker（本版本未测试）

见 [English README](README.md#option-e-docker-not-tested-in-this-release)。

---

## 首次启动 — 必读

如果你是第一次运行 Alexandria，请在操作前仔细阅读本节。

### 1. 必须先启动 LLM 服务器

Alexandria **不包含** LLM — 它通过 API 连接到外部 LLM。多角色书籍的脚本、审校和角色生成需要 LLM；单一旁白的书不需要。本地 notebook 会启动 llama.cpp（Qwen4-35B-A3B），这也是默认设置：

| 服务器 | 默认 URL | 已测试 |
|--------|---------|--------|
| llama.cpp（由 notebook 启动） | `http://127.0.0.1:8080/v1` | 是 |
| [LM Studio](https://lmstudio.ai/) | `http://localhost:1234/v1` | 否 |
| [Ollama](https://ollama.ai/) | `http://localhost:11434/v1` | 否 |
| [OpenAI API](https://platform.openai.com/) | `https://api.openai.com/v1` | 否 |

如果在点击"Generate Annotated Script"时 LLM 服务器未运行，生成将会失败，页面上的日志会说明原因。

### 2. 首次运行会下载模型

模型**不包含在安装中**：

- 应用内的 Qwen3-TTS 模型和 TinyASR（片段检查）首次使用时从 Hugging Face 下载，每个 Qwen 模型约 4 GB，TinyASR 约 33 MB
- 本地 notebook 在某一阶段需要时下载 LLM（约 35 GB）、Drama 3（约 25 GB）和声音设计模型（约 4 GB）
- 克隆声音默认使用 Fish Audio Drama 3，声音设计默认也在 audio.cpp 服务器上运行。**Alexandria 本身不安装也不启动这些服务器。** 本地 notebook 会做到
- 下载进度显示在应用控制台中（notebook：`.local_run/alexandria_server.log`）

> **提示：** 如果下载失败，请检查网络连接，重启应用再试 — 会从断点处继续下载。

> **中国大陆用户：** 如果 Hugging Face 下载缓慢或无法连接，请在启动应用前设置环境变量 `HF_ENDPOINT=https://hf-mirror.com`。如果遇到速率限制，可注册免费的 [Hugging Face 账号](https://huggingface.co/join) 并设置 `HF_TOKEN` 为你的访问令牌。

### 3. 首次渲染需要更长时间

启动后的第一次渲染要先加载模型。

### 4. 显存决定你能做什么

在测试用的 12 GB 显卡上，LLM、Drama 3 和声音设计模型无法同时装入。notebook 只启动每个阶段需要的服务器。显存不足时，请在设置标签页中降低 **Max Items/Batch**，并关闭其他占用 GPU 的程序。

### 5. 出问题时去哪里查看

网页会显示每个任务的日志。完整日志在应用文件夹的 `logs/<任务>_<时间>.log`；使用 notebook 时，服务器和应用的日志在 `.local_run/` 中。

---

## 快速入门

界面分为 **5 步核心流水线**（绿色标签页，带编号）和 **高级工具**（蓝色标签页，无编号）。只需核心流水线即可生成有声书。

### 核心流水线

**第 1 步 — 设置**
配置 LLM 连接和 TTS 引擎，至少需要：
- **LLM Base URL**：你的 LLM 服务器地址。默认 `http://127.0.0.1:8080/v1` 是 notebook 启动的 llama.cpp
- **LLM API Key**：你的 API 密钥（本地服务器使用 `local`）
- **LLM Model Name**：要使用的模型（默认 `qwen4-35b-a3b`）
- **Language**：书籍的语言，俄语（默认）或英语
- **Clone Voice Engine**：Fish Audio Drama 3（默认，需要单独的 audio.cpp 服务器）或 Qwen3-TTS（内置）
- 完成后点击 **Save Configuration**

**第 2 步 — 脚本**
- 使用文件选择器选取书籍文件（.txt、.md 或 .epub）— 选择后自动上传，EPUB 文件会自动转换为纯文本
- 点击 **Generate Annotated Script** — 将书籍发送给 LLM，分割为带有说话人标签和语音指令的标注块
- *（可选）* 如果生成的脚本有问题，点击 **Review Script** 或 **Contextual Review** — 运行二次 LLM 校验，修复说话人归属错误或格式问题
- **渲染前请在编辑器中检查说话人。** LLM 会把一些台词分给错误的说话人，应用的任何检查都发现不了（测试书中：一章俄语小说有 10.5% 的词，一篇英语短篇有 2%）
- 下方 **Projects** 中的 **Save Project** 可保存整个项目（脚本、声音、音频片段和设置），供以后打开；**Download Script** 将脚本行下载为 JSON

**第 3 步 — 声音**
脚本中检测到的每个角色都会有一张声音卡片。为每个说话人：
- 选择声音类型：Custom Voice（最简单）或 Voice Clone
- 使用 Custom Voice 时，从 9 个预设中选择（Ryan、Serena、Aiden 等），可选设置角色风格（例如"沉稳的旁白语调"）
- **生成角色** — 点击后 LLM 分析脚本，为每个角色创建声音描述、生成参考音频并自动分配克隆声音。切换"Advanced"可控制批量大小。这是为所有角色分配独特声音的最快方式
- **说话人别名** — 使用声音卡片上的"Alias of"下拉菜单将一个说话人映射到另一个角色的声音（例如将"年轻的艾琳娜"设为"艾琳娜"的别名）
- 更改自动保存 — 各类型详细说明参见 [Voice Types](https://github.com/Finrandojin/alexandria-audiobook/wiki/Voice-Types)

**第 4 步 — 编辑器**
- 点击 **Render Pending** 批量生成所有语音块的音频
- 点击单个语音块试听，或点击 **Play Sequence** 按顺序预览
- 可以内联编辑任何语音块的文本、说话人或指令，然后单独重新生成
- 满意后点击 **Merge All** 将所有内容合并为最终有声书

**第 5 步 — 结果**
- 在浏览器中试听完成的有声书
- 下载 MP3，导出 **M4B**（带章节标记），或点击 **Export to Audacity** 导出按说话人分轨的 FLAC 文件
- M4B 导出支持填写书名、作者、朗读者等元数据，并可嵌入封面图片

### 高级工具（可选）

- **设计器** — 通过文字描述创建新声音（例如"温和的年长女性，声音略带沙哑"）。保存后可在声音标签页中用作克隆参考

---

## 常见问题

### 脚本生成失败
- 确认 LLM 服务器正在运行且可访问
- 验证模型名称与已加载模型一致
- 尝试使用其他模型 — 某些模型在 JSON 输出方面表现不佳
- 思维链模型（DeepSeek-R1、GLM4 等）可能干扰 JSON 输出。如需使用，请在设置中的 **Banned Tokens** 字段添加 `<think>` 以禁用思考模式

### 模型下载失败或速度很慢
- 模型在首次使用时从 Hugging Face 下载
- **中国大陆用户**：设置环境变量 `HF_ENDPOINT=https://hf-mirror.com` 使用国内镜像
- 如遇速率限制，注册免费 [Hugging Face 账号](https://huggingface.co/join) 并设置 `HF_TOKEN`
- 下载中断后会自动续传 — 重启应用即可

### TTS 生成失败
- 查看页面上的渲染日志和应用日志
- 使用 Drama 3 克隆声音时，其服务器必须在运行：`GET /api/readiness?features=drama3` 可以检查
- 关闭其他占用 GPU 的程序
- 没有可用声音的说话人会在渲染前被拒绝，并给出原因。克隆声音请检查参考音频及其转录文本

### 生成速度慢
- 如果显存允许，增加 **Max Items/Batch**（批量大小）
- 使用 **Render Pending** 渲染，而不是逐行生成
- Windows 上请勿启用 **Compile Codec**（它需要 Triton，Windows 版 PyTorch 没有）

### 显存不足 / OOM 错误
- 在设置中降低 **Max Items/Batch**（批量大小，特别是使用克隆声音且参考音频较长时）
- 关闭其他 GPU 密集型应用程序

### MP3 或 M4B 导出失败
ffmpeg 需要 `libmp3lame` 和 `aac` 编码器。Windows 上 Conda 自带的 ffmpeg 常缺少前者；notebook 的 Step 2 会安装包含两者的版本。`GET /api/readiness?features=export` 可以检查。

---

## LLM 模型

已测试：llama.cpp 上的 **Qwen4-35B-A3B**（Unsloth UD-Q4_K_M），关闭思考模式，即 notebook 启动的方式。非思维链模型效果最佳。以下模型本版本未测试：

- **Qwen3-next**（80B-A3B-instruct）
- **Gemma3**（27B）
- **Qwen2.5**、**Qwen3**（非思维链变体）
- **Llama 3.1/3.2**
- **Mistral/Mixtral**

---

## 更多文档

完整文档请参阅：
- [English README](README.md) — 本文档没有的内容（脚本审校与文本校对细节、性能数据、API 参考、项目结构等）请见英文版
- [Wiki](https://github.com/Finrandojin/alexandria-audiobook/wiki) — 详细指南：声音类型、批量生成等

## 致谢

- [Ayush Naphade](https://github.com/aayushnaphade) — 角色生成、说话人别名解析和上下文脚本审校功能（[PR #42](https://github.com/Finrandojin/alexandria-audiobook/pull/42)）。欢迎访问他的项目 [Lily](https://lily.rayoneai.in/)！
- [Michii](https://github.com/on22s) — 系统健康仪表板，实时GPU/磁盘监控（[PR #45](https://github.com/Finrandojin/alexandria-audiobook/pull/45)）

## 许可证

MIT
