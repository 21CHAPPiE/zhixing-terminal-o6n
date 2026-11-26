import Vue from 'vue'

/**
 * Manual on-site kill switch for the hydro pet character. Independent of the
 * VUE_APP_HYDRO_PET_ENABLED build flag: that flag decides whether the feature ships at all,
 * this toggle lets someone at the venue turn animation off without a rebuild if it turns out
 * to cost more than expected — surfaced from DiagnosticsPanel.vue (Ctrl+Shift+D).
 */
const STORAGE_KEY = 'hydro_pet_manual_enabled'

function readStored() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    return raw === null ? true : raw === '1'
  } catch (error) {
    return true
  }
}

export const hydroPetToggleState = Vue.observable({ enabled: readStored() })

export function setHydroPetEnabled(enabled) {
  hydroPetToggleState.enabled = Boolean(enabled)
  try {
    window.localStorage.setItem(STORAGE_KEY, hydroPetToggleState.enabled ? '1' : '0')
  } catch (error) {
    // localStorage unavailable (e.g. private mode) — in-memory state still works for this session.
  }
}
