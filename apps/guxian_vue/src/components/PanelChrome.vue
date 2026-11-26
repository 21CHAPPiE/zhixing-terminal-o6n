<template>
  <div class="panel-chrome" :class="{ 'is-minimized': minimized }">
    <div class="panel-chrome-header">
      <button
        class="panel-chrome-toggle"
        type="button"
        @click="minimized = !minimized"
        :title="minimized ? '展开' : '最小化'"
      >
        <span>{{ minimized ? '▸' : '▾' }}</span>
      </button>
      <span class="panel-chrome-title">{{ title }}</span>
      <button class="panel-chrome-close" type="button" @click="$emit('close')" title="返回">×</button>
    </div>
    <div class="panel-chrome-body" v-show="!minimized">
      <slot />
    </div>
  </div>
</template>

<script>
export default {
  name: 'PanelChrome',
  props: {
    title: {
      type: String,
      default: '',
    },
  },
  data() {
    return { minimized: false }
  },
}
</script>

<style scoped>
.panel-chrome {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  color: #ecfbff;
  border: 1px solid rgba(87, 213, 236, 0.28);
  border-radius: 14px;
  background: linear-gradient(145deg, rgba(5, 18, 30, 0.94), rgba(7, 33, 40, 0.88));
  box-shadow: 0 18px 46px rgba(0, 0, 0, 0.38), inset 0 1px rgba(255, 255, 255, 0.04);
  backdrop-filter: blur(16px);
  overflow: hidden;
  box-sizing: border-box;
}

/* Some panel-layout-* wrappers in CesiumScene.vue force
   .managed-panel { height: 100% !important }, so the outer box can't
   physically shrink when minimized. Fall back to making everything but
   the header transparent and click-through, so only the header bar
   reads as "collapsed" regardless of the parent's forced height. */
.panel-chrome.is-minimized {
  height: auto;
  background: transparent;
  border-color: transparent;
  box-shadow: none;
  backdrop-filter: none;
  pointer-events: none;
}

.panel-chrome.is-minimized .panel-chrome-header {
  pointer-events: auto;
  border: 1px solid rgba(87, 213, 236, 0.28);
  border-bottom: 1px solid rgba(87, 213, 236, 0.28);
  border-radius: 14px;
  background: linear-gradient(145deg, rgba(5, 18, 30, 0.94), rgba(7, 33, 40, 0.88));
  box-shadow: 0 18px 46px rgba(0, 0, 0, 0.38), inset 0 1px rgba(255, 255, 255, 0.04);
  backdrop-filter: blur(16px);
}

.panel-chrome-header {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 8px 10px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
}

.panel-chrome-toggle,
.panel-chrome-close {
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid rgba(34, 211, 238, 0.22);
  border-radius: 8px;
  color: #a5f3fc;
  background: rgba(34, 211, 238, 0.11);
  cursor: pointer;
  font-size: 13px;
  line-height: 1;
  transition: background 0.2s, border-color 0.2s;
}

.panel-chrome-toggle:hover,
.panel-chrome-close:hover {
  background: rgba(34, 211, 238, 0.2);
  border-color: rgba(34, 211, 238, 0.4);
}

.panel-chrome-close {
  font-size: 16px;
  color: rgba(255, 255, 255, 0.72);
  border-color: rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.06);
}

.panel-chrome-close:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.14);
  border-color: rgba(255, 255, 255, 0.28);
}

.panel-chrome-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: #ecfbff;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.4px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.panel-chrome-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  /* Many wrapped panels rely on their old `.border { display:flex;
     flex-direction:column }` ancestor for `flex: 1` children (chart
     grids, scroll areas, etc.) to get a real height. Provide the same
     flex-column context here so those children keep working. */
  display: flex;
  flex-direction: column;
}
</style>
