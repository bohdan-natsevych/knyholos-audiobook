import '@fontsource-variable/golos-text/index.css'
import '@fontsource-variable/literata/index.css'
import { mount } from 'svelte'
import App from './App.svelte'
import './app.css'

mount(App, { target: document.getElementById('app') as HTMLElement })
