<script lang="ts">
  import { onMount } from 'svelte'
  import EndedCard from './lib/frame/EndedCard.svelte'
  import Footer from './lib/frame/Footer.svelte'
  import JobCard from './lib/frame/JobCard.svelte'
  import LogPanel from './lib/frame/LogPanel.svelte'
  import Messages from './lib/frame/Messages.svelte'
  import NeedsFirst from './lib/frame/NeedsFirst.svelte'
  import Sidebar from './lib/frame/Sidebar.svelte'
  import { connection } from './lib/state/connection.svelte'
  import { facts } from './lib/state/facts.svelte'
  import { files } from './lib/state/files.svelte'
  import { voices } from './lib/state/voices.svelte'
  import { project } from './lib/state/project.svelte'
  import { route } from './lib/state/route.svelte'
  import { schedule } from './lib/state/schedule'
  import Question from './lib/ui/Question.svelte'
  import Book from './screens/book/Book.svelte'
  import Audiobook from './screens/audiobook/Audiobook.svelte'
  import Recording from './screens/recording/Recording.svelte'
  import SavedVoices from './screens/saved-voices/SavedVoices.svelte'
  import Script from './screens/script/Script.svelte'
  import Settings from './screens/settings/Settings.svelte'
  import Voices from './screens/voices/Voices.svelte'

  const f = $derived(facts())
  const loaded = $derived(!!project.status)

  onMount(() => {
    schedule.start()
    return () => schedule.stop()
  })
</script>

<div class="app">
  <Sidebar />
  <main>
    <JobCard />
    <EndedCard />
    <Messages />
    <div class="screen" {@attach el => void el.toggleAttribute('inert', connection.lost)}>
      {#if route.screen === 'book'}
        <Book />
      {:else if route.screen === 'script'}
        <Script />
      {:else if route.screen === 'voices' || route.screen === 'recording'}
        <!-- Nothing until the project is known: else one screen would flash before the other. -->
        {#if !loaded || (route.screen === 'recording' && f.scripted && voices.revision === null)}<span></span>
        {:else if !f.scripted}
          <NeedsFirst
            title={route.screen === 'voices' ? 'Voices need the script' : 'Recording needs the voices'}
            text="The speakers are found while the script is made."
            screen="script"
            button="Go to Script"
          />
        {:else if route.screen === 'recording' && f.voiced < f.speakers && !f.recorded}
          <NeedsFirst
            title="Recording needs the voices"
            text="{f.voiced} of {f.speakers} speakers have a voice."
            screen="voices"
            button="Go to Voices"
          />
        {:else if route.screen === 'voices'}<Voices />
        {:else}<Recording />{/if}
      {:else if route.screen === 'saved-voices'}
        <SavedVoices />
      {:else if route.screen === 'audiobook'}
        <!-- Files of an earlier script stay downloadable while there is none. -->
        {#if !loaded}<span></span>
        {:else if !f.scripted && !files.list.length}
          <NeedsFirst
            title="Audiobook needs the script"
            text="The speakers are found while the script is made."
            screen="script"
            button="Go to Script"
          />
        {:else}<Audiobook />{/if}
      {:else}
        <Settings />
      {/if}
    </div>
    <LogPanel />
    <Footer />
  </main>
  <Question />
</div>
