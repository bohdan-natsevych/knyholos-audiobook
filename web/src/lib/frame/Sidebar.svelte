<!-- The steps, the models with the memory, and the two screens beside the steps. -->
<script lang="ts">
  import { stepStates } from '../logic/steps'
  import { gb } from '../logic/numbers'
  import { modelNote } from '../logic/work'
  import { facts } from '../state/facts.svelte'
  import { models } from '../state/models.svelte'
  import { route } from '../state/route.svelte'
  import Icon from '../ui/Icon.svelte'

  const steps = $derived(stepStates(facts()))
  const reply = $derived(models.reply)
  const card = $derived(reply?.card)
</script>

<nav aria-label="Steps">
  <div class="brand">
    <svg width="28" height="28" viewBox="0 0 28 28" fill="none" aria-hidden="true">
      <path d="M3 6.5c4-1.5 8-1 11 1.2v15c-3-2.2-7-2.7-11-1.2z" fill="#fff" />
      <path d="M17.5 11v8M21 8v14M24.5 12v6" stroke="#ffd95a" stroke-width="2.2" stroke-linecap="round" />
    </svg>
    <span>Knyholos</span>
  </div>
  <ul class="steps">
    {#each steps as step, i (step.id)}
      {const current = $derived(route.screen === step.id)}
      <li>
        <a href="#/{step.id}" aria-current={current ? 'step' : undefined}>
          <span class={['disc', { done: step.done && !current }]} aria-hidden="true">
            {#if step.done && !current}<Icon name="check" size={16} />{:else}{i + 1}{/if}
          </span>
          <span class="text"><span class="name">{step.name}</span><span class="state" title={step.line}>{step.line}</span></span>
        </a>
      </li>
    {/each}
  </ul>

  <div class="foot">
    {#if reply}
      <section aria-label="Models on this PC">
        <h2>Models on this PC</h2>
        <ul>
          {#each reply.models as row (row.id)}
            <li class={{ closed: row.state === 'closed' }}>
              <span class="dot {row.state}" aria-hidden="true"></span>
              <span class="text">
                <span>{row.name}</span>
                <span class="state">{modelNote(row)}</span>
                {#if row.problem}<span class="problem">{row.problem}</span>{/if}
              </span>
              {#if row.can_close}
                <button
                  type="button"
                  aria-label="Close the {row.name.toLowerCase()}"
                  title="Close it and free the GPU memory"
                  onclick={() => models.close(row.id)}><Icon name="close" size={12} /></button>
              {/if}
            </li>
          {/each}
        </ul>
        {#if card}
          <span class="bar" aria-hidden="true"><span style:width="{Math.min(100, (100 * card.used_gb) / card.total_gb)}%"></span></span>
          <span class="state">GPU memory {gb(card.used_gb)} of {Math.round(card.total_gb)} GB</span>
        {/if}
        {#if reply.ram}<span class="state">RAM {Math.round(reply.ram.used_gb)} of {Math.round(reply.ram.total_gb)} GB</span>{/if}
        <span class="state">Disk {Math.round(reply.disk_free_gb)} GB free</span>
      </section>
    {/if}
    <a class="link" href="#/saved-voices" aria-current={route.screen === 'saved-voices' ? 'page' : undefined}>
      <Icon name="star" />Saved voices
    </a>
    <a class="link" href="#/settings" aria-current={route.screen === 'settings' ? 'page' : undefined}>
      <Icon name="gear" />Settings
    </a>
  </div>
</nav>

<style>
  nav {
    width: 232px;
    flex: none;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    padding: 18px 12px 12px;
    overflow: auto;
    background: var(--navy);
    color: #fff;
  }
  ul {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  a {
    display: flex;
    gap: 12px;
    align-items: center;
    padding: 8px 12px;
    border-radius: 8px;
    color: #fff;
    text-decoration: none;
  }
  a[aria-current] {
    background: #26365e;
  }
  a[aria-current] .name {
    font-weight: 600;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 0 12px 16px;
    font-size: 19px;
    font-weight: 700;
  }
  .disc {
    width: 28px;
    height: 28px;
    flex: none;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    justify-content: center;
    border: 1.5px solid #7e8db0;
    border-radius: 50%;
    font-size: 14px;
    font-weight: 600;
  }
  .disc.done {
    border-color: #2f4270;
    background: #2f4270;
  }
  a[aria-current] .disc {
    border-color: var(--wheat);
    background: var(--wheat);
    color: var(--navy);
  }
  .text {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-width: 0;
  }
  /* A long file name must not widen the sidebar. */
  .steps .state {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  section .text,
  .steps .state {
    line-height: 1.3;
  }
  .name {
    font-weight: 500;
    line-height: 20px;
  }
  .state {
    font-size: 13px;
    color: #c5cee2;
  }
  .foot {
    margin-top: auto;
    display: flex;
    flex-direction: column;
  }
  section {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 14px 12px 10px;
    border-top: 1px solid #2f4270;
    font-size: 13px;
  }
  h2 {
    margin: 0;
    font-size: 13px;
    font-weight: 600;
  }
  section ul {
    gap: 6px;
  }
  section li {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 24px;
  }
  section li.closed {
    color: #c5cee2;
  }
  .dot {
    width: 9px;
    height: 9px;
    flex: none;
    box-sizing: border-box;
    border: 1.5px solid #7e8db0;
    border-radius: 50%;
  }
  .dot.open,
  .dot.online {
    border-color: #6fd3b4;
    background: #6fd3b4;
  }
  .dot.opening,
  .dot.closing {
    border-color: var(--wheat);
    background: var(--wheat);
  }
  .dot.not_answering {
    border-color: #f2a49d;
    background: #f2a49d;
  }
  .problem {
    color: var(--wheat);
  }
  section button {
    width: 24px;
    height: 24px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    margin-right: -6px;
    padding: 0;
    border: 0;
    border-radius: 4px;
    background: #2f4270;
    color: #fff;
  }
  .bar {
    height: 4px;
    display: flex;
    margin-top: 4px;
    border-radius: 2px;
    background: #2f4270;
  }
  .bar span {
    border-radius: 2px;
    background: #9db2ec;
  }
  .link {
    line-height: 24px;
    font-size: 15px;
  }
</style>
