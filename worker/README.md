# AI CV tailor: Cloudflare Worker

The "Tailor with AI" button on `cv-tailor/` calls this small server. It keeps
the Claude API key secret, takes 1 credit from the Google Sheet, asks Claude
to tailor the CV, cover letter, email and interview questions, and gives the
credit back if Claude fails.

```
browser (cv-tailor/, js/cv-ai.js)
   │  POST /tailor  { login token, job, ticked CV lines }
   ▼
this Worker ──► Google Sheet  "cv-ai-spend"  (checks the login, takes 1 credit)
   │       ──► Claude (claude-opus-5-5, JSON answer)
   │       ──► Google Sheet  "cv-ai-refund" (only if Claude failed)
   ▼
browser: shows the AI version, fact-checked against the CV
```

Credits live in the sheet's **CV AI credits** tab. Every account gets 1 free
tailor; packs (KES 100 for 1, KES 500 for 10) are bought by M-Pesa prompt.
Prices: `CVAI_PACKS` in `tools/google-sheet-script.gs` (and `cvAi.packs` in
`js/config.js`, which is only what the page shows).

## One-time setup (about 15 minutes)

1. **Update the Google Sheet script.** Paste the new `tools/google-sheet-script.gs`
   into Apps Script, save, run **Website ▸ Set up / repair**, then
   **Deploy ▸ Manage deployments ▸ Edit ▸ New version** (same URL).
2. **Get the Worker secret.** In the sheet: **Website ▸ AI CV tailor: show the
   Worker secret**. Copy it.
3. **Get a Claude API key** at <https://platform.claude.com> (Settings ▸ API keys).
   Add some credit and set a monthly spend limit there.
4. **Deploy the Worker** (needs Node.js and a free Cloudflare account):

   ```bash
   cd worker
   npm install
   npx wrangler login
   npx wrangler secret put ANTHROPIC_API_KEY
   npx wrangler secret put SHEET_SECRET
   npx wrangler deploy
   ```

   `wrangler deploy` prints the address, e.g.
   `https://nexus-cv-ai.<your-subdomain>.workers.dev`.
5. **Switch it on in the site.** In `js/config.js` set
   `cvAi.api` to that address + `/tailor`, then commit and push.
6. **Check it:** open `https://nexus-cv-ai.<your-subdomain>.workers.dev/health`.
   It should say `"ready": true`. Then try the button once with your own account.

## Costs

Each AI tailor is one Claude request: roughly KES 15–30 of API usage with a
1–2 page CV, so KES 100 per tailor leaves a good margin. Cloudflare's free
plan covers 100,000 requests a day.

## Settings (`wrangler.toml`)

| Setting | What it does |
|---|---|
| `SHEET_API` | the Google Sheet web app URL (same as `reviewsApi` in `js/config.js`) |
| `ALLOWED_ORIGINS` | pages allowed to call the Worker; add `http://localhost:8000` to test locally |
| `MODEL` | the Claude model, `claude-opus-5-5` |

If Claude declines a request on a safety check, the API retries it on a
suitable model in the same call (`fallbacks: "default"` in `src/index.js`).

## Tests

```bash
cd worker && npm install && npm test        # Worker, with the sheet and Claude faked
node tools/test-cv-sheet.js                 # credits in the sheet script
node tools/test-cv-tailor.js                # applyAi: the fact check on AI text
```

## Giving credits by hand

Add a row to the **CV AI credits** tab: date, the person's email, `5`, `Gift`.
A negative number takes credits away.
