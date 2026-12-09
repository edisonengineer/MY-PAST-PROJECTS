# Photo galleries: set-up and posting guide

Gallery address: **https://edisonengineer.github.io/MY-PAST-PROJECTS/gallery/**

How it works:

```
Google Sheet "Galleries"           one row per event (title, date, Drive folder link…)
        │
        └─► Google Drive folder     e.g. "Camporee 2026"
              ├── 01 - Day 1/        ← each sub-folder becomes a collection (tab)
              ├── 02 - Parade/
              ├── 03 - Campfire/
              └── _raw/              ← starts with _ → never shown
```

You never copy links for single photos. Upload to the folder and they appear.

---

## One-time set-up (about 15 minutes)

### 1. Make the Google Sheet

1. Go to <https://sheets.new> and name the file **Website galleries**.
2. Rename the tab at the bottom to **Galleries** (double-click it).
3. Put these headings in row 1 (or use *File → Import* with
   `gallery/galleries-template.csv`):

   | Title | Date | Location | Folder | Cover | Description | Status | Downloads |
   |---|---|---|---|---|---|---|---|

4. Click **Share**. Under *General access*, choose **Anyone with the link** and **Viewer**.
5. Copy the sheet's link from the address bar.

### 2. Get a Google API key

1. Open <https://console.cloud.google.com/> and sign in with the same Google account.
2. At the top, click the project picker, then **New project**. Name it `website-gallery` and click **Create**.
3. Go to **APIs & Services → Library**, search **Google Drive API**, and click **Enable**.
   Do the same for **Google Sheets API**.
4. Go to **APIs & Services → Credentials → Create credentials → API key**. Copy the key.
5. Click the key to edit it, then lock it down:
   - **Application restrictions → Websites**: add
     `https://edisonengineer.github.io/*`
   - **API restrictions → Restrict key**: tick *Google Drive API* and *Google Sheets API*.
   - Click **Save**. It can take up to 5 minutes to start working.

The key is safe to publish on the website. It can only *read* files that are
already shared publicly, and only from your website address.

### 3. Put both in the website

Open `gallery/gallery-config.js` and fill in:

```js
apiKey: 'AIza…your key…',
sheet: 'https://docs.google.com/spreadsheets/d/…your sheet link…',
```

Commit and push. The sample gallery disappears and your galleries show.

---

## Posting a new event (each time)

1. **In Google Drive**, make a folder for the event, e.g. `Camporee 2026`.
2. Inside it, make one sub-folder per part of the event. Numbers set the order
   and are hidden on the site: `01 - Arrival`, `02 - Parade`, `03 - Campfire`, `04 - Sabbath`.
   (Photos put directly in the main folder show as **Highlights**.)
3. Upload the photos into the sub-folders. On the phone, use the Drive app:
   **+ → Upload**, then select many photos at once.
4. Right-click the **main event folder → Share → General access → Anyone with the link → Viewer**.
   Sub-folders and photos inside follow it.
5. Copy the folder link (**Share → Copy link**).
6. Add one row to the sheet:

   | Column | What to type | Example |
   |---|---|---|
   | **Title** | Event name (required) | Camporee 2026 |
   | **Date** | The date, in any form | 20/12/2026 |
   | **Location** | Optional | Kenya |
   | **Folder** | The Drive folder link (required) | https://drive.google.com/drive/folders/1AbC… |
   | **Cover** | Optional: link of one photo for the big cover. Blank = first photo | https://drive.google.com/file/d/1XyZ…/view |
   | **Description** | Optional short text under the cover | Five days of camping… |
   | **Status** | `public` = listed · `unlisted` = only people with the link · `hidden` = off | public |
   | **Downloads** | `yes` / `no` | yes |

7. Done. The gallery's link is `…/gallery/?g=camporee-2026` (the title in lower case
   with dashes). Open the gallery and tap **Share** to copy it for WhatsApp.

Adding more photos later: just upload them to the folder. They show the next time
someone opens the gallery. Changes can take up to 20 minutes for a visitor who
already had the gallery open, because their browser keeps a copy for that long.

---

## What visitors can do

- A full-screen cover, then collections as tabs, with photos in a clean grid that loads as they scroll
- Tap a photo for the full-screen viewer: swipe or use the arrow keys, play a slideshow, share one photo
- **♥ Favourites**, saved on their phone, with a **Send my list** button that sends the
  file names to your WhatsApp (handy for print orders)
- **Download** one photo, or the whole collection or gallery (opens the Drive folder, where
  Google offers *Download all* as a zip)

## Good to know

- **Privacy:** a gallery's photos can be seen by anyone who has the folder or gallery link.
  `unlisted` hides it from the gallery list, but it is not a password. Don't post photos
  the church or parents haven't agreed to share. The gallery pages are kept out of Google search.
- **Photo size:** upload the originals. The site shows Google's resized copies (fast) and
  only the **Download** button gives the full-size file.
- **Order:** photos are sorted by file name. If several phones or cameras took the photos,
  set `sortPhotos: 'taken'` in `gallery/gallery-config.js` to sort by the time each was taken.
- **Hidden folders:** any folder whose name starts with `_` (e.g. `_rejects`) is never shown.
- **Free limits:** Google's free quota is far more than a church site needs
  (thousands of visitors a day).

## If something goes wrong

The page shows the reason. The common ones:

| Message | Fix |
|---|---|
| "API key not valid" | Copy the key again into `gallery-config.js` |
| "…has not been used in project… / is disabled" | Enable *Google Drive API* and *Google Sheets API* (step 2.3), wait 5 minutes |
| "…referer…" | Add `https://edisonengineer.github.io/*` to the key's website restrictions |
| "Requested entity was not found" | The sheet link is wrong, the tab isn't named **Galleries**, or the sheet isn't shared |
| "No photos found" | The Drive folder isn't shared as *Anyone with the link*, or it is empty |
| Grey boxes instead of photos | The photos aren't shared publicly. Re-share the main folder |
