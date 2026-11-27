# 知行终端 · O6N

知行终端是运行在此芯 P1（Radxa Orion O6N）上的多模态交互终端：隔空手势、本地流式中文语音识别、云端大模型意图解析，再经动作白名单、参数校验和人工确认后执行业务操作，支持取消、纠正和撤销最近一步操作。界面分为板载触摸屏上的终端页和笔记本浏览器中的业务大屏。项目由 [Multimodal-Smart-Collaborative-Interaction-System](https://github.com/21CHAPPiE/Multimodal-Smart-Collaborative-Interaction-System) 移植而来。

- 智能体以**白名单工具调用**为主：一句话最多拆成 3 步依次执行（每步单独校验和确认），同一终端保留最近 6 轮的文字对话记忆；两项均可通过 `AGENT_PLAN_ENABLED` / `AGENT_MEMORY_ENABLED` 关闭。
- 生产视觉使用 **CPU MediaPipe**；CIX NPU 只做并行验证，不触发任何动作。
- **本地流式识别模式下，不向云端大模型上传原始音视频；大模型只接收识别文字和页面上下文。** 音频经浏览器转送本地识别服务，远程浏览器会使音频经过局域网。讯飞云端识别是可选功能，默认关闭。

技术细节与实测数据见[技术白皮书](docs/whitepaper/知行终端技术白皮书.md)。

## 硬件清单

| 设备 | 用途 |
|---|---|
| Radxa Orion O6N / 此芯 P1 | ARM64 主机，运行全部服务 |
| USB UVC 摄像头 | 手势输入；设备节点按本机枚举确认（`ls -l /dev/video*`） |
| ReSpeaker XVF3800 | USB 麦克风与扬声器输出；48 kHz、双声道、16 位采集，取第一声道（ALSA 名称 `C48K2Ch`） |
| HDMI 触摸屏 | 全屏显示终端页，负责收音和播报 |
| 笔记本电脑 | 浏览器打开业务大屏，不运行任何服务 |

## 系统环境

Debian 12、aarch64、Python 3.11、Node.js 22、npm 10、uv 0.9.5。主环境固定 MediaPipe 0.10.15、NumPy 1.26.4、OpenCV 4.10.0.84；流式识别使用独立的 sherpa-onnx 2.0.0 环境。各环境由哈希锁文件（`requirements-o6n-*.lock`）固定，不能混装。

系统需已有 `python3`、`python3-pip`、`git`、`node`、`npm`、`curl`、`sha256sum`、`dpkg-deb`、`ss`，以及板卡 BSP 的图形与 ALSA 运行库。安装脚本只在项目目录内安装依赖（PortAudio 解包到 `.tools/runtime-libs`），不安装驱动、不修改系统 Python、NPU SDK 或系统服务。

## 安装

```bash
git clone https://github.com/21CHAPPiE/zhixing-terminal-o6n.git
cd zhixing-terminal-o6n
bash scripts/deploy_o6n.sh --software-only     # 加 --with-models 会同时下载流式识别模型
```

脚本安装固定版本的 uv，按哈希锁建立主环境（`.venv`）和流式识别环境（`.tools/streaming-asr/venv`），解包 PortAudio，用 npm 锁安装 Web SDK 和前端，执行类型检查、构建终端页并做软件检查。它不启动服务、不监听端口，也不打开摄像头、麦克风或 NPU。首次运行需联网访问 PyPI、Debian 和 npm 官方源。

## 模型

所有模型下载前固定来源与 SHA256，下载后重新校验，权重只保存在 `.tools/`，不进入 Git。

| 模型 | 下载与校验 | 用途 |
|---|---|---|
| Zipformer 流式识别 standard / small / Paraformer | `python3 scripts/download_streaming_asr_models.py standard`（清单：`config/models/streaming-asr-models.json`） | 默认 standard；small 为显式回退；Paraformer 需独立环境 |
| Melo 语音合成（可选 Qwen3-ASR / Qwen3-TTS） | `.tools/speech/venv/bin/python scripts/download_o6n_speech_models.py melo`（`asr` / `tts` / `all` 可选） | 板载语音播报，需要下文的语音环境 |
| MediaPipe 手掌检测 / 手部关键点 | 随锁定的 MediaPipe wheel 安装 | 生产手势识别 |
| SVM 手势分类器 | 仓库内 `src/dataset/models/gesture_current.npz` | 手势分类（小型运行权重，不含原始样本） |
| CIX YOLOv8n / handpose | `python3 scripts/download_o6n_vision_models.py handpose`（清单：`config/models/vision-models.json`） | 仅 NPU 并行验证，可不下载 |

Zipformer standard 发布包未附可核实的权重许可文件，本仓库不分发该权重；各模型许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

### 语音播报环境（一键启动需要）

```bash
.tools/uv-0.9.5/bin/uv venv --python /usr/bin/python3 .tools/speech/venv
.tools/uv-0.9.5/bin/uv pip sync --python .tools/speech/venv/bin/python --only-binary :all: \
  --require-hashes --index-url https://pypi.org/simple requirements-o6n-speech.lock
.tools/speech/venv/bin/python scripts/download_o6n_speech_models.py melo
```

## NPU 工具（x86 编译与量化分析）

以下脚本用于此芯 NPU 的模型编译与量化误差分析，不参与生产链路；编译步骤在 x86_64 机器上运行（Python 3.10 + CixBuilder 6.1.3407.2，纯 CPU），开发板只运行编译好的 CIX 模型。方法与实测结果见白皮书第 3.4 节和第 6 章。

- **x86 编译流水线**：`scripts/phase14_x86_compile.py` 校验 CixBuilder 版本后，对任务包 `cfg/v*.cfg` 中的每个变体运行 `cixbuild`，逐个记录日志并收集 `.cix` 产物：`python3 scripts/phase14_x86_compile.py --package <任务包目录> --out <输出目录>`。校准集由 `scripts/phase14_build_landmark_calibration.py --calibration-video <视频> --out <目录>`（MediaPipe 手部关键点模型，取自原生 ROI 裁剪）和 `scripts/phase14_build_calibration.py --sources <目录> --evaluation <目录> --out <目录>`（官方 handpose）生成；`scripts/prepare_o6n_handpose_handoff.py --hub <CIX Model Hub 目录>` 准备 handpose 的可移植编译包。
- **逐层误差定位**：`scripts/phase14_midterm_layers.py` 用同一批输入分别运行浮点 IR 与量化 IR，按节点逐一比较余弦相似度、相对 L2 误差、极值与截断比例，并给出第一个余弦低于 0.99 的层：`python3 scripts/phase14_midterm_layers.py --old <工作目录> --out <输出目录> --float-txt <浮点IR.txt> --float-bin <浮点IR.bin> --quant-txt <量化IR.txt> --quant-bin <量化IR.bin> --data <输入.npy> --label <标签.npy>`。
- **固定量化范围逐项验证（S0–S3）**：`scripts/phase14_fixed_range_sweep.py` 在浮点 IR 副本中依次为输入、presence、handedness 写入 `layer_top_range=[[0.0,1.0]]` 并配置 `in_ir` 校准策略，生成每组只多固定一个节点的 S0–S3 编译任务；各组在 x86 上编译后，在开发板上用同一批输入与 FP32 参考比较关键点偏差、概率输出一致数和输入截断比例（白皮书第 6.2 节）。`prepare` 中的数据路径填编译机上的路径：`python3 scripts/phase14_fixed_range_sweep.py prepare --float-ir <浮点IR.txt> --out <任务包> --bin <浮点IR.bin> --calibration-data <校准集.npy> --evaluation-data <评估输入.npy> --label <标签.npy>`，随后依次运行 `compile --package <任务包> --stage S1_input_fixed`（x86）、`reference --onnx <模型.onnx> --inputs <评估输入.npy> --out <参考.npz>`、`evaluate --cix <该组.cix> --inputs <评估输入.npy> --reference <参考.npz> --out <结果目录>/S1_input_fixed`（开发板）和 `summarize <结果目录>/S*.json`。
- **用调试版 CIX 读取板端中间层**：`scripts/phase14_debug_cix_probe.py` 在量化 IR 副本中把目标层的输出追加到 `output_tensors`（层定义和量化权重不变），在 x86 上直接用 `cixgb` + `cixpack` 编译出调试版 CIX（不重新校准）；板端把新增输出当作普通输出读取，逐样本核对原有输出不变，并可与 `phase14_midterm_layers.py` 导出的 Optimizer 张量逐值比较（白皮书第 6.4 节）：`python3 scripts/phase14_debug_cix_probe.py prepare --quant-ir <量化IR.txt> --quant-bin <量化IR.bin> --layer-id 1 --out <调试包>`，随后 `build --package <调试包>`（x86）和 `read --original-cix <原模型.cix> --debug-cix <调试包>/debug.cix --provenance <调试包>/PROVENANCE.json --inputs <输入.npy> --reference-dir <Optimizer输出>/tensors --out <结果目录>`（开发板）。
- **MediaPipe 手部模型的 NPU 适配**：`scripts/phase14_validate_mediapipe_onnx.py --tflite <模型.tflite> --onnx <模型.onnx> --inputs <输入> --mapping <输出对应表> --out <目录>` 在 x86 上逐输出核对 TFLite 与转换后的 ONNX；板端由 `src/vision_npu/`（libnoe 推理封装 `noe.py`、ROI 适配 `handpose.py`）加载 CIX，`scripts/phase14_validate_independent_hands.py --out <目录>` 和 `scripts/phase14_t1_segment_gates.py --trace <轨迹> --out <目录>` 对比 CPU 与 NPU 的逐段一致性，只做并行验证。

需要官方 CIX Model Hub 的脚本（`prepare_o6n_handpose_handoff.py`、`benchmark_o6n_vision.py model`）通过 `--hub <目录>` 或环境变量 `CIX_MODEL_HUB` 指定本地检出目录，默认为空，未指定时脚本会直接报错退出。`phase14_fixed_range_sweep.py` 和 `phase14_debug_cix_probe.py` 的所有路径都由命令行给出、没有默认值，输出目录已存在时拒绝覆盖；各子命令用 `--help` 查看输入、输出和运行环境（板端子命令需要 `/dev/aipu` 与 libnoe，x86 子命令需要 PATH 中有 CixBuilder 的 `cixopt`/`cixgb`/`cixpack`）。

## 配置

### 后端（项目根目录 `.env`）

复制 [`.env.example`](.env.example) 为 `.env`（已被忽略，权限建议 `600`），在本机编辑器中填写，不要把值写进命令行或 Git：

| 变量 | 说明 |
|---|---|
| `CHAT_PROVIDER` | `deepseek`（默认）或 `claude` |
| `DEEPSEEK_AUTH_TOKEN` / `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` | DeepSeek 凭据、接口地址（如 `https://api.deepseek.com/anthropic`）与模型名 |
| `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_BASE_URL` / `CLAUDE_MODEL` | 使用 Claude 时的对应变量 |
| `INTENT_LLM_TIMEOUT_S` / `INTENT_LLM_MAX_RETRIES` | 可选：意图解析的大模型调用超时（默认 15 秒）与最多重试次数（默认 1） |

缺少凭据时手势和语音识别仍可运行，大模型意图解析会给出明确的失败提示。

### 前端构建（`apps/guxian_vue/.env.local`）

复制 [`apps/guxian_vue/.env.example`](apps/guxian_vue/.env.example) 为 `apps/guxian_vue/.env.local`（已被忽略），或在构建命令前导出同名变量：

| 变量 | 说明 |
|---|---|
| `VUE_APP_CESIUM_ION_TOKEN` | 业务大屏地图的 Cesium ion 访问令牌。用自己的账号在 <https://ion.cesium.com/tokens> 创建，建议只给 `assets:read` 权限并限定允许的域名。令牌会写入浏览器包，只能使用可以公开到浏览器的受限令牌；留空时地图底图不可用，其余功能照常。仓库源码不含任何令牌。 |
| `VUE_APP_ASSISTANT_WS_URL` | 保持留空：生产构建按页面地址推导助手通道。 |

### 构建前端

```bash
NODE_OPTIONS=--openssl-legacy-provider npm --prefix apps/guxian_vue run build:terminal   # 终端页 -> dist-terminal/（8080）
NODE_OPTIONS=--openssl-legacy-provider npm --prefix apps/guxian_vue run build            # 业务大屏 -> dist/（8090）
```

业务大屏构建会清空所有服务商凭据变量，并在构建后检查浏览器包里没有服务商密钥。构建产物不进入 Git。

## 一键启动

所有服务都在 O6N 上运行，笔记本只用浏览器访问：

```bash
scripts/start_all.sh            # 前台运行；Ctrl+C 停止全部
scripts/start_all.sh --detach   # 后台运行
scripts/stop_all.sh             # 只停止 start_all.sh 记录的进程组（logs/demo/pids）
```

可选参数：`--camera N`（默认 3，换设备或重启后先确认）、`--no-kiosk`、`--no-business`、`--skip-device-check`。

**前提**：已完成安装并下载 standard 流式识别模型；已建立语音播报环境并下载 Melo 模型；已构建终端页（需要业务大屏时再构建 `dist/`，缺少时跳过 8090）；根目录 `.env` 已填写；摄像头和 ReSpeaker 已连接。任何一项缺失，对应的健康检查会失败：前台模式停止全部服务，`--detach` 模式只给出警告。

**启动顺序**：流式语音识别 `8769` → 后端主进程（手势、任务执行、控制 WS `8770`、音频 WS `8771`）与终端 Web 服务 `8080` → 业务大屏 `8090` → HDMI 全屏终端页。端口被其他进程占用时只报告，不会结束对方进程；没接显示器或屏幕上没有登录桌面时跳过全屏步骤。

- **地址**：业务大屏 `http://<板子IP>:8090/guxian/`，终端页 `http://<板子IP>:8080/guxian/`。前端连接后端的地址都由页面地址推导，没有写死 IP。
- **语音主控**：只有一个页面负责麦克风和播报，默认是 HDMI 屏上的终端页；其他页面只显示结果。没接屏幕时，在笔记本页面地址后加 `?voice=owner` 接管，例如 `http://<板子IP>:8090/guxian/?voice=owner`。
- **业务大屏悬浮球**：右下角悬浮球同步显示终端页的语音状态（正在听 / 正在思考 / 正在播报 / 等待确认），只做显示。
- **确认流程**：写操作先显示确认卡，说“继续”执行、说“取消”放弃；30 秒未确认会自动取消并提示，不会执行。等待确认时说“不对，……”会先取消待确认的任务，再把后半句当作新的请求。控制词只认整句，普通句子里出现这些字不会触发。
- **触摸屏**：终端页“设备状态 / Wi‑Fi 管理 / 触摸输入”三张卡片可点击；屏幕键盘输入与语音识别文字走同一条处理路径（同样经过白名单、参数校验和确认）。启动器设置 `WIFI_MANAGEMENT_ENABLED=false`，Wi‑Fi 面板只显示状态，不修改网络。
- **连接诊断**：业务大屏左下角的“连接诊断”默认隐藏，地址后加 `?debug=1` 才显示。
- **日志**：每次启动写到 `logs/demo/run-<时间戳>/`，最新一次为 `logs/demo/latest`；日志中的密钥替换为 `[REDACTED]`。

## 手动启动（不用一键脚本）

```bash
# 终端 A：流式语音识别
bash scripts/streaming_asr.sh --model standard --port 8769
# 终端 B：后端 + 终端页（确认实际摄像头节点）
./start.sh --web --camera 3
```

本机访问 `http://127.0.0.1:8080/guxian/`；需要局域网访问时用 `WEB_HOST=0.0.0.0 ./start.sh --web --camera 3`，再访问 `http://<板子IP>:8080/guxian/`。只运行后端可用 `./start.sh --backend --camera 3`。板载播报需另外设置 `O6N_LOCAL_SPEECH=1`、`O6N_TTS_BACKEND=melo`、`O6N_STREAMING_TTS=1` 和 `O6N_TTS_DEVICE`（如 `plughw:C48K2Ch,0`）。

终端页只负责输入和反馈；五个业务动作由连接同一后端的业务大屏注册执行。洪水淹没分析需要另行接入的水文模型服务，未接入时该动作会明确失败。

## 讯飞云端识别（可选，默认关闭）

默认构建不会发起讯飞签名请求，也不发送云端识别音频；本地识别不可用时不会自动切换。确需使用时，自行准备兼容的服务端签名网关并显式构建：

```bash
VUE_APP_ENABLE_XFYUN_CLOUD_ASR=true \
  NODE_OPTIONS=--openssl-legacy-provider npm --prefix apps/guxian_vue run build:terminal
```

该模式会向讯飞上传音频；所有服务商凭据只能保存在服务端，不能进入浏览器。

## 测试

```bash
./start.sh --check                    # 依赖与构建检查 + Python/JS 单元与契约测试（不联网、不访问设备）
node scripts/test_o6n_frontend.mjs    # 前端与 SDK 测试
```

完整的 Python 测试（`*_live` 需要真实模型或设备，这里排除）：

```bash
source scripts/o6n_env.sh && python -m pytest -q tests \
  --ignore=tests/test_local_speech_live.py --ignore=tests/test_streaming_asr_live.py \
  --ignore=tests/test_vision_pipeline_live.py
```

少数测试检查的是原项目中不随本仓库发布的组件（API 网关、Windows 部署脚本、手势数据采集工具等），这些组件不存在时会自动跳过，并在跳过原因中写明。

## 常见问题

- **模块或 PortAudio 缺失**：先完成安装，并 `source scripts/o6n_env.sh`。
- **Node/OpenSSL 构建报错**：使用 `NODE_OPTIONS=--openssl-legacy-provider`；保留锁文件，不要整体升级依赖。
- **端口被占用**：启动器不会结束其他进程，请先停止占用端口的程序。
- **语音识别未就绪**：检查模型下载与 8769 服务；不会自动回退到讯飞。
- **有文字、没有动作**：只有最终识别结果会执行；检查 `.env`、页面上下文和业务大屏是否已连接。
- **摄像头节点不同**：用 `ls -l /dev/video*` 确认后通过 `--camera N` 指定。

## 目录结构

```text
src/assistant_runtime/   意图解析、白名单、上下文、确认、任务、撤销
src/streaming_asr/       CPU 流式语音识别服务
src/local_speech/        本地语音合成与文件识别
src/gesture_*            CPU MediaPipe 手势识别、分类与跟踪
src/dataset/models/      小型 SVM 手势分类器权重
src/vision_npu/          NPU 并行验证封装
apps/web_manager/        终端页与业务大屏的本地 HTTP / WS 服务
apps/cloud_relay/        后端控制 WebSocket 服务
apps/guxian_vue/         终端页与业务大屏前端
apps/pc_driver/          大模型调用
packages/                协议定义与 Web SDK
schemas/                 业务动作目录与参数 Schema
config/                  运行配置与模型下载清单
scripts/                 安装、启动、检查、模型下载与诊断脚本
tests/                   单元、契约与可选实测测试
docs/whitepaper/         技术白皮书
```

## 许可证

本项目采用 [Apache License 2.0](LICENSE)。原项目的 MIT 声明保留在 [LICENSES/UPSTREAM-MIT.txt](LICENSES/UPSTREAM-MIT.txt)；第三方组件、模型和素材的许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
