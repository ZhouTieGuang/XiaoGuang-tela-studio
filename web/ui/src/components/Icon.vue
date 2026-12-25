<script setup lang="ts">
withDefaults(defineProps<{ name: string; size?: number }>(), { size: 18 })

const P: Record<string, string[]> = {
  folder: ['M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z'],
  book: ['M4 19.5A2.5 2.5 0 0 1 6.5 17H20', 'M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z'],
  layers: ['M12 2 2 7l10 5 10-5z', 'M2 12l10 5 10-5', 'M2 17l10 5 10-5'],
  clapper: ['M4 5h16v15H4z', 'M4 10h16', 'M8 5l2 5', 'M14 5l2 5'],
  sparkles: ['M12 3l1.7 4.3L18 9l-4.3 1.7L12 15l-1.7-4.3L6 9l4.3-1.7z', 'M19 14l.9 2.1L22 17l-2.1.9L19 20l-.9-2.1L16 17l2.1-.9z'],
  settings: ['M4 21v-7', 'M4 10V3', 'M12 21v-9', 'M12 8V3', 'M20 21v-5', 'M20 12V3', 'M1 14h6', 'M9 8h6', 'M17 16h6'],
  plus: ['M12 5v14', 'M5 12h14'],
  x: ['M6 6l12 12', 'M18 6L6 18'],
  trash: ['M3 6h18', 'M8 6V4h8v2', 'M6 6l1 14h10l1-14', 'M10 11v5', 'M14 11v5'],
  copy: ['M9 9h11v11H9z', 'M5 15H4V4h11v1'],
  download: ['M12 3v12', 'M7 11l5 5 5-5', 'M5 21h14'],
  upload: ['M12 17V5', 'M7 9l5-5 5 5', 'M5 21h14'],
  check: ['M4 12l5 5L20 6'],
  alert: ['M12 3l10 18H2z', 'M12 10v4', 'M12 17v.5'],
  refresh: ['M20 11A8 8 0 0 0 6 6L4 8', 'M4 4v4h4', 'M4 13a8 8 0 0 0 14 5l2-2', 'M20 20v-4h-4'],
  sun: ['M12 8a4 4 0 1 0 0 8a4 4 0 1 0 0-8z', 'M12 2v2', 'M12 20v2', 'M4.9 4.9l1.4 1.4', 'M17.7 17.7l1.4 1.4', 'M2 12h2', 'M20 12h2', 'M4.9 19.1l1.4-1.4', 'M17.7 6.3l1.4-1.4'],
  moon: ['M21 12.8A8.5 8.5 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z'],
  server: ['M4 4h16v7H4z', 'M4 13h16v7H4z', 'M7 7.5h.01', 'M7 16.5h.01'],
  play: ['M7 4l13 8-13 8z'],
  'chevron-down': ['M6 9l6 6 6-6'],
  'chevron-up': ['M6 15l6-6 6 6'],
  'chevron-right': ['M9 6l6 6-6 6'],
  'chevron-left': ['M15 6l-6 6 6 6'],
  edit: ['M4 20h4L20 8l-4-4L4 16z', 'M13 6l4 4'],
  film: ['M3 5h18v14H3z', 'M7 5v14', 'M17 5v14', 'M3 9h4', 'M3 15h4', 'M17 9h4', 'M17 15h4'],
  image: ['M3 5h18v14H3z', 'M3 16l5-5 4 4 3-3 6 6', 'M15.5 9h.01'],
  video: ['M3 6h13v12H3z', 'M16 10l5-3v10l-5-3z'],
  link: ['M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1', 'M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1'],
  'arrow-up': ['M12 19V5', 'M6 11l6-6 6 6'],
  'arrow-down': ['M12 5v14', 'M6 13l6 6 6-6'],
  eye: ['M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z', 'M12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6z'],
  power: ['M12 3v9', 'M6.3 6.3a8 8 0 1 0 11.4 0'],
  stop: ['M6 6h12v12H6z'],
  info: ['M12 2a10 10 0 1 0 0 20a10 10 0 1 0 0-20z', 'M12 11v6', 'M12 7.5v.5'],
  clock: ['M12 2a10 10 0 1 0 0 20a10 10 0 1 0 0-20z', 'M12 7v5l3 2'],
  dots: ['M5 12h.01', 'M12 12h.01', 'M19 12h.01'],
  star: ['M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z'],
  scissors: ['M6 4l9.5 11', 'M18 4L8.5 15', 'M6.5 20a2.5 2.5 0 1 0 0-5a2.5 2.5 0 1 0 0 5z', 'M17.5 20a2.5 2.5 0 1 0 0-5a2.5 2.5 0 1 0 0 5z'],
  script: ['M6 3h9l4 4v14H6z', 'M15 3v4h4', 'M9 12h7', 'M9 16h5'],
  palette: ['M12 2a10 10 0 1 0 0 20c1.7 0 2.5-1.2 2.5-2.3 0-1.6 1-2.2 2.3-2.2H19a3 3 0 0 0 3-3.1C21.7 7.6 17.3 2 12 2z', 'M7.5 11h.01', 'M10.5 7.5h.01', 'M15 8h.01'],
  search: ['M11 19a8 8 0 1 0 0-16a8 8 0 1 0 0 16z', 'M21 21l-4.3-4.3'],
}
</script>

<template>
  <svg :width="size" :height="size" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
       stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex:none">
    <path v-for="(d, i) in (P[name] || [])" :key="i" :d="d" />
  </svg>
</template>