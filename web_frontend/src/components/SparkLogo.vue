<script setup lang="ts">
defineProps<{ size?: number; thinking?: boolean }>()
</script>

<template>
  <svg
    :width="size || 28"
    :height="size || 28"
    viewBox="0 0 32 32"
    fill="none"
    :class="{ 'spark-thinking': thinking }"
    aria-hidden="true"
  >
    <g stroke="#d97757" stroke-width="2.4" stroke-linecap="round">
      <line x1="16" y1="3" x2="16" y2="11" />
      <line x1="16" y1="21" x2="16" y2="29" />
      <line x1="3" y1="16" x2="11" y2="16" />
      <line x1="21" y1="16" x2="29" y2="16" />
      <line x1="6.8" y1="6.8" x2="12.2" y2="12.2" />
      <line x1="19.8" y1="19.8" x2="25.2" y2="25.2" />
      <line x1="25.2" y1="6.8" x2="19.8" y2="12.2" />
      <line x1="12.2" y1="19.8" x2="6.8" y2="25.2" />
    </g>
    <circle cx="16" cy="16" r="2.2" fill="#d97757" />
  </svg>
</template>

<style scoped>
@keyframes sparkSpin {
  0% { transform: rotate(0deg) scale(1); }
  50% { transform: rotate(90deg) scale(0.9); }
  100% { transform: rotate(180deg) scale(1); }
}
.spark-thinking {
  animation: sparkSpin 2s ease-in-out infinite;
}
</style>
