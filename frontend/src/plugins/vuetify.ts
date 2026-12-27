import '@fontsource/roboto/400.css'
import '@fontsource/roboto/500.css'
import '@fontsource/roboto/700.css'
import '@mdi/font/css/materialdesignicons.css'
import 'vuetify/styles'

import { createVuetify } from 'vuetify'
import { md3 } from 'vuetify/blueprints'

export const vuetify = createVuetify({
  blueprint: md3,
  theme: {
    defaultTheme: 'light',
    themes: {
      light: {
        dark: false,
        colors: {
          background: '#f6f8fc',
          surface: '#ffffff',
          'surface-bright': '#ffffff',
          'surface-light': '#eef2f9',
          'surface-variant': '#e1e7f2',
          'on-surface-variant': '#44474e',
          primary: '#1a73e8',
          'on-primary': '#ffffff',
          secondary: '#006a6a',
          'on-secondary': '#ffffff',
          accent: '#6750a4',
          success: '#1e8e3e',
          warning: '#e37400',
          error: '#d93025',
          info: '#0288d1',
        },
      },
      dark: {
        dark: true,
        colors: {
          background: '#111318',
          surface: '#191c22',
          'surface-bright': '#252a34',
          'surface-light': '#20242c',
          'surface-variant': '#2a303c',
          'on-surface-variant': '#c4c7d0',
          primary: '#8ab4f8',
          'on-primary': '#062e6f',
          secondary: '#80cbc4',
          'on-secondary': '#003737',
          accent: '#d0bcff',
          success: '#81c995',
          warning: '#fdd663',
          error: '#f28b82',
          info: '#7fcfff',
        },
      },
    },
  },
  defaults: {
    VCard: {
      rounded: 'xl',
      elevation: 0,
    },
    VBtn: {
      rounded: 'pill',
    },
    VTextField: {
      variant: 'outlined',
      density: 'comfortable',
      hideDetails: 'auto',
    },
    VChip: {
      rounded: 'pill',
    },
  },
})
