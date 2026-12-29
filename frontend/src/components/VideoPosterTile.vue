<template>
  <div ref="rootEl" class="w-100 h-100">
    <img
      v-if="posterUrl"
      :src="posterUrl"
      :alt="alt"
      class="library-tile-img"
      @error="posterUrl = null"
    />
    <div v-else class="library-tile-fallback">
      <v-icon icon="mdi-movie-open-outline" size="30" class="text-medium-emphasis" />
      <div class="text-caption text-medium-emphasis text-truncate w-100">
        {{ alt }}
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { getCachedVideoPoster, loadVideoPoster } from '../utils/videoPoster'

const props = withDefaults(
  defineProps<{
    src: string
    alt: string
    maxSize?: number
  }>(),
  {
    maxSize: 320,
  },
)

const rootEl = ref<HTMLElement | null>(null)
const posterUrl = ref<string | null>(getCachedVideoPoster(props.src) ?? null)

let observer: IntersectionObserver | null = null
let active = true
let requested = false

function triggerLoad(): void {
  if (requested || !active) return
  requested = true
  const currentSrc = props.src
  loadVideoPoster(currentSrc, props.maxSize).then((url) => {
    if (active && props.src === currentSrc) {
      posterUrl.value = url
    }
  })
}

function setupObserver(): void {
  if (observer) {
    observer.disconnect()
    observer = null
  }
  const cached = getCachedVideoPoster(props.src)
  if (cached !== undefined) {
    posterUrl.value = cached
    requested = true
    return
  }
  posterUrl.value = null
  requested = false

  if (typeof IntersectionObserver === 'undefined' || !rootEl.value) {
    triggerLoad()
    return
  }
  observer = new IntersectionObserver(
    (entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        observer?.disconnect()
        observer = null
        triggerLoad()
      }
    },
    { rootMargin: '300px' },
  )
  observer.observe(rootEl.value)
}

watch(
  () => props.src,
  () => {
    setupObserver()
  },
)

onMounted(() => {
  setupObserver()
})

onUnmounted(() => {
  active = false
  if (observer) {
    observer.disconnect()
    observer = null
  }
})
</script>
