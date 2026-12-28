<template>
  <v-dialog
    :model-value="modelValue"
    :max-width="maxWidth"
    :fullscreen="isFullscreen"
    :scrollable="scrollable"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <v-card
      :class="['md3-card', { 'app-dialog-fullscreen': isFullscreen }]"
      :rounded="isFullscreen ? '0' : 'xl'"
      :data-testid="testId"
    >
      <div
        :class="[
          'app-dialog-header',
          { 'app-dialog-header--with-actions': hasHeaderActions },
          'py-3 px-4 px-sm-5',
        ]"
        :data-testid="headerTestId"
      >
        <div
          class="app-dialog-header-meta d-flex flex-wrap align-center ga-2"
          :data-testid="headerMetaTestId"
        >
          <span :class="['text-subtitle-1 font-weight-bold text-wrap', titleClass]">
            {{ title }}
          </span>
          <slot name="header-meta" />
        </div>

        <div
          v-if="hasHeaderActions"
          class="app-dialog-header-actions d-flex flex-wrap align-center ga-1"
          :data-testid="headerActionsTestId"
        >
          <slot name="header-actions" />
        </div>

        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          density="comfortable"
          class="app-dialog-header-close"
          :aria-label="closeAriaLabel"
          :data-testid="closeIconTestId"
          @click="close"
        />
      </div>

      <v-divider v-if="dividers" />

      <v-card-text :class="['pa-4 pa-sm-5', bodyClass]">
        <slot />
      </v-card-text>

      <v-divider v-if="dividers" />

      <v-card-actions class="px-4 px-sm-5 py-3 ga-2 flex-shrink-0">
        <slot name="footer-prepend" />
        <v-spacer />
        <v-btn
          variant="text"
          :data-testid="closeButtonTestId"
          @click="close"
        >
          {{ closeLabel }}
        </v-btn>
        <slot name="actions" />
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup lang="ts">
import { computed, useSlots } from 'vue'
import { useDisplay } from 'vuetify'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    title: string
    titleClass?: string
    maxWidth?: string | number
    scrollable?: boolean
    fullscreenOnMobile?: boolean
    closeLabel?: string
    closeAriaLabel?: string
    testId?: string
    headerTestId?: string
    headerMetaTestId?: string
    headerActionsTestId?: string
    closeIconTestId?: string
    closeButtonTestId?: string
    bodyClass?: string
    dividers?: boolean
  }>(),
  {
    titleClass: '',
    maxWidth: 480,
    scrollable: false,
    fullscreenOnMobile: false,
    closeLabel: 'Close',
    closeAriaLabel: 'Close dialog',
    testId: undefined,
    headerTestId: undefined,
    headerMetaTestId: undefined,
    headerActionsTestId: undefined,
    closeIconTestId: undefined,
    closeButtonTestId: undefined,
    bodyClass: '',
    dividers: true,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const slots = useSlots()
const { xs } = useDisplay()

const isFullscreen = computed(() => props.fullscreenOnMobile && xs.value)
const hasHeaderActions = computed(() => Boolean(slots['header-actions']))

function close(): void {
  emit('update:modelValue', false)
}
</script>
