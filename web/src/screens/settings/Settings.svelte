<!-- Every setting, one section at a time. Each is saved when it is changed. -->
<script lang="ts">
  import { onMount, untrack } from 'svelte'
  import { SECTIONS } from '../../lib/settings/list'
  import { notices } from '../../lib/state/notices.svelte'
  import { route } from '../../lib/state/route.svelte'
  import { settings } from '../../lib/state/settings.svelte'
  import Card from '../../lib/ui/Card.svelte'
  import Field from './Field.svelte'
  import FolderField from './FolderField.svelte'
  import PromptField from './PromptField.svelte'

  const section = $derived(SECTIONS.find(each => each.id === route.section) ?? SECTIONS[0]!)
  const language = $derived(settings.config?.language)
  let top = $state<HTMLElement>()

  // Another section begins at its top.
  $effect(() => {
    void section
    untrack(() => top?.parentElement && (top.parentElement.scrollTop = 0))
  })
  $effect(() => {
    if (language && section.id === 'prompts') void settings.loadPrompts(language).catch(error => notices.failed(error))
  })
  onMount(() => void settings.refresh().catch(() => {})) // the poll asks again
</script>

<div class="settings" bind:this={top}>
  <h1>Settings</h1>
  <div class="panes">
    <nav aria-label="Sections">
      {#each SECTIONS as each (each.id)}
        <a href="#/settings/{each.id}" aria-current={each === section ? 'page' : undefined}>{each.title}</a>
      {/each}
    </nav>
    {#if settings.config && settings.capabilities}
      <div class="groups">
        {#each section.groups as group (section.id + group.title)}
          <Card class="group" aria-label={group.title}>
            <div class="head">
              <h2>{group.title}</h2>
              {#if group.about}<div class="sub">{group.about}</div>{/if}
            </div>
            {#each group.settings as setting (setting.key)}
              {#if setting.control.type === 'long' || setting.control.type === 'prompt'}<PromptField {setting} />
              {:else if setting.control.type === 'folder'}<FolderField {setting} />
              {:else}<Field {setting} />{/if}
            {/each}
          </Card>
        {/each}
      </div>
    {/if}
  </div>
</div>

<style>
  .settings {
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 22px 32px 32px;
  }
  h1 {
    margin: 0;
  }
  .panes {
    display: flex;
    align-items: flex-start;
    gap: 28px;
  }
  nav {
    position: sticky;
    top: 22px;
    width: 170px;
    flex: none;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  a {
    min-height: 44px;
    display: flex;
    align-items: center;
    padding: 0 14px;
    border-radius: 8px;
    color: var(--ink);
    font-weight: 500;
    text-decoration: none;
  }
  a[aria-current] {
    background: var(--tint);
  }
  .groups {
    flex: 1;
    min-width: 0;
    max-width: 940px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .groups :global(.group) {
    padding: 18px 20px 6px;
  }
  .head {
    margin-bottom: 12px;
  }
</style>
