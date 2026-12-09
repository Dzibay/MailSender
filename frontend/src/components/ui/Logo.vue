<script setup>
import { computed, useId } from 'vue'

// Логотип «Птица в конверте». tile — белый конверт на синей плитке, иначе синий на прозрачном.
const props = defineProps({ size: { type: Number, default: 32 }, tile: Boolean })
const clip = `lg-${useId()}`
const c = computed(() => (props.tile
  ? { main: '#fff', light: '#BFD0FF', cut: '#1F5EFF' }
  : { main: '#1F5EFF', light: '#8FB0FF', cut: '#fff' }))
</script>

<template>
  <svg :width="size" :height="size" viewBox="4 7 104 104" aria-hidden="true" class="logo">
    <defs>
      <clipPath :id="clip"><rect x="26" y="30" width="80" height="60" rx="11" /></clipPath>
    </defs>
    <rect v-if="tile" x="4" y="7" width="104" height="104" rx="25" fill="#1F5EFF" />
    <g :transform="tile ? 'translate(11.6 10.2) scale(.8)' : undefined">
      <g :clip-path="`url(#${clip})`">
        <rect x="26" y="30" width="80" height="60" :fill="c.main" />
        <path d="M26 92 L66 64 L106 92 Z" :fill="c.light" />
        <path d="M22 27 L66 64 L110 27" fill="none" :stroke="c.cut" stroke-width="5" stroke-linejoin="round" />
        <path d="M52 92 C52 80 58 72 68 72 C75 72 80 76 82 81 L92 83 L82 87 C80 90 78 92 76 94 Z" :fill="c.cut" />
        <circle cx="69" cy="79" r="2.6" :fill="c.main" />
      </g>
      <rect x="5" y="47" width="15" height="7" rx="3.5" :fill="c.main" />
      <rect x="10" y="62" width="11" height="7" rx="3.5" :fill="c.light" />
    </g>
  </svg>
</template>

<style scoped>
.logo { flex: none; display: block; }
</style>
