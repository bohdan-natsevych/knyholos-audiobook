# The new page of Knyholos

Served by the app at `/next/`. Needs Node.js 24; run in this folder:

    npm ci           # install
    npm run dev      # the page against an app on 127.0.0.1:4200
    npm run check    # types and Svelte warnings
    npm test         # unit and component tests
    npm run build    # into ../app/static/app: commit it with its source
    npm run e2e      # the built page against the app with fake model servers (app/env, and Microsoft Edge;
                     # not on Windows: Chromium, `npx playwright install chromium` or the path of one in CHROMIUM)
