# Web Management Interface

基于 FastAPI 的 Web 管理界面，提供与 Qt GUI 相同的功能，可在浏览器中管理多模态协同系统。

## 目录结构

```
web_manager/
├── server.py          # FastAPI 后端 + WebSocket 代理
├── config.py          # 配置项
├── requirements.txt   # Python 依赖
├── static/
│   ├── index.html     # 前端页面
│   ├── style.css      # 样式
│   └── app.js         # 前端逻辑
└── README.md
```

## 功能

- 📊 **系统状态**：实时查看连接状态、连接模式、语音状态
- 📡 **设备发现**：触发 UDP 扫描，查看已发现设备列表
- 🔗 **连接管理**：切换本地直连 / 云端中继，动态更新目标 IP
- 🎤 **语音对话**：启动/停止语音对话，查看对话历史
- 📋 **系统日志**：实时查看后端日志推送

## 安装

```bash
cd web_manager
pip install -r requirements.txt
```

## 启动

```bash
# 默认：连接本地 web_driver.py（ws://127.0.0.1:8766）
python server.py

# 指定 web_driver WebSocket 地址
WUE_WS_URL=ws://192.168.1.100:8766 python server.py

# 指定监听端口
WEB_PORT=9090 python server.py
```

启动后访问：http://localhost:8080

## 配置

可通过环境变量或修改 `config.py` 配置：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `WEB_HOST` | `0.0.0.0` | 监听地址 |
| `WEB_PORT` | `8080` | 监听端口 |
| `VUE_WS_URL` | `ws://127.0.0.1:8766` | web_driver Vue WebSocket 地址 |

## 架构

```
浏览器 <--WebSocket--> server.py:8080 <--WebSocket--> web_driver.py:8766
浏览器 <--HTTP------> server.py:8080 (静态文件)
```

`server.py` 作为代理层，将浏览器的 WebSocket 消息透传到 `web_driver.py`，并将 `web_driver.py` 推送的消息转发给所有已连接浏览器。

## 与 Qt GUI 的关系

Web 管理界面是 Qt GUI（`gui_main.py`）的补充，不是替代。两者可以同时运行，共同连接到 `web_driver.py`。
