# Kenya Mechanical / CAD Job Monitor

A daily scraper for Kenyan job portals and career pages. It finds mechanical engineering, CAD and manufacturing jobs, keeps the ones that mention skills such as **SolidWorks, AutoCAD or prototyping**, and **skips listings that require EBK registration**. New matches go to **Discord** and/or **Telegram**.

| File | What it is |
|---|---|
| `job_monitor.py` | The monitor. All settings are in the `CONFIGURATION` block at the top. |
| `application_pack.js` | Builds the application packs (tailored CV, cover letter, email) with the website's CV tailor. |
| `clients.example/` | A sample client profile and CV backup (fake data). |
| `test_job_monitor.py` | Offline tests: `python -m unittest test_job_monitor -v` |
| `.env.example` | Template for your webhook/bot secrets. |
| `../.github/workflows/job-monitor.yml` | The daily GitHub Actions schedule (enabled; see below). |

## Sites it checks

| Site | How |
|---|---|
| BrighterMonday Kenya | Engineering category + keyword searches |
| MyJobMag Kenya | Engineering category + keyword searches |
| Career Point Kenya, JobWeb Kenya, Corporate Staffing, Jobs in Kenya | RSS feed + WordPress keyword-search feeds |
| ReliefWeb (NGO/UN jobs in Kenya) | RSS feed |
| **KenGen** | Careers portal, MyJobMag company page, and a "KenGen" search on every job blog |
| **Bamburi Cement** | Careers page, MyJobMag company page, and a "Bamburi" search on every job blog |

Search terms (`SEARCH_TERMS`) and the role and skill lists come from the CV and portfolio in this repo: CAD tools (SolidWorks, AutoCAD, Inventor, Fusion 360, Revit), design and drafting, 3D modelling, FEA/CFD simulation, prototyping, sheet-metal fabrication, machining, laser cutting, manufacturing, maintenance, graduate-engineer roles and CAD training. Graphic-design jobs are supported but off by default (`INCLUDE_GRAPHIC_DESIGN`). Employers to follow are in `WATCH_COMPANIES`: a post naming one of them (e.g. "13 Vacancies Open At KenGen") is opened and sent if it has a matching role or skill.

Search terms are in `SEARCH_TERMS`; the WordPress blogs are in `WORDPRESS_JOB_SITES` (add any other WordPress job blog by its homepage URL). Not included: KenyaJob.com, Careerjet and Opportunities for Young Kenyans (they show a Cloudflare or "verification required" check to automated requests from GitHub's servers, so they always returned nothing; use their own email alerts), LinkedIn, Indeed and Glassdoor (they block scrapers and forbid it in their terms; use their own saved-search alerts) and Fuzu (pages are built with JavaScript).

## How it decides

1. **Collect:** reads each source in `SOURCES`. RSS feeds are parsed directly. For HTML listing pages, job links are found with a URL regex (`link_pattern`), which survives layout changes better than CSS class names.
2. **Candidate:** the title matches a `ROLE_KEYWORDS` pattern (mechanical, CAD, draughtsman, manufacturing, production/process/maintenance engineer, CNC, ...) or a skill.
3. **Fresh posts only:** skips adverts posted more than **30 days** ago (`MAX_JOB_AGE_DAYS`; `0` turns it off), and adverts whose closing date has passed. The date comes from the feed (RSS `pubDate`), the listing card (*"3 days ago"*, *"Posted: 12 Nov 2026"*), or the job page (the `datePosted`/`validThrough` that job boards publish for Google, or the blog post's publish date). An advert with no readable date is kept, so nothing is lost when a site hides its dates. Alerts show the date, e.g. 🗓 *posted 3 days ago · closes 20 Dec*.
4. **Details:** opens each candidate's job page (up to `MAX_DETAIL_FETCHES` per run) to read the full requirements. Only the advert itself is read: the job data boards publish for Google (JobPosting) if there is one, otherwise the advert's own block, with sidebars, "related/similar jobs" lists, search forms, share buttons and comments removed (`_NOISE`, `_ADVERT_SELECTORS`). So a skill named in another job's sidebar link can't make a job match. Broad skills (product development, maintenance, materials, manufacturing processes) count in the description but not on their own in a title (`TITLE_GENERIC_SKILLS`).
5. **EBK filter:** skips the job if the text mentions EBK, ERB, the Engineers Board of Kenya or "registered engineer" as a requirement. A sentence like *"EBK registration is an added advantage"* does **not** cause a skip, unless that sentence also says *must/required/mandatory*. Set `SKIP_EBK_EVEN_IF_OPTIONAL = True` to skip every mention.
6. **Skill filter:** sends the job only if a `SKILL_KEYWORDS` entry matches (SolidWorks, AutoCAD, prototyping, Inventor, Fusion 360, CATIA, Creo, ANSYS, GD&T, CNC, 3D printing, ...). Set `REQUIRE_SKILL_MATCH = False` to accept any role match.
7. **No repeats:** stores sent and rejected jobs in `seen_jobs.json` (tracking parameters are stripped from URLs). If alert delivery fails, the matches are retried on the next run.
8. **Self-check:** if a source returns 0 listings for 3 runs in a row, you get a warning that its URL or `link_pattern` probably needs updating.

It waits 2 s between requests to the same site, follows `robots.txt`, and retries with backoff.

> **The source URLs and link patterns were not tested against the live sites**, because the build environment could not reach them. Test them on your first run (`--dry-run -v`, below). If a source shows `0 listings`, open the page in a browser, copy the URL of one job, and change that source's `link_pattern` to match it (e.g. `r"/listings/[\w-]+"`). JavaScript-only sites (such as Fuzu) return no links to a plain HTTP scraper, so they are not included.

## Application packs (tailored CV, cover letter and email)

For every new match (up to `MAX_PACKS_PER_RUN` = 8 per run), a second Telegram/Discord message brings:

- **A tailored one-page CV (PDF)** and **a cover letter (PDF)**, built by the website's own CV tailor (`js/cv-tailor-core.js`) from the master CV data (`content/cv.js`, projects, certificates). Lines are picked and ordered for the advert and trimmed to fit one page. Nothing is invented: every line is a line of your real CV, skills you don't have are never claimed, and prep courses never count as certifications.
- **The fit:** which of the advert's tools and skills your CV proves, what's missing, and checks such as "asks for 3+ years' experience".
- **The application email:** the recipient address (only if the advert gives one, and never the job site's own address), a subject line and the email text, ready to copy.

You review each pack and send it yourself; nothing is ever sent to an employer automatically. For a post that lists several vacancies (e.g. "7 Vacancies Open At KenGen") the pack is tailored to the whole post, so choose the role and fine-tune it in the CV tailor on your website.

- Turn off with `APPLICATION_PACKS = False`, or for one run with `--no-packs`.
- Preview without sending: `python job_monitor.py --dry-run --packs-dir packs-preview`.
- Needs Node.js 18+ and the rest of this repository (the CV data and `js/cv-tailor-core.js`). PDFs need Chrome or Chromium (GitHub's runners have it; set `CHROME_PATH` if yours is elsewhere). Without Chrome the CV and letter are sent as HTML files you can open and print.
- Your packs use the CV from the **live website** (nexuscadstudio.github.io): the workflow checks it out and points `CV_SITE_ROOT` at it, so editing the CV on the website is enough. If that checkout fails, or `CV_SITE_ROOT` isn't set (e.g. a local run), the copy of the CV data in this repository (`content/cv.js`, projects, certificates) is used instead.

## Clients (multi-user)

The monitor can run for you **and** for clients (e.g. your trainees) in the same run: clients who connect themselves from your website, and any you add by hand. The job sites are checked once, each job page is opened once, and every listing is matched against each person's own filters. Each person gets their own alerts and their own application packs built from **their** CV.

**With no client profiles, nothing changes:** it runs for you alone, with the settings at the top of `job_monitor.py` and the chat in `TELEGRAM_CHAT_ID`. Once you add clients, you stay in as profile `me` (and you alone get the "source is broken" warnings).

### Easiest: clients connect themselves on your website

A trainee logs in to your **CV tailor**, saves their CV, picks their field (7 engineering fields, 9 health fields such as nursing, clinical officer, pharmacy and medical lab, or graphic design: see `FIELD_PRESETS` in `job_monitor.py`), adds any extra job titles or tools, and taps **Get job alerts on Telegram**. Telegram opens; they press **Start**. That's it: from the next run they get their own jobs and application packs built from their CV. Health clients are matched on the job title's role only (skills such as "treatment" or "inventory" appear in too many unrelated titles), and the EBK filter only applies to engineering fields. Each field's search terms are added to the run only while someone in that field is connected, so runs stay short. You get a Telegram message for each new client, and can switch anyone off by typing `Off` in their Status in the Sheet's **Job alerts** tab. Clients use `/pause`, `/resume`, `/status` and `/stop` in Telegram.

**One-time set-up (about 5 minutes):**
1. Merge the pull request (the website gets the new card; it stays hidden until step 3 is done).
2. Open your Google Sheet → **Extensions → Apps Script**. Select everything, paste the whole of `tools/google-sheet-script.gs`, and save. Then **Deploy → Manage deployments → pencil icon → Version: New version → Deploy**.
3. Reload the Sheet. Menu **Website → Connect the job-alerts Telegram bot**: paste your bot token (from @BotFather) and your own chat id. It connects the bot and shows a key.
4. On GitHub: **Settings → Secrets and variables → Actions → New repository secret**, name `ALERTS_KEY`, value: that key.

Notes: once the bot is connected to the Sheet, the `getUpdates` link no longer shows messages (the Sheet receives them instead); you don't need it any more. Website clients are identified by a short code (like `a1b2c3d4`) in the run logs, never by name or email. If you connect your own Telegram on the website too, you won't get alerts twice: the monitor skips a website client whose chat is already set up.

### Adding a client by hand
For anyone who doesn't use the website:

1. **Their CV:** they open your CV tailor, fill in **My CV**, and click **Download backup**. They send you the `.json` file. (No CV = alerts only, no packs.)
2. **Their Telegram chat id:** they message your bot, then you open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy their `"chat":{"id":...}`. All clients use your one bot (`TELEGRAM_BOT_TOKEN`).
3. **Their profile:** copy `clients.example/c01.json` to `clients/c02.json` (the `clients/` folder is git-ignored) and put their CV file next to it. Fields:

| Field | Meaning |
|---|---|
| `id` | A short code like `c02`. **Never a name**: ids appear in the (public) GitHub Actions logs. |
| `name` | For you only; never logged or sent anywhere. |
| `telegram_chat_id` / `discord_webhook` | Where their alerts go. |
| `cv` | Their CV tailor backup file name (in the same folder), or `"website"` for your own CV. |
| `include_default_keywords` | `true` (default) = your mechanical/CAD keywords **plus** theirs. `false` = only theirs (e.g. a civil engineer). |
| `role_keywords`, `skill_keywords`, `search_terms`, `watch_companies`, `exclude_title_patterns` | Their filters. Plain words are fine (case doesn't matter); regular expressions work too. Their search terms and companies are added to the shared scrape. |
| `skip_ebk`, `skip_ebk_even_if_optional`, `require_skill_match` | Same meaning as your settings. A registered engineer can set `"skip_ebk": false`. |
| `application_packs`, `max_packs_per_run` | Packs on/off and how many per run. |
| `active` | `false` pauses them (their history is kept). |

4. **Test it:** `python job_monitor.py --client c02 --dry-run --packs-dir packs-preview` shows their matches and builds their packs into `packs-preview/c02/` without sending anything. `--test-alert` sends a test message to everyone.

### Running clients on GitHub Actions
Client profiles and CVs are personal data, so they must never be committed to this public repo. Instead:
```bash
python job_monitor.py --export-clients > /tmp/clients.json
```
then paste that one line into a repository secret named `CLIENTS_JSON` (Settings → Secrets and variables → Actions). The workflow passes it to the monitor. GitHub limits a secret to 48 KB (about 5–10 clients with CVs); the command warns you if you go over. Update the secret whenever you add or change a client.

This is fine for a free trial with a few people. For paying clients, move the monitor to a small paid server: GitHub's terms don't allow Actions to run a commercial service, and a server can keep the `clients/` folder privately.

**Privacy:** tell clients what you keep (their CV, chat id and filters), why, and that you delete it when they ask. To delete: remove their profile and CV, update the secret, and their history disappears from `seen_jobs.json` after 120 days (or delete their entry under `"clients"` straight away).

## Quick start (locally)

```bash
pip install -r requirements.txt
cp .env.example .env        # then fill in Discord and/or Telegram
python job_monitor.py --test-alert   # checks the alert channel
python job_monitor.py --dry-run -v   # shows what it would send
python job_monitor.py                # real run
```

**Discord webhook:** Server Settings → Integrations → Webhooks → New Webhook → Copy URL.
**Telegram bot:** message `@BotFather`, send `/newbot` and copy the token. Then send your bot a message, open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id`.

## Hosting on PythonAnywhere (daily schedule)

### ⚠️ Read this first: free-tier limits
- **Outbound allowlist.** Free accounts can only reach sites on PythonAnywhere's allowlist. Discord and Telegram's APIs are commonly used there, but **Kenyan job portals are probably not on it**. A blocked site shows up in the log as `ProxyError ... Tunnel connection failed: 403 Forbidden`. You can ask for a site to be added through their *Requesting Allowlist additions* page, but they mainly add sites with public APIs, so expect refusals for job boards. A paid account has no allowlist.
- **Scheduled tasks on new free accounts.** PythonAnywhere's help pages say the *one daily scheduled task* on the free plan applies to accounts created **before 15 Jan 2026**. Check your account's **Tasks** tab. If it has no free task, use a paid plan or the GitHub Actions option below.
- **Keep it active.** Free scheduled tasks stop if you don't log in. PythonAnywhere emails you about every 4 weeks; click the link or log in to keep the task running.

### Steps
1. Sign up at pythonanywhere.com and open a **Bash console** (Consoles → Bash).
2. Get the code:
   ```bash
   git clone https://github.com/<you>/<repo>.git
   ```
   ```bash
   cd ~/<repo>/kenya-job-monitor
   ```
   (Or upload the files in the **Files** tab to `/home/<username>/kenya-job-monitor/`.)
3. Install the dependencies for your user (most are already installed on PythonAnywhere):
   ```bash
   python3.12 -m pip install --user -r requirements.txt
   ```
4. Add your secrets:
   ```bash
   cp .env.example .env && nano .env
   ```
   ```bash
   chmod 600 .env
   ```
   Scheduled tasks don't load your `.bashrc`, which is why the script reads `.env` from its own folder.
5. Test it in the console:
   ```bash
   python3.12 job_monitor.py --test-alert
   ```
   ```bash
   python3.12 job_monitor.py --dry-run -v
   ```
   If every source shows `403 Forbidden`, you have hit the allowlist limit described above.
6. **Tasks** tab → *Create a daily task*:
   - **Time (UTC):** e.g. `04:15` (07:15 Nairobi time; EAT is UTC+3)
   - **Command:**
     ```bash
     cd /home/<username>/kenya-job-monitor && python3.12 job_monitor.py
     ```
7. Check that it works: the task's **log** link shows each run's output. The script also writes `job_monitor.log` (rotated, max ~1.5 MB) next to itself. It exits with code 2 if no source could be fetched.

## Free alternative: GitHub Actions

GitHub-hosted runners have no site allowlist, and a once-a-day run fits easily within the free minutes.

The workflow is at `.github/workflows/job-monitor.yml` and runs twice a day, at 04:17 and 14:17 UTC (07:17 and 17:17 Nairobi time). It only runs on schedule once it is on the repository's default branch.

1. Merge it into the default branch.
2. Add the repository secrets `DISCORD_WEBHOOK_URL` and/or `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
3. Use **Actions → Kenya job monitor → Run workflow** to test it. `seen_jobs.json` is kept between runs in the Actions cache.
4. To see what an alert with its application pack looks like, choose **Run workflow → mode: sample**. It sends you one alert with the tailored CV, cover letter and email, built from a real recent advert (or a built-in example advert if none matches), and remembers nothing. To get a different advert, type words to leave out in **skip** (e.g. `octavia` to skip Octavia Carbon adverts). Locally: `python job_monitor.py --sample-pack` (add `--client c01` to send it to a client, `--sample-skip octavia` to skip adverts).

Notes: GitHub can delay scheduled runs at busy times. In a public repo, scheduled workflows are paused after 60 days with no repository activity; re-enable them in the Actions tab.

## Adding company career pages

Add an entry to `SOURCES`:

```python
{
    "name": "Some Manufacturer – Careers",
    "type": "html",
    "url": "https://www.example.co.ke/careers",
    "link_pattern": r"/careers/[\w-]+",   # matches each vacancy's URL
    "title_is_role": True,                # every link is a vacancy; skip the title check
},
```

If the company's site is WordPress, try `https://site/feed/` as `"type": "rss"` first.
