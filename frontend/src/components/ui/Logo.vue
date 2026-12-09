<script setup>
// Логотип «Птица-конверт». tile — белая птица на синей плитке, иначе синяя на белом.
defineProps({ size: { type: Number, default: 32 }, tile: Boolean })
</script>

<template>
  <svg :width="size" :height="size" viewBox="0 0 100 100" aria-hidden="true" class="logo">
    <template v-if="tile">
      <rect width="100" height="100" rx="24" fill="#1F5EFF" />
      <g transform="translate(6 6) scale(.86)">
        <polygon points="14,52 4,44 8,58 4,70" fill="#DCE6FF" />
        <rect x="12" y="40" width="62" height="42" rx="6" fill="#fff" />
        <polyline points="14,43 43,64 72,43" fill="none" stroke="#1F5EFF" stroke-width="4" stroke-linejoin="round" />
        <circle cx="76" cy="32" r="12" fill="#fff" />
        <polygon points="86,28 97,32 86,36" fill="#FFD27A" />
        <circle cx="79" cy="29" r="2.5" fill="#1F5EFF" />
      </g>
    </template>
    <template v-else>
      <polygon points="14,52 4,44 8,58 4,70" fill="#0B3FCC" />
      <rect x="12" y="40" width="62" height="42" rx="6" fill="#1F5EFF" />
      <polyline points="14,43 43,64 72,43" fill="none" stroke="#fff" stroke-width="4" stroke-linejoin="round" />
      <circle cx="76" cy="32" r="12" fill="#1F5EFF" />
      <polygon points="86,28 97,32 86,36" fill="#FFB020" />
      <circle cx="79" cy="29" r="2.5" fill="#fff" />
    </template>
  </svg>
</template>

<style scoped>
.logo { flex: none; display: block; }
</style>
