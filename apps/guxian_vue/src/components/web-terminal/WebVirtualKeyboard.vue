<template>
  <transition name="keyboard">
    <section v-if="visible" class="keyboard" aria-label="屏幕键盘">
      <div v-if="standalone" class="pad-row">
        <input ref="pad" v-model="draft" class="pad" type="text" inputmode="none" autocomplete="off"
               placeholder="输入要问助手的问题，按“确认”发送" />
      </div>
      <div class="keyboard-toolbar">
        <button v-for="item in modes" :key="item.key" type="button" :class="{ active: mode === item.key }" @click="mode = item.key">{{ item.label }}</button>
        <button type="button" :class="{ active: uppercase }" @click="uppercase = !uppercase">大写</button>
        <button type="button" @click="close">关闭</button>
      </div>
      <div v-for="(row, index) in layout" :key="index" class="key-row">
        <button v-for="key in row" :key="key" type="button" @pointerdown.prevent="press(key)">{{ displayKey(key) }}</button>
      </div>
      <div class="key-row actions">
        <button type="button" @pointerdown.prevent="press('backspace')">退格</button>
        <button type="button" class="space" @pointerdown.prevent="press('space')">空格</button>
        <button type="button" @pointerdown.prevent="confirm">确认</button>
      </div>
    </section>
  </transition>
</template>

<script>
import { editText, isEditableElement, KEYBOARD_LAYOUTS, keyValue } from '../../utils/virtualKeyboard.js'

export default {
  name: 'WebVirtualKeyboard',
  props: { enabled: { type: Boolean, default: true } },
  data() {
    return {
      visible: false,
      target: null,
      standalone: false,
      draft: '',
      mode: 'zh',
      uppercase: false,
      modes: [{ key: 'zh', label: '中文' }, { key: 'en', label: '英文' }, { key: 'num', label: '数字' }],
    }
  },
  computed: { layout() { return KEYBOARD_LAYOUTS[this.mode] } },
  watch: {
    enabled(value) {
      if (!value) this.close()
    },
  },
  mounted() {
    document.addEventListener('focusin', this.onFocus, true)
    window.addEventListener('resize', this.ensureVisible)
  },
  beforeDestroy() {
    document.removeEventListener('focusin', this.onFocus, true)
    window.removeEventListener('resize', this.ensureVisible)
    this.target = null
  },
  methods: {
    onFocus(event) {
      if (!this.enabled || !isEditableElement(event.target)) return
      this.target = event.target
      this.visible = true
      this.ensureVisible()
    },
    ensureVisible() {
      if (!this.target) return
      this.$nextTick(() => this.target && this.target.scrollIntoView({ block: 'center', behavior: 'smooth' }))
    },
    displayKey(key) { return keyValue(key, { uppercase: this.uppercase && this.mode === 'en' }) },
    press(action) {
      const target = this.target
      if (!target) return
      if (target.isContentEditable) {
        document.execCommand('insertText', false, action === 'space' ? ' ' : this.displayKey(action))
      } else {
        const result = editText(target.value, target.selectionStart, target.selectionEnd, action, {
          uppercase: this.uppercase && this.mode === 'en',
        })
        target.value = result.value
        target.setSelectionRange(result.cursor, result.cursor)
      }
      target.dispatchEvent(new Event('input', { bubbles: true }))
      target.focus()
    },
    // Opened from the terminal's "触摸输入" card: type into the keyboard's own field.
    openStandalone() {
      if (!this.enabled) return
      this.standalone = true
      this.draft = ''
      this.visible = true
      this.$nextTick(() => {
        if (!this.$refs.pad) return
        this.target = this.$refs.pad
        this.$refs.pad.focus()
      })
    },
    confirm() {
      if (this.standalone) {
        const text = (this.$refs.pad ? this.$refs.pad.value : this.draft).trim()
        if (text) this.$emit('submit', text)
        this.close()
        return
      }
      if (!this.target) return
      this.target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true }))
      this.target.dispatchEvent(new Event('change', { bubbles: true }))
      this.close()
    },
    close() {
      this.visible = false
      this.target = null
      this.standalone = false
      this.draft = ''
    },
  },
}
</script>

<style scoped>
.keyboard{position:fixed;left:0;right:0;bottom:0;z-index:28000;padding:8px max(10px,calc((100vw - 850px)/2));color:#e6fbff;background:rgba(3,16,25,.98);box-shadow:0 -18px 50px rgba(0,0,0,.45);touch-action:manipulation}
.keyboard-toolbar,.key-row{display:flex;justify-content:center;gap:6px;margin:5px}.keyboard button{min-width:48px;min-height:42px;border:1px solid rgba(103,232,249,.22);border-radius:8px;color:inherit;background:#0b3040;font-size:15px}.keyboard button:active,.keyboard button.active{background:#0e7490}.actions .space{flex:1;max-width:430px}
/* O6N touch screen: >= 48px targets, >= 20px labels. */
.keyboard{padding:12px max(16px,calc((100vw - 1100px)/2))}
.keyboard button{min-width:64px;min-height:56px;font-size:22px}
.keyboard-toolbar button{min-width:88px}
.pad-row{display:flex;margin:6px 5px 10px}.pad{flex:1;min-height:56px;padding:0 18px;border:1px solid rgba(103,232,249,.45);border-radius:10px;color:#f5fbff;background:#06202c;font-size:24px}
.keyboard-enter-active,.keyboard-leave-active{transition:transform .18s}.keyboard-enter,.keyboard-leave-to{transform:translateY(100%)}
</style>
