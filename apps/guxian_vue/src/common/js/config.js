// Cesium ion 访问令牌只在构建时从环境变量读取（见 apps/guxian_vue/.env.example），源码不写任何令牌。
export const CesiumIonDefaultAccessToken = process.env.VUE_APP_CESIUM_ION_TOKEN || ''
export const TianDiTuToken = ''