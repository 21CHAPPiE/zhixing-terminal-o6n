export const KEYBOARD_LAYOUTS = Object.freeze({
  en: [
    ['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p'],
    ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l'],
    ['z', 'x', 'c', 'v', 'b', 'n', 'm'],
  ],
  zh: [
    ['的', '一', '是', '在', '不', '了', '有', '和', '人', '这'],
    ['中', '大', '为', '上', '个', '国', '我', '以', '要'],
    ['水', '库', '流', '量', '调', '度', '预', '警'],
  ],
  num: [
    ['1', '2', '3'],
    ['4', '5', '6'],
    ['7', '8', '9'],
    ['.', '0', '-'],
  ],
})

export function keyValue(key, { uppercase = false } = {}) {
  if (key.length !== 1) return key
  return uppercase ? key.toUpperCase() : key
}

export function editText(value, selectionStart, selectionEnd, action, options = {}) {
  const text = String(value ?? '')
  const start = Number.isInteger(selectionStart) ? selectionStart : text.length
  const end = Number.isInteger(selectionEnd) ? selectionEnd : start
  if (action === 'backspace') {
    if (start !== end) return { value: text.slice(0, start) + text.slice(end), cursor: start }
    if (start === 0) return { value: text, cursor: 0 }
    return { value: text.slice(0, start - 1) + text.slice(end), cursor: start - 1 }
  }
  const insert = action === 'space' ? ' ' : keyValue(String(action), options)
  return {
    value: text.slice(0, start) + insert + text.slice(end),
    cursor: start + insert.length,
  }
}

export function isEditableElement(element) {
  if (!element || element.disabled || element.readOnly) return false
  const tag = String(element.tagName || '').toLowerCase()
  if (tag === 'textarea') return true
  if (tag === 'input') {
    return !['button', 'checkbox', 'file', 'hidden', 'radio', 'range', 'submit'].includes(
      String(element.type || 'text').toLowerCase()
    )
  }
  return Boolean(element.isContentEditable)
}

