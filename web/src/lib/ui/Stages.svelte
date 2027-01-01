<!-- Numbered stages in a row: done, now, waiting or locked. `children` stands at the right. -->
<script lang="ts">
  import type { Snippet } from 'svelte'
  import Icon from './Icon.svelte'

  export interface Stage {
    title: string
    note: string
    state: 'done' | 'now' | 'waiting' | 'locked'
  }
  let { stages, children, small = false }: { stages: Stage[]; children?: Snippet; small?: boolean } = $props()
</script>

<div class={['stages', { small }]}>
  <ol>
    {#each stages as stage, i (stage.title)}
      <li data-state={stage.state} aria-current={stage.state === 'now' ? 'step' : undefined}>
        <span class="disc" aria-hidden="true">
          {#if stage.state === 'done'}<Icon name="check" size={16} />
          {:else if stage.state === 'locked'}<Icon name="lock" size={16} />
          {:else}{i + 1}{/if}
        </span>
        <span class="text"><span class="title">{stage.title}</span><span class="note">{stage.note}</span></span>
      </li>
    {/each}
  </ol>
  {#if children}<div class="side">{@render children()}</div>{/if}
</div>

<style>
  .stages {
    flex: 1;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 14px;
    min-width: 0;
  }
  ol {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 14px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  li {
    display: flex;
    gap: 10px;
    align-items: center;
  }
  li + li::before {
    content: '';
    width: 20px;
    height: 1px;
    margin-right: 4px;
    background: #aeb9c6;
    flex: none;
  }
  .disc {
    width: 30px;
    height: 30px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: 50%;
    font-size: 14px;
    font-weight: 700;
    background: #e3e8ee;
    color: var(--sub);
  }
  .small .disc {
    width: 28px;
    height: 28px;
  }
  [data-state='done'] .disc {
    background: var(--ok-bg);
    color: var(--ok);
  }
  [data-state='now'] .disc {
    background: var(--wheat);
    color: var(--navy);
  }
  .text {
    display: flex;
    flex-direction: column;
    white-space: nowrap;
  }
  .title {
    font-size: 14px;
    font-weight: 600;
  }
  .note {
    font-size: 13px;
    color: var(--sub);
  }
  .side {
    margin-left: auto;
    display: flex;
    align-items: center;
    gap: 12px;
  }
</style>
