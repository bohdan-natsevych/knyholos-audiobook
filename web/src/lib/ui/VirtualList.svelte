<!-- A scrolled list of rows of any height, of which only those near the view are drawn. -->
<script lang="ts" generics="T">
  import { tick, untrack, type Snippet } from 'svelte'
  import { Heights } from '../logic/heights'

  let {
    items,
    key,
    estimate,
    row,
    label,
    stickToEnd = false,
    startAt = 0,
    keepPlace = false,
    onuserscroll,
  }: {
    items: T[]
    key: (item: T) => string | number
    estimate: number // the height of a row that was not drawn yet
    row: Snippet<[T, number]>
    label: string
    stickToEnd?: boolean // follow new rows while the view is at the end
    startAt?: number // how far below the top `show(key, 'start')` puts a row
    keepPlace?: boolean // the rows in view stay where they are when items above them are added or removed
    onuserscroll?: () => void // the person scrolls, not the list
  } = $props()

  const OVERSCAN = 600
  const AT_END = 40
  const SCROLL_KEYS = ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' ']

  let box = $state<HTMLDivElement>()
  let top = $state(0)
  let height = $state(0)
  let measured = $state(0) // counts the changes of the heights
  let atEnd = true

  const known = new Map<string, number>() // the measured heights, by key
  let seen: { key: string; at: number }[] = [] // the rows in view, with their places in it
  const heights = $derived(new Heights(items.map(item => known.get(String(key(item))) ?? estimate)))

  const view = $derived.by(() => {
    void measured
    const first = heights.indexAt(top - OVERSCAN)
    const end = Math.min(items.length, heights.indexAt(top + height + OVERSCAN) + 1)
    return { first, end, above: heights.offset(first), below: heights.total - heights.offset(end) }
  })

  // The first row in view stays where it is when one above it gets another height.
  function resized(entries: ResizeObserverEntry[]) {
    if (!box) return
    const anchor = heights.indexAt(box.scrollTop)
    const before = heights.offset(anchor)
    let changes = false
    for (const entry of entries) {
      const element = entry.target as HTMLElement
      if (element === box) {
        height = box.clientHeight
        continue
      }
      const size = element.offsetHeight
      const index = Number(element.getAttribute('aria-posinset')) - 1
      if (!size || !element.isConnected || known.get(element.dataset.key!) === size) continue
      known.set(element.dataset.key!, size)
      heights.set(index, size)
      changes = true
    }
    if (!changes) return
    box.scrollTop += heights.offset(anchor) - before
    remember()
    measured++
    follow()
  }

  const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(resized)

  function watch(element: Element) {
    observer?.observe(element)
    return () => observer?.unobserve(element)
  }

  function follow() {
    if (stickToEnd && atEnd) void tick().then(() => box && (box.scrollTop = box.scrollHeight))
  }

  $effect(() => {
    if (!box) return
    height = box.clientHeight
  })

  $effect(() => {
    void items.length
    untrack(follow)
  })

  $effect(() => {
    void items
    untrack(restore)
  })

  function inView(): { first: number; end: number } {
    if (!box || !items.length) return { first: 0, end: 0 }
    const first = heights.indexAt(box.scrollTop)
    return { first, end: Math.max(first, heights.indexAt(box.scrollTop + box.clientHeight - 1)) + 1 }
  }

  function remember() {
    if (!keepPlace || !box) return
    const { first, end } = inView()
    const top = box.scrollTop
    seen = items.slice(first, end).map((item, i) => ({ key: String(key(item)), at: heights.offset(first + i) - top }))
  }

  // The first row that was in view and is still there goes back to its place.
  function restore() {
    if (!keepPlace || !box || !box.scrollTop) return remember()
    const places = new Map(items.map((item, index) => [String(key(item)), index]))
    const row = seen.find(row => places.has(row.key))
    if (row) {
      box.scrollTop = heights.offset(places.get(row.key)!) - row.at
      top = box.scrollTop
    }
    remember()
  }

  function scrolled() {
    if (!box) return
    top = box.scrollTop
    height = box.clientHeight
    atEnd = box.scrollHeight - box.scrollTop - box.clientHeight <= AT_END
    remember()
  }

  // The keys of the rows in view.
  export function visible(): (string | number)[] {
    const { first, end } = inView()
    return items.slice(first, end).map(key)
  }

  // Scroll to a row. `smooth` holds for a short way only: a long one would draw every row of it.
  export async function show(target: string | number, where: 'start' | 'center', smooth = false): Promise<void> {
    const index = items.findIndex(item => String(key(item)) === String(target))
    if (index < 0) return
    for (let pass = 0; pass < 2 && box; pass++) {
      const size = heights.offset(index + 1) - heights.offset(index)
      const margin = where === 'start' ? startAt : Math.max(0, (box.clientHeight - size) / 2)
      const to = Math.max(0, heights.offset(index) - margin)
      const near = Math.abs(to - box.scrollTop) < box.clientHeight
      const gentle = smooth && near && !matchMedia('(prefers-reduced-motion: reduce)').matches
      if (box.scrollTo) box.scrollTo({ top: to, behavior: gentle ? 'smooth' : 'auto' })
      else box.scrollTop = to
      if (gentle) return
      scrolled()
      // The rows that are drawn now are measured, which can move the target.
      await new Promise(resolve => requestAnimationFrame(resolve))
    }
  }

  const pressed = (event: KeyboardEvent) => {
    if (SCROLL_KEYS.includes(event.key) && !(event.target as Element).closest('input, textarea, select, button'))
      onuserscroll?.()
  }
</script>

<!-- The box takes the focus so that the keys scroll it. -->
<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
<div
  class="box"
  role="region"
  aria-label={label}
  tabindex="0"
  bind:this={box}
  {@attach watch}
  onscroll={scrolled}
  onwheel={() => onuserscroll?.()}
  onpointerdown={() => onuserscroll?.()}
  onkeydown={pressed}
>
  <div role="list" style:padding-top="{view.above}px" style:padding-bottom="{view.below}px">
    {#each items.slice(view.first, view.end) as item, i (key(item))}
      <div
        class="row"
        role="listitem"
        aria-setsize={items.length}
        aria-posinset={view.first + i + 1}
        data-key={key(item)}
        {@attach watch}
      >{@render row(item, view.first + i)}</div>
    {/each}
  </div>
</div>

<style>
  .box {
    flex: 1;
    min-height: 0;
    overflow: auto;
    overflow-anchor: none;
  }
  .row {
    display: flow-root;
  }
</style>
