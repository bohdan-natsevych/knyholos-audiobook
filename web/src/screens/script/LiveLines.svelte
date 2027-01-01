<!-- What a script run has written so far: first the characters, then the lines. -->
<script lang="ts">
  import { displayName, inkOf } from '../../lib/logic/names'
  import { count } from '../../lib/logic/numbers'
  import { jobs } from '../../lib/state/jobs.svelte'
  import { live } from '../../lib/state/live.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import VirtualList from '../../lib/ui/VirtualList.svelte'
  import type { LiveRow } from '../../lib/api/types'

  type Row = LiveRow & { n: number }

  const working = $derived(jobs.active.some(job => job.kind === 'script'))
  const rows = $derived<Row[]>(live.rows.map((row, n) => ({ ...row, n })))
  const labels = $derived([...new Set(live.rows.map(row => row.speaker))])
  const characters = $derived(live.reply?.guide.characters ?? [])
  const stage = $derived(live.reply?.stage)
  const listing = $derived(stage === 'guide' && !!settings.config?.generation.character_guide_section_chars)
  const lang = $derived(settings.config?.language === 'English' ? 'en' : 'ru')
</script>

<Card class="pane lines" aria-label="New lines">
  <header>
    <h2>The script</h2>
    <span class="sub">{rows.length ? `${count(live.reply!.lines.total, 'line')} so far` : ''}</span>
  </header>
  {#if rows.length}
    <VirtualList items={rows} key={row => row.n} estimate={62} stickToEnd label="The new lines">
      {#snippet row(line: Row)}
        <div class="line">
          <span class="who" style:color={inkOf(line.speaker, labels)}>{displayName(line.speaker)}</span>
          <span class="what">
            <span class="book-type" {lang}>{line.text}</span>
            <span class="how">{line.instruct}</span>
          </span>
        </div>
      {/snippet}
    </VirtualList>
  {:else}
    <div class="before">
      {#if characters.length || listing}
        <p class="strong">First a list of who is who: {count(characters.length, 'character')} so far</p>
        <div class="names">
          {#each characters as name (name)}<span>{displayName(name)}</span>{/each}
        </div>
      {:else if !working}
        <p class="sub">Nothing yet. Press Make the script, and the lines appear here with a speaker and a note on how to say them.</p>
      {/if}
    </div>
  {/if}
  {#if working && stage === 'lines'}<p class="working" role="status">Finding who says what</p>{/if}
</Card>

<style>
  .line {
    display: flex;
    gap: 14px;
    margin: 0 20px;
    padding: 7px 0;
    border-bottom: 1px solid #e6eaef;
  }
  .who {
    width: 82px;
    flex: none;
    font-size: 14px;
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  .what {
    flex: 1;
    min-width: 0;
  }
  .what > span {
    display: block;
  }
  .how {
    font-size: 13px;
    color: var(--sub);
  }
  .before {
    flex: 1;
    min-height: 0;
    overflow: auto;
    padding: 14px 20px;
  }
  .before p {
    margin: 0;
    max-width: 440px;
  }
  .before .strong {
    margin-bottom: 10px;
    font-weight: 600;
  }
  .names {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .names span {
    padding: 4px 12px;
    border-radius: 14px;
    background: var(--tint);
    font-size: 14px;
  }
  .working {
    flex: none;
    margin: 10px 20px 14px;
    padding: 10px 12px;
    border-radius: 8px;
    background: var(--mark);
    font-size: 14px;
  }
</style>
