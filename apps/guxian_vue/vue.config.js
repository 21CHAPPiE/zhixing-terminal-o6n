const path = require("path")
const webpack = require("webpack")
const CopyWebpackPlugin = require("copy-webpack-plugin")

function resolve(dir) {
  return path.join(__dirname, dir)
}

const FORBIDDEN_BROWSER_PROVIDER_CREDENTIALS = [
  'VUE_APP_KDXF_API_KEY',
  'VUE_APP_KDXF_API_SECRET',
  'VUE_APP_XFYUN_API_KEY',
  'VUE_APP_XFYUN_API_SECRET',
  'VUE_APP_OPENAI_API_KEY',
  'VUE_APP_DEEPSEEK_API_KEY',
  'VUE_APP_LLM_API_KEY',
  'VUE_APP_TTS_API_KEY',
  'VUE_APP_ASR_API_KEY',
  'VUE_APP_KDXF_APPID',
  'VUE_APP_XFYUN_APPID',
]

// Local demo APIs stay same-origin; only forward requests from this page.
function boardSpeechProxy(ws = false) {
  const forward = (proxyReq, req, response) => {
    let allowed = !req.headers.origin
    try { allowed = allowed || new URL(req.headers.origin).host === req.headers.host } catch (_) { /* reject malformed Origin */ }
    if (!allowed) {
      if (response && response.writeHead) { response.writeHead(403); response.end() }
      else if (response && response.destroy) response.destroy()
      proxyReq.destroy()
      return
    }
    proxyReq.setHeader('Origin', 'http://127.0.0.1:8080')
  }
  return { target: 'http://127.0.0.1:8080', changeOrigin: true, ws,
    onProxyReq: forward, onProxyReqWs: forward }
}

module.exports = {
  // 【关键修改 1】设置基础路径，必须与 Nginx 的 location /guxian 对应
  publicPath: '/guxian/',

  // 构建输出目录（可选，默认是 dist）
  outputDir: 'dist',

  // 生产资源名包含内容哈希；index.html/build-info.json 应由 Web 服务器禁用长期缓存。
  filenameHashing: true,

  devServer: {
    port: 8081,
    open: false,
    // =========================================================
    // HTTPS 开关：
    //   - 本机/PC 测试 (http://localhost)：可设为 false。
    //     原因：(a) http://localhost 本身被浏览器视为"安全上下文"，
    //     getUserMedia/麦克风 依旧可用；(b) 必须 http 才能跨域 fetch 本机
    //     discovery_helper.py (也是 http) — 否则浏览器 mixed-content 拦截，
    //     导致设备发现完全失败 (会一直显示"扫描中")。
    //   - 手机/LAN 远程访问 (https://192.168.x.x)：设为 true。
    //     但此时需要 discovery_helper 和 Rock5a WS 8770/8771 也都开 TLS，
    //     否则 ws:// 会被 swss:// 页面拦截。本项目未配 TLS，LAN 测试用
    //     手机请走反向代理+Nginx 自签证书方案，不在本文件范围内。
    // =========================================================
    https: false,
    host: '0.0.0.0',
    // 关闭 dev server host check，避免从 LAN IP 访问时报 invalid host header
    disableHostCheck: true,
    proxy: {
      '/api/local-speech': boardSpeechProxy(),
      '/api/streaming-asr': boardSpeechProxy(),
      '/ws/asr': boardSpeechProxy(true),
    }
  },

  chainWebpack(config) {
    config.plugin('define').tap((definitions) => {
      const browserEnv = definitions[0] && definitions[0]['process.env']
      if (browserEnv) {
        FORBIDDEN_BROWSER_PROVIDER_CREDENTIALS.forEach((name) => delete browserEnv[name])
        Object.keys(browserEnv).forEach((name) => {
          if (/^VUE_APP_(?:KDXF|XFYUN|OPENAI|DEEPSEEK)_/.test(name)
            || /^VUE_APP_(?:LLM|TTS|ASR)_API_(?:KEY|SECRET|TOKEN|PASSWORD|URL)$/.test(name)) {
            delete browserEnv[name]
          }
        })
      }
      return definitions
    })
  },

  configureWebpack: {
    resolve: {
      alias: {
        '@': resolve('src'),
        '@multimodal/web-sdk$': path.resolve(__dirname, '../../packages/web-sdk/src/index.js')
      }
    },
    amd: {
      toUrlUndefined: true
    },
    module: {
      unknownContextCritical: false
    },
    plugins: [
      new CopyWebpackPlugin([{
        from: 'node_modules/cesium/Build/Cesium/Workers',
        to: 'cesium/Workers'
      }]),
      new CopyWebpackPlugin([{
        from: 'node_modules/cesium/Build/Cesium/ThirdParty',
        to: 'cesium/ThirdParty'
      }]),
      new CopyWebpackPlugin([{
        from: 'node_modules/cesium/Build/Cesium/Assets',
        to: 'cesium/Assets'
      }]),
      new CopyWebpackPlugin([{
        from: 'node_modules/cesium/Build/Cesium/Widgets',
        to: 'cesium/Widgets'
      }]),
      new webpack.DefinePlugin({
        // 【关键修改 2】将 Cesium 的资源路径改为绝对路径 /guxian/cesium/
        // 如果使用 './cesium'，在多级路由（如 /guxian/dashboard）刷新时会找不到资源
        CESIUM_BASE_URL: JSON.stringify('/guxian/cesium/'),
      })
    ]
  }
}
