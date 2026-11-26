const path = require('path')
const CopyWebpackPlugin = require('copy-webpack-plugin')

module.exports = {
  publicPath: '/guxian/',
  outputDir: 'dist-terminal',
  filenameHashing: true,
  productionSourceMap: false,
  pages: {
    index: {
      entry: 'src/terminal-main.js',
      template: 'public/terminal-index.html',
      filename: 'index.html',
      title: 'O6N 本地终端',
    },
    // Standalone manual test harness for HydroPetCanvas.vue — not linked from the kiosk
    // (start_web_kiosk.sh opens index.html only), reuses the same component so there is no
    // logic duplication. Safe to remove this page entry once the feature is validated.
    hydroPetDebug: {
      entry: 'src/hydroPetDebugEntry.js',
      template: 'public/hydro-pet-debug.html',
      filename: 'hydro-pet-debug.html',
      title: 'Hydro Pet 调试',
    },
  },
  chainWebpack(config) {
    // The business public directory contains a 52 MiB PDF and a 5.8 MiB video.
    // The local terminal copies only its favicon and never ships those assets.
    config.plugins.delete('copy')
    config.plugin('define').tap((definitions) => {
      const browserEnv = definitions[0] && definitions[0]['process.env']
      const forbidden = [
        'VUE_APP_ASSISTANT_TOKEN',
        'VUE_APP_KDXF_API_KEY', 'VUE_APP_KDXF_API_SECRET',
        'VUE_APP_XFYUN_API_KEY', 'VUE_APP_XFYUN_API_SECRET',
        'VUE_APP_OPENAI_API_KEY', 'VUE_APP_DEEPSEEK_API_KEY',
        'VUE_APP_LLM_API_KEY', 'VUE_APP_TTS_API_KEY', 'VUE_APP_ASR_API_KEY',
        'VUE_APP_KDXF_APPID', 'VUE_APP_XFYUN_APPID',
      ]
      if (browserEnv) forbidden.forEach((name) => delete browserEnv[name])
      if (browserEnv) {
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
        '@': path.resolve(__dirname, 'src'),
        '@multimodal/web-sdk$': path.resolve(__dirname, '../../packages/web-sdk/src/index.js'),
      },
    },
    amd: { toUrlUndefined: true },
    module: { unknownContextCritical: false },
    plugins: [
      new CopyWebpackPlugin([
        {
          from: path.resolve(__dirname, 'public/favicon.ico'),
          to: 'favicon.ico',
        },
        {
          from: path.resolve(__dirname, 'public/hydro_pet'),
          to: 'hydro_pet',
        },
      ]),
    ],
    optimization: {
      splitChunks: {
        chunks: 'all',
      },
    },
  },
}
