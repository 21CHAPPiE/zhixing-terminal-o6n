# 来源与许可记录

本项目基于 https://github.com/21CHAPPiE/Multimodal-Smart-Collaborative-Interaction-System 移植到 Radxa Orion O6N。原项目 MIT 声明逐字保存在 `LICENSES/UPSTREAM-MIT.txt`。本仓库采用 Apache License 2.0，完整条款见根目录 `LICENSE`；保留上游 MIT 声明及第三方独立许可。

MediaPipe、sherpa-onnx、Vue、Cesium、CIX SDK 及各自传递依赖保留其上游许可。安装脚本使用上游发布包，不把本仓库的许可证套用于第三方代码或权重。`apps/guxian_vue/public/hydro_pet/` 的 WebM 是界面动画素材（AI 生成），属于继承的 UI 资源，不是用户录音录像。

模型来源与下载校验见 README“模型”一节。Zipformer standard 发布包未提供可核实的权重许可文件，本仓库不分发该权重；small 上游模型卡声明 Apache-2.0；Paraformer 包内 LICENSE 与模型条款同时保留。官方 CIX Model Hub 的代码许可、模型权重许可和 EULA 必须分别查阅。`src/dataset/models/gesture_current.npz` 是运行必需的小型 SVM 分类器权重，不附原始手势样本。
