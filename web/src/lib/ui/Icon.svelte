<!-- The icons of the page, by name. Each is decoration: the button or text beside it says what it is. -->
<script module lang="ts">
  const lines = {
    pencil: '<path d="M12.8 4.2l3 3L7 16H4v-3z"/>',
    check: '<path d="M4.5 10.5l3.7 3.7 7.3-8"/>',
    lock: '<rect x="4.5" y="9" width="11" height="8" rx="1.5"/><path d="M7 9V6.5a3 3 0 0 1 6 0V9"/>',
    close: '<path d="M5 5l10 10M15 5L5 15"/>',
    gear: '<path d="M3 6h8M15 6h2M3 14h2M9 14h8"/><circle cx="13" cy="6" r="2"/><circle cx="7" cy="14" r="2"/>',
    warn: '<path d="M10 3.5l7 12.5H3z"/><path d="M10 8.5v3.5M10 14v.1"/>',
    redo: '<path d="M15.5 7A6 6 0 1 0 16 11"/><path d="M16 3.5V7h-3.5"/>',
    down: '<path d="M5 7.5l5 5 5-5"/>',
    left: '<path d="M12 4l-6 6 6 6"/>',
    right: '<path d="M8 4l6 6-6 6"/>',
    folder: '<path d="M3 5.5h5l1.5 2H17v8.5H3z"/>',
    save: '<path d="M10 3v9M6 8.5l4 4 4-4M4 16.5h12"/>',
    trash: '<path d="M4 6h12M8 6V4h4v2M6 6l.7 10.5h6.6L14 6"/>',
    plus: '<path d="M10 4v12M4 10h12"/>',
    log: '<path d="M3 5h14M3 10h14M3 15h8"/>',
    star: '<path d="M5 3.5h10v13l-5-3.5-5 3.5z"/>',
  }
  const solid = {
    play: '<path d="M6 3.6v12.8c0 .6.7 1 1.2.7l10-6.4c.5-.3.5-1.1 0-1.4l-10-6.4C6.7 2.6 6 3 6 3.6z"/>',
    pause: '<rect x="4.5" y="3" width="4" height="14" rx="1"/><rect x="11.5" y="3" width="4" height="14" rx="1"/>',
  }
  export type IconName = keyof typeof lines | keyof typeof solid
</script>

<script lang="ts">
  let { name, size = 18 }: { name: IconName; size?: number } = $props()
  const filled = $derived(name in solid)
  const body = $derived(filled ? solid[name as keyof typeof solid] : lines[name as keyof typeof lines])
</script>

<svg
  width={size}
  height={size}
  viewBox="0 0 20 20"
  fill={filled ? 'currentColor' : 'none'}
  stroke={filled ? 'none' : 'currentColor'}
  stroke-width={name === 'check' ? 2.4 : 1.7}
  stroke-linecap="round"
  stroke-linejoin="round"
  aria-hidden="true"
>
  <!-- eslint-disable-next-line svelte/no-at-html-tags -- constants of this file -->
  {@html body}
</svg>
