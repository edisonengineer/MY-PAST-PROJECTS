/* =========================================================================
   Photo galleries, in the style of a client-gallery site.
     gallery/                 → list of galleries (from the Google Sheet)
     gallery/?g=<slug>        → one gallery: cover, collections, photo grid
     gallery/?g=<slug>&c=<collection>#p=<photo id>  → opens straight on a photo
   Data: one Google Sheet row per event → one Google Drive folder per event.
   Sub-folders of the event folder become the gallery's collections.
   Settings: gallery/gallery-config.js   Set-up: gallery/SETUP.md
   ========================================================================= */
(function () {
    'use strict';

    const CFG = Object.assign({
        brand: 'Gallery', tagline: '', apiKey: '', sheet: '', sheetTab: 'Galleries', sortPhotos: 'name',
        rootCollectionName: 'Highlights', slideshowSeconds: 4, galleries: []
    }, window.GALLERY_CONFIG || {});
    const SITE = window.SITE_CONFIG || {};
    const FOLDER = 'application/vnd.google-apps.folder';
    const app = document.getElementById('app');
    const sheetId = ((CFG.sheet || '').match(/\/d\/([-\w]{20,})/) || (CFG.sheet || '').match(/^([-\w]{20,})$/) || [])[1] || '';
    const DEMO = !CFG.apiKey || (!sheetId && !(CFG.galleries || []).length);

    /* ---------- Small helpers ---------- */
    function h(tag, props, ...kids) {
        const n = document.createElement(tag);
        for (const [k, v] of Object.entries(props || {})) {
            if (v == null || v === false) continue;
            if (k === 'class') n.className = v;
            else if (k === 'text') n.textContent = v;
            else if (k === 'html') n.innerHTML = v;            // only ever used with the icons below
            else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
            else if (k === 'style') n.style.cssText = v;
            else n.setAttribute(k, v === true ? '' : v);
        }
        for (const c of kids.flat()) if (c != null && c !== false) n.append(c);
        return n;
    }
    const ICON = {
        heart: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20.3s-7.5-4.6-9.3-9.2C1.4 7.7 3.6 4.5 7 4.5c2 0 3.5 1.1 5 3 1.5-1.9 3-3 5-3 3.4 0 5.6 3.2 4.3 6.6-1.8 4.6-9.3 9.2-9.3 9.2z"/></svg>',
        download: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19.5h14"/></svg>',
        share: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.6 10.7l6.8-3.9m-6.8 6.5 6.8 3.9"/><circle cx="18" cy="5.5" r="2.5"/><circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="18.5" r="2.5"/></svg>',
        play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5z"/></svg>',
        pause: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14M16 5v14"/></svg>',
        close: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>',
        prev: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>',
        next: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>',
        down: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 9l7 7 7-7"/></svg>',
        whatsapp: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20l1.2-4.2A8 8 0 1 1 8.4 19z"/><path d="M9 8.8c0 3.3 2.9 6.2 6.2 6.2l1.3-1.6-2-1-1 .9a5 5 0 0 1-2.8-2.8l.9-1-1-2z"/></svg>',
        grid: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="6.5" height="6.5"/><rect x="13.5" y="4" width="6.5" height="6.5"/><rect x="4" y="13.5" width="6.5" height="6.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5"/></svg>'
    };
    const icon = (name) => h('span', { class: 'ico', html: ICON[name] });
    const slugify = (s) => String(s || '').toLowerCase().normalize('NFKD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
    // "01 - Parade" → "Parade": number folders to put them in order without showing the number
    const cleanName = (s) => String(s || '').replace(/^\s*\d+\s*[-_.)]\s*/, '').trim() || s;
    const baseName = (s) => String(s || '').replace(/\.[a-z0-9]{2,5}$/i, '');
    const driveId = (s) => {
        s = String(s || '').trim();
        const m = s.match(/\/folders\/([-\w]{10,})/) || s.match(/\/d\/([-\w]{10,})/) || s.match(/[?&]id=([-\w]{10,})/) || s.match(/^([-\w]{10,})$/);
        return m ? m[1] : '';
    };
    const store = {
        get(k, d) { try { const v = JSON.parse(localStorage.getItem(k)); return v == null ? d : v; } catch (e) { return d; } },
        set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } }
    };
    const memo = {   // short-lived cache so going back and forth between galleries is instant
        get(k) { try { const v = JSON.parse(sessionStorage.getItem('gal:' + k)); return v && v.t > Date.now() - 20 * 60e3 ? v.d : null; } catch (e) { return null; } },
        set(k, d) { try { sessionStorage.setItem('gal:' + k, JSON.stringify({ t: Date.now(), d })); } catch (e) { /* too big or private mode */ } }
    };
    const track = (name) => { if (window.track) window.track('gallery-' + name); };

    let toastTimer;
    function toast(text) {
        let t = document.querySelector('.toast');
        if (!t) { t = h('div', { class: 'toast', role: 'status' }); document.body.append(t); }
        t.textContent = text;
        t.classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => t.classList.remove('show'), 2600);
    }

    async function share(title, url) {
        if (navigator.share) {
            try { await navigator.share({ title, url }); track('share'); return; } catch (e) { if (e && e.name === 'AbortError') return; }
        }
        try { await navigator.clipboard.writeText(url); toast('Link copied'); track('share'); }
        catch (e) { window.prompt('Copy this link:', url); }
    }

    /* ---------- Dates ---------- */
    function parseDate(v) {
        if (v == null || v === '') return null;
        if (typeof v === 'number') return new Date(Date.UTC(1899, 11, 30) + Math.round(v) * 864e5);   // sheet date number
        const s = String(v).trim();
        let m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
        if (m) return new Date(Date.UTC(+m[1], m[2] - 1, +m[3]));
        m = s.match(/^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$/);                  // day first (Kenya)
        if (m) return new Date(Date.UTC(+m[3], m[2] - 1, +m[1]));
        const t = Date.parse(s);
        return isNaN(t) ? null : new Date(t);
    }
    const fmtDate = (d, raw) => d ? d.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }) : (raw || '');

    /* ---------- Google APIs ---------- */
    class GalleryError extends Error { constructor(msg, hint) { super(msg); this.hint = hint; } }

    async function api(url) {
        let res, body;
        try { res = await fetch(url); body = await res.json(); }
        catch (e) { throw new GalleryError('Could not reach Google.', 'Check your internet connection and try again.'); }
        if (res.ok) return body;
        const msg = (body && body.error && body.error.message) || ('Error ' + res.status);
        let hint = '';
        if (/API key not valid|API_KEY_INVALID/i.test(msg)) hint = 'The API key in gallery/gallery-config.js is wrong. Copy it again from the Google Cloud console.';
        else if (/has not been used|is disabled|SERVICE_DISABLED/i.test(msg)) hint = 'Turn on the Google Drive API and the Google Sheets API for this key\'s project in the Google Cloud console, wait a few minutes, then reload.';
        else if (/referer|referrer/i.test(msg)) hint = 'The API key is restricted to other websites. Add this site\'s address under "Website restrictions" for the key.';
        else if (res.status === 403 || res.status === 404) hint = 'Make sure the Google Sheet is shared as "Anyone with the link → Viewer", and that the sheet link and tab name in gallery/gallery-config.js are right.';
        throw new GalleryError(msg, hint);
    }

    async function driveList(q) {
        const files = [];
        let token = '';
        do {
            const p = new URLSearchParams({
                q, key: CFG.apiKey, pageSize: '1000', orderBy: 'folder,name_natural',
                fields: 'nextPageToken,files(id,name,mimeType,thumbnailLink,imageMediaMetadata(width,height,rotation,time))',
                supportsAllDrives: 'true', includeItemsFromAllDrives: 'true'
            });
            if (token) p.set('pageToken', token);
            const j = await api('https://www.googleapis.com/drive/v3/files?' + p);
            files.push(...(j.files || []));
            token = j.nextPageToken;
        } while (token);
        return files;
    }

    const isImage = (f) => /^image\//.test(f.mimeType || '');
    const skipFolder = (f) => /^[_.]/.test(f.name);   // "_raw", ".private": never shown

    function toPhoto(f) {
        const m = f.imageMediaMetadata || {};
        let w = m.width || 3, hgt = m.height || 2;
        if (m.rotation === 1 || m.rotation === 3) [w, hgt] = [hgt, w];
        return { id: f.id, name: f.name, w, h: hgt, thumb: f.thumbnailLink || '', taken: m.time || '' };
    }

    // All images in a folder, plus those in its sub-folders (depth levels down)
    async function folderImages(id, depth) {
        const items = await driveList(`'${id}' in parents and trashed = false`);
        const out = items.filter(isImage).map((f) => toPhoto(f));
        if (depth > 0) {
            for (const sub of items.filter((f) => f.mimeType === FOLDER && !skipFolder(f))) out.push(...await folderImages(sub.id, depth - 1));
        }
        return out;
    }

    function sortPhotos(list) {
        if (CFG.sortPhotos === 'taken') list.sort((a, b) => (a.taken || '￿').localeCompare(b.taken || '￿') || a.name.localeCompare(b.name, undefined, { numeric: true }));
        return list;
    }

    async function loadCollections(g) {
        if (g.demo) return g.collections;
        const cached = memo.get('photos:' + g.folderId);
        if (cached) return cached;
        const items = await driveList(`'${g.folderId}' in parents and trashed = false`);
        const folders = items.filter((f) => f.mimeType === FOLDER && !skipFolder(f));
        const root = items.filter(isImage).map((f) => toPhoto(f));
        const cols = root.length ? [{ name: folders.length ? CFG.rootCollectionName : 'All photos', id: g.folderId, photos: root }] : [];
        cols.push(...await Promise.all(folders.map(async (f) => ({ name: cleanName(f.name), id: f.id, photos: await folderImages(f.id, 2) }))));
        const out = cols.filter((c) => c.photos.length).map((c, i) => ({ name: c.name, id: c.id, photos: sortPhotos(c.photos).map((p) => Object.assign(p, { c: i })) }));
        memo.set('photos:' + g.folderId, out);
        return out;
    }

    // First image of a gallery, for its cover when the sheet gives none
    async function firstImage(folderId, depth) {
        const items = await driveList(`'${folderId}' in parents and trashed = false`);
        const img = items.find(isImage);
        if (img) return img.id;
        if (depth <= 0) return '';
        for (const f of items.filter((x) => x.mimeType === FOLDER && !skipFolder(x))) { const id = await firstImage(f.id, depth - 1); if (id) return id; }
        return '';
    }

    /* ---------- The galleries list (Google Sheet) ---------- */
    function rowToGallery(r, i) {
        const get = (...keys) => { for (const k of keys) if (r[k] != null && String(r[k]).trim() !== '') return r[k]; return ''; };
        const title = String(get('title', 'event', 'name')).trim();
        const folderId = driveId(get('folder', 'drive folder', 'folder link', 'link'));
        if (!title || !folderId) return null;
        const rawDate = get('date');
        const date = parseDate(rawDate);
        const status = String(get('status', 'visible', 'show') || 'public').trim().toLowerCase();
        const downloads = String(get('downloads', 'download') || 'yes').trim().toLowerCase();
        return {
            slug: slugify(get('slug') || title),
            title,
            date, dateText: fmtDate(date, typeof rawDate === 'string' ? rawDate : ''),
            location: String(get('location', 'place', 'venue')).trim(),
            description: String(get('description', 'about', 'notes')).trim(),
            folderId,
            coverId: driveId(get('cover', 'cover photo')),
            status: /^(no|false|hidden|hide|draft|private|0)$/.test(status) ? 'hidden' : /unlisted|link/.test(status) ? 'unlisted' : 'public',
            downloads: !/^(no|false|off|0)$/.test(downloads),
            order: i
        };
    }

    async function loadGalleries() {
        if (DEMO) return demoGalleries();
        let rows = [];
        if (sheetId) {
            const cached = memo.get('sheet:' + sheetId);
            if (cached) rows = cached;
            else {
                const p = new URLSearchParams({ key: CFG.apiKey, valueRenderOption: 'UNFORMATTED_VALUE', dateTimeRenderOption: 'SERIAL_NUMBER' });
                const j = await api(`https://sheets.googleapis.com/v4/spreadsheets/${sheetId}/values/${encodeURIComponent(CFG.sheetTab || 'Galleries')}?` + p);
                const [head = [], ...body] = j.values || [];
                const keys = head.map((x) => String(x).trim().toLowerCase());
                rows = body.map((r) => Object.fromEntries(keys.map((k, i) => [k, r[i] == null ? '' : r[i]])));
                memo.set('sheet:' + sheetId, rows);
            }
        }
        const fromConfig = (CFG.galleries || []).map((g) => Object.fromEntries(Object.entries(g).map(([k, v]) => [k.toLowerCase(), v])));
        const list = rows.concat(fromConfig).map(rowToGallery).filter(Boolean).filter((g) => g.status !== 'hidden');
        // Newest first; galleries without a date keep the sheet's order, after the dated ones
        list.sort((a, b) => (b.date ? b.date.getTime() : -Infinity) - (a.date ? a.date.getTime() : -Infinity) || a.order - b.order);
        const seen = new Set();
        list.forEach((g) => { let s = g.slug, n = 2; while (seen.has(s)) s = g.slug + '-' + n++; g.slug = s; seen.add(s); });
        return list;
    }

    /* ---------- Image addresses (Google Drive), with fall-backs ---------- */
    // Google serves a resized copy of each Drive photo, so the page never downloads the 8 MB originals.
    // Several addresses work for public files; the first one that loads is remembered for the rest.
    let prefer = 0;   // index into the three address styles below
    function sources(p, size) {
        if (p.local) return [{ k: 0, url: size > 900 && p.full ? p.full : p.url }];
        const all = [
            `https://lh3.googleusercontent.com/d/${p.id}=s${size}`,
            p.thumb ? p.thumb.replace(/=s\d+[^/]*$/, '') + '=s' + size : '',
            `https://drive.google.com/thumbnail?id=${p.id}&sz=s${size}`
        ];
        return [0, 1, 2].map((d) => (prefer + d) % 3).filter((k) => all[k]).map((k) => ({ k, url: all[k] }));
    }
    function setSrc(img, p, size, onFail) {
        const list = sources(p, size);
        let i = 0;
        img.onerror = () => {
            if (++i < list.length) { img.src = list[i].url; return; }
            img.onerror = null;
            const box = img.closest && img.closest('.tile, .card-cover, .cover');
            if (onFail) onFail(); else if (box) box.classList.add('broken');
        };
        img.onload = () => { img.classList.add('loaded'); if (i > 0 && !p.local) prefer = list[i].k; };
        img.src = list[0].url;
    }
    const sizeFor = (cssPx) => { const want = cssPx * Math.min(window.devicePixelRatio || 1, 2); return [400, 600, 800, 1000, 1200, 1600, 2000, 2400].find((s) => s >= want) || 2400; };
    const downloadUrl = (p) => p.local ? (p.full || p.url) : `https://drive.google.com/uc?export=download&id=${p.id}`;
    const folderUrl = (id) => `https://drive.google.com/drive/folders/${id}`;

    /* ---------- Page shell ---------- */
    function siteHome() { return '../index.html'; }

    function demoBanner() {
        if (!DEMO) return null;
        return h('div', { class: 'demo-banner' },
            h('strong', { text: 'Sample gallery. ' }),
            'Connect your Google Drive in ', h('code', { text: 'gallery/gallery-config.js' }), ' (steps in ', h('code', { text: 'gallery/SETUP.md' }), ').');
    }

    function footer() {
        return h('footer', { class: 'g-footer' },
            h('a', { class: 'brand-mark', href: './', text: CFG.brand }),
            h('p', { text: '© ' + new Date().getFullYear() + ' ' + CFG.brand + '. Photos may not be used for commercial purposes without permission.' }),
            h('p', {}, h('a', { href: siteHome(), text: 'Main website' }), ' · ', h('a', { href: './', text: 'All galleries' }),
                SITE.whatsapp ? [' · ', h('a', { href: 'https://wa.me/' + SITE.whatsapp, target: '_blank', rel: 'noopener', text: 'WhatsApp' })] : null));
    }

    function showError(err, back) {
        document.title = 'Gallery | ' + CFG.brand;
        app.replaceChildren(
            demoBanner() || '',
            h('div', { class: 'msg' },
                h('h1', { text: err.title || 'Something went wrong' }),
                h('p', { text: err.message }),
                err.hint ? h('p', { class: 'hint', text: err.hint }) : null,
                h('p', {}, back ? h('a', { class: 'btn', href: './', text: 'All galleries' }) : h('button', { class: 'btn', type: 'button', 'data-reload': true, text: 'Try again' }))));
    }

    /* =====================================================================
       LIST OF GALLERIES
       ===================================================================== */
    function renderList(galleries) {
        document.title = (CFG.tagline || 'Galleries') + ' | ' + CFG.brand;
        const shown = galleries.filter((g) => g.status === 'public');
        const grid = h('div', { class: 'cards' });
        const search = shown.length > 6 ? h('input', { class: 'search', type: 'search', placeholder: 'Search galleries', 'aria-label': 'Search galleries' }) : null;

        const draw = (q) => {
            q = (q || '').toLowerCase();
            const list = shown.filter((g) => !q || (g.title + ' ' + g.location + ' ' + g.dateText).toLowerCase().includes(q));
            grid.replaceChildren(...list.map(card));
            if (!list.length) grid.append(h('p', { class: 'empty', text: shown.length ? 'No gallery matches your search.' : 'No galleries yet. Add a row to the Google Sheet and it appears here.' }));
        };
        if (search) search.addEventListener('input', () => draw(search.value));

        app.replaceChildren(
            demoBanner() || '',
            h('header', { class: 'list-head' },
                h('a', { class: 'brand-mark', href: siteHome(), text: CFG.brand }),
                h('h1', { text: CFG.tagline || 'Galleries' }),
                h('p', { class: 'sub', text: shown.length + (shown.length === 1 ? ' gallery' : ' galleries') }),
                search),
            h('main', { id: 'main' }, grid),
            footer());
        draw('');
    }

    function card(g) {
        const img = h('img', { alt: '', loading: 'lazy', decoding: 'async' });
        const cover = h('div', { class: 'card-cover' }, img);
        const width = Math.min(700, window.innerWidth);
        if (g.demo) setSrc(img, g.collections[0].photos[g.coverIndex || 0], sizeFor(width));
        else if (g.coverId) setSrc(img, { id: g.coverId }, sizeFor(width));
        else firstImage(g.folderId, 2).then((id) => id ? setSrc(img, { id }, sizeFor(width)) : cover.classList.add('broken')).catch(() => cover.classList.add('broken'));
        return h('a', { class: 'card', href: '?g=' + encodeURIComponent(g.slug) },
            cover,
            h('div', { class: 'card-text' },
                h('h2', { text: g.title }),
                h('p', { text: [g.dateText, g.location].filter(Boolean).join(' · ') })));
    }

    /* =====================================================================
       ONE GALLERY
       ===================================================================== */
    const S = { g: null, cols: [], active: 0, list: [], favs: new Set(), shown: 0, colCount: 0, colEls: [], colH: [], large: false };

    async function renderGallery(g) {
        S.g = g;
        S.favs = new Set(store.get('gallery-fav:' + g.slug, []));
        S.large = store.get('gallery-large', false);
        document.title = g.title + ' | ' + CFG.brand;

        // Cover first, while the photo list loads
        const coverImg = h('img', { alt: '', fetchpriority: 'high' });
        const cover = h('section', { class: 'cover' },
            coverImg,
            h('div', { class: 'cover-shade' }),
            h('div', { class: 'cover-text' },
                h('h1', { text: g.title }),
                h('p', { class: 'cover-date', text: [g.dateText, g.location].filter(Boolean).join('  ·  ') }),
                h('button', { class: 'btn-ghost', type: 'button', onclick: () => document.getElementById('main').scrollIntoView({ behavior: 'smooth' }) }, 'View gallery')),
            h('a', { class: 'cover-brand', href: './', text: CFG.brand }),
            h('button', { class: 'cover-down', type: 'button', 'aria-label': 'Scroll to photos', onclick: () => document.getElementById('main').scrollIntoView({ behavior: 'smooth' }) }, icon('down')));
        const coverSize = sizeFor(Math.max(window.innerWidth, window.innerHeight));
        if (g.coverId) setSrc(coverImg, { id: g.coverId }, coverSize);

        const bar = h('div', { class: 'bar' });
        const tabs = h('nav', { class: 'tabs', 'aria-label': 'Collections' });
        const tools = h('div', { class: 'collection-tools' });
        const grid = h('div', { class: 'grid', role: 'list' });
        const sentinel = h('div', { class: 'sentinel', 'aria-hidden': 'true' });
        const status = h('div', { class: 'status' }, h('span', { class: 'spinner', 'aria-hidden': 'true' }), h('span', { text: 'Loading photos…' }));
        S.el = { cover, coverImg, bar, tabs, tools, grid, sentinel, status };

        app.replaceChildren(demoBanner() || '', cover,
            h('div', { class: 'sticky' }, bar, tabs),
            h('main', { id: 'main', class: 'photos' },
                g.description ? h('p', { class: 'intro', text: g.description }) : null,
                tools, status, grid, sentinel),
            footer());

        try { S.cols = await loadCollections(g); }
        catch (e) { status.replaceChildren(h('p', { text: e.message }), e.hint ? h('p', { class: 'hint', text: e.hint }) : ''); return; }

        if (!S.cols.length) {
            status.replaceChildren(h('p', { text: 'No photos found in this gallery yet.' }),
                h('p', { class: 'hint', text: 'Check that the Google Drive folder is shared as "Anyone with the link → Viewer" and has photos (JPG, PNG, HEIC…) in it or in its sub-folders.' }));
            return;
        }
        status.remove();
        const firstPhoto = S.cols[0].photos[0];
        if (!g.coverId) setSrc(coverImg, g.demo ? g.collections[0].photos[g.coverIndex || 0] : firstPhoto, coverSize);
        S.total = S.cols.reduce((n, c) => n + c.photos.length, 0);

        drawBar();
        // Start on the collection in the address (?c=), else the first one; open a photo from #p=
        const params = new URLSearchParams(location.search);
        const startPhoto = (location.hash.match(/p=([-\w]+)/) || [])[1];
        let start = Math.max(0, S.cols.findIndex((c) => slugify(c.name) === params.get('c')));
        if (params.get('c') === 'favourites' && S.favs.size) start = 'fav';
        if (startPhoto) { const at = S.cols.findIndex((c) => c.photos.some((p) => p.id === startPhoto)); if (at >= 0) start = at; }
        select(start, true);
        if (startPhoto) { const i = S.list.findIndex((p) => p.id === startPhoto); if (i >= 0) openLightbox(i, true); }

        new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) fill(); }, { rootMargin: '1200px 0px' }).observe(sentinel);
        let rt;
        window.addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(() => { if (columnCount() !== S.colCount) layout(false); }, 150); });
        track('view');
    }

    function drawBar() {
        const g = S.g;
        const favBtn = h('button', { class: 'tool fav-count', type: 'button', title: 'Favourites', 'aria-label': 'Show favourites', onclick: () => S.favs.size ? select('fav') : toast('Tap the ♥ on a photo to add it to your favourites') },
            icon('heart'), h('span', { class: 'n', text: S.favs.size ? String(S.favs.size) : '' }));
        const actions = [
            favBtn,
            g.downloads && !g.demo ? h('a', { class: 'tool', href: folderUrl(g.folderId), target: '_blank', rel: 'noopener', title: 'Download all photos (opens Google Drive)', 'aria-label': 'Download all photos', onclick: () => track('download-all') }, icon('download')) : null,
            h('button', { class: 'tool', type: 'button', title: 'Share gallery', 'aria-label': 'Share gallery', onclick: () => share(g.title, location.origin + location.pathname + '?g=' + encodeURIComponent(g.slug)) }, icon('share')),
            h('button', { class: 'tool', type: 'button', title: 'Slideshow', 'aria-label': 'Play slideshow', onclick: () => { if (S.list.length) { openLightbox(0); play(true); } } }, icon('play')),
            h('button', { class: 'tool size-toggle' + (S.large ? ' on' : ''), type: 'button', title: 'Larger photos', 'aria-label': 'Toggle larger photos', 'aria-pressed': String(S.large), onclick: (e) => { S.large = !S.large; store.set('gallery-large', S.large); e.currentTarget.classList.toggle('on', S.large); e.currentTarget.setAttribute('aria-pressed', String(S.large)); layout(true); } }, icon('grid'))
        ];
        S.el.bar.replaceChildren(
            h('div', { class: 'bar-title' },
                h('a', { href: './', class: 'bar-brand', text: CFG.brand }),
                h('span', { class: 'bar-name', text: g.title })),
            h('div', { class: 'bar-tools' }, actions));
        S.el.favCount = favBtn;
        drawTabs();
    }

    function drawTabs() {
        const tabs = S.cols.map((c, i) => h('button', { type: 'button', class: 'tab' + (S.active === i ? ' on' : ''), 'aria-current': S.active === i ? 'true' : null, onclick: () => select(i) },
            c.name, h('small', { text: String(c.photos.length) })));
        if (S.favs.size) tabs.push(h('button', { type: 'button', class: 'tab tab-fav' + (S.active === 'fav' ? ' on' : ''), 'aria-current': S.active === 'fav' ? 'true' : null, onclick: () => select('fav') },
            icon('heart'), 'Favourites', h('small', { text: String(S.favs.size) })));
        S.el.tabs.replaceChildren(...tabs);
        S.el.tabs.hidden = tabs.length < 2;
        const n = S.el.favCount && S.el.favCount.querySelector('.n');
        if (n) n.textContent = S.favs.size ? String(S.favs.size) : '';
    }

    function select(which, initial) {
        S.active = which;
        if (which === 'fav') { const seen = new Set(); S.list = S.cols.flatMap((c) => c.photos).filter((p) => S.favs.has(p.id) && !seen.has(p.id) && seen.add(p.id)); }
        else S.list = S.cols[which].photos;
        drawTabs();
        drawTools();
        if (!initial) {
            const url = new URL(location.href);
            const c = which === 'fav' ? 'favourites' : (which === 0 ? '' : slugify(S.cols[which].name));
            if (c) url.searchParams.set('c', c); else url.searchParams.delete('c');
            url.hash = '';
            history.replaceState(history.state, '', url);
            const y = S.el.tools.getBoundingClientRect().top, bar = document.querySelector('.sticky').offsetHeight;
            if (y < bar) window.scrollTo({ top: window.scrollY + y - bar - 16 });
        }
        layout(true);
    }

    function drawTools() {
        const g = S.g;
        const kids = [];
        if (S.active === 'fav') {
            const names = S.list.map((p) => baseName(p.name));
            kids.push(h('p', { text: S.list.length + ' favourite' + (S.list.length === 1 ? '' : 's') + ', saved on this device.' }));
            if (SITE.whatsapp && names.length) {
                const text = `Hello! My favourite photos from "${g.title}" (${names.length}):\n` + names.join(', ') + '\n' + location.origin + location.pathname + '?g=' + encodeURIComponent(g.slug);
                kids.push(h('a', { class: 'btn small', href: 'https://wa.me/' + SITE.whatsapp + '?text=' + encodeURIComponent(text.slice(0, 1800)), target: '_blank', rel: 'noopener', onclick: () => track('send-favourites') }, icon('whatsapp'), 'Send my list'));
            }
            kids.push(h('button', { class: 'btn small ghost', type: 'button', onclick: () => { if (confirm('Clear all favourites in this gallery?')) { S.favs.clear(); saveFavs(); select(0); } } }, 'Clear'));
        } else if (S.cols.length > 1) {
            const c = S.cols[S.active];
            kids.push(h('p', { text: c.photos.length + ' photo' + (c.photos.length === 1 ? '' : 's') + ' in ' + c.name + ' · ' + S.total + ' in this gallery' }));
            if (g.downloads && !g.demo) kids.push(h('a', { class: 'btn small ghost', href: folderUrl(c.id), target: '_blank', rel: 'noopener', onclick: () => track('download-collection') }, icon('download'), 'Download ' + c.name));
        } else {
            kids.push(h('p', { text: S.total + ' photo' + (S.total === 1 ? '' : 's') }));
        }
        S.el.tools.replaceChildren(...kids);
    }

    /* ---------- Masonry grid: each photo goes into the shortest column ---------- */
    function columnCount() {
        const w = S.el.grid.clientWidth || window.innerWidth;
        const base = w < 560 ? 2 : w < 900 ? 3 : w < 1400 ? 4 : 5;
        return Math.max(1, S.large ? base - 1 : base);
    }

    function layout(reset) {
        const grid = S.el.grid;
        S.colCount = columnCount();
        S.colEls = Array.from({ length: S.colCount }, () => h('div', { class: 'col', role: 'presentation' }));
        S.colH = new Array(S.colCount).fill(0);
        grid.replaceChildren(...S.colEls);
        grid.style.setProperty('--cols', S.colCount);
        const keep = reset ? 0 : S.shown;
        S.shown = 0;
        more(Math.max(keep, 40));
        fill();
    }

    // Keep adding photos while the end of the grid is near the screen
    function fill() {
        if (S.shown >= S.list.length || !S.el.sentinel.isConnected) return;
        if (S.el.sentinel.getBoundingClientRect().top < window.innerHeight + 1200) { more(); requestAnimationFrame(fill); }
    }

    function more(n) {
        const end = Math.min(S.list.length, S.shown + (n || 60));
        const colW = (S.el.grid.clientWidth || window.innerWidth) / S.colCount;
        const size = sizeFor(colW);
        for (let i = S.shown; i < end; i++) {
            const p = S.list[i];
            let k = 0;
            for (let j = 1; j < S.colCount; j++) if (S.colH[j] < S.colH[k] - 1) k = j;
            S.colH[k] += p.h / p.w;
            S.colEls[k].append(tile(p, i, size));
        }
        S.shown = end;
    }

    function tile(p, i, size) {
        const img = h('img', { alt: baseName(p.name), loading: 'lazy', decoding: 'async', draggable: 'false' });
        const fav = h('button', { type: 'button', class: 'tile-fav' + (S.favs.has(p.id) ? ' on' : ''), 'aria-label': 'Favourite', 'aria-pressed': String(S.favs.has(p.id)), onclick: (e) => { e.stopPropagation(); toggleFav(p); } }, icon('heart'));
        const t = h('figure', { class: 'tile', role: 'listitem', style: `aspect-ratio:${p.w}/${p.h}`, 'data-id': p.id, 'data-no-menu': S.g.downloads ? null : true },
            h('button', { type: 'button', class: 'tile-open', 'aria-label': 'Open ' + baseName(p.name), onclick: () => openLightbox(i) }, img),
            fav,
            S.g.downloads ? h('a', { class: 'tile-dl', href: downloadUrl(p), download: p.local ? p.name : null, target: p.local ? null : '_blank', rel: 'noopener', 'aria-label': 'Download ' + p.name, onclick: (e) => { e.stopPropagation(); track('download'); } }, icon('download')) : null);
        setSrc(img, p, size);
        return t;
    }

    function saveFavs() { store.set('gallery-fav:' + S.g.slug, [...S.favs]); }

    function toggleFav(p) {
        const on = !S.favs.has(p.id);
        if (on) S.favs.add(p.id); else S.favs.delete(p.id);
        saveFavs();
        document.querySelectorAll(`.tile[data-id="${p.id}"] .tile-fav`).forEach((b) => { b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); });
        if (LB.el && LB.list[LB.i] === p) LB.el.fav.classList.toggle('on', on);
        if (on) track('favourite');
        if (S.active === 'fav' && !on && !LB.open) { select(S.favs.size ? 'fav' : 0); return; }
        drawTabs();
        if (S.active === 'fav') drawTools();
    }

    /* =====================================================================
       LIGHTBOX
       ===================================================================== */
    const LB = { open: false, i: 0, list: [], el: null, timer: null, pushed: false };

    function buildLightbox() {
        const img = h('img', { alt: '', class: 'lb-img', draggable: 'false' });
        const fav = h('button', { type: 'button', class: 'lb-btn lb-fav', 'aria-label': 'Favourite', onclick: () => toggleFav(LB.list[LB.i]) }, icon('heart'));
        const dl = h('a', { class: 'lb-btn', target: '_blank', rel: 'noopener', 'aria-label': 'Download this photo', onclick: () => track('download') }, icon('download'));
        const playBtn = h('button', { type: 'button', class: 'lb-btn', 'aria-label': 'Play slideshow', onclick: () => play(!LB.timer) }, icon('play'));
        const count = h('span', { class: 'lb-count' });
        const name = h('span', { class: 'lb-name' });
        const stage = h('div', { class: 'lb-stage' }, img, h('span', { class: 'spinner lb-spin', 'aria-hidden': 'true' }));
        const root = h('div', { class: 'lb', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Photo viewer', hidden: true },
            h('div', { class: 'lb-top' },
                h('div', { class: 'lb-info' }, name, count),
                h('div', { class: 'lb-tools' }, fav, dl,
                    h('button', { type: 'button', class: 'lb-btn', 'aria-label': 'Share this photo', onclick: () => { const u = new URL(location.href); u.hash = 'p=' + LB.list[LB.i].id; share(S.g.title, u.href); } }, icon('share')),
                    playBtn,
                    h('button', { type: 'button', class: 'lb-btn', 'aria-label': 'Close', onclick: () => closeLightbox() }, icon('close')))),
            stage,
            h('button', { type: 'button', class: 'lb-nav lb-prev', 'aria-label': 'Previous photo', onclick: () => step(-1) }, icon('prev')),
            h('button', { type: 'button', class: 'lb-nav lb-next', 'aria-label': 'Next photo', onclick: () => step(1) }, icon('next')),
            h('div', { class: 'lb-progress' }));
        document.body.append(root);

        // Swipe left / right on phones; tap the empty area to close
        let x0 = null, y0 = 0;
        stage.addEventListener('pointerdown', (e) => { x0 = e.clientX; y0 = e.clientY; });
        stage.addEventListener('pointerup', (e) => {
            if (x0 == null) return;
            const dx = e.clientX - x0, dy = e.clientY - y0;
            x0 = null;
            if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy)) step(dx < 0 ? 1 : -1);
            else if (Math.abs(dy) > 90 && dy > 0) closeLightbox();
            else if (Math.abs(dx) < 6 && Math.abs(dy) < 6 && e.target === stage) closeLightbox();
        });
        document.addEventListener('keydown', (e) => {
            if (!LB.open) return;
            if (e.key === 'ArrowRight') step(1);
            else if (e.key === 'ArrowLeft') step(-1);
            else if (e.key === 'Escape') closeLightbox();
            else if (e.key === ' ') { e.preventDefault(); play(!LB.timer); }
            else if (e.key.toLowerCase() === 'f') toggleFav(LB.list[LB.i]);
        });
        LB.el = { root, img, fav, dl, playBtn, count, name, stage };
    }

    function openLightbox(i, fromAddress) {
        if (!LB.el) buildLightbox();
        LB.list = S.list.slice();
        LB.open = true;
        LB.el.root.hidden = false;
        LB.el.root.classList.toggle('no-dl', !S.g.downloads);
        if (!S.g.downloads) LB.el.root.setAttribute('data-no-menu', ''); else LB.el.root.removeAttribute('data-no-menu');
        document.documentElement.classList.add('lb-open');
        LB.lastFocus = document.activeElement;
        if (!fromAddress) { history.pushState({ lb: true }, '', hashFor(LB.list[i])); LB.pushed = true; }
        show(i);
        LB.el.root.querySelector('.lb-btn[aria-label="Close"]').focus({ preventScroll: true });
        track('open-photo');
    }
    const hashFor = (p) => { const u = new URL(location.href); u.hash = 'p=' + p.id; return u.href; };

    function closeLightbox(fromHistory) {
        if (!LB.open) return;
        play(false);
        LB.open = false;
        LB.el.root.hidden = true;
        document.documentElement.classList.remove('lb-open');
        const p = LB.list[LB.i];
        if (!fromHistory) {
            if (LB.pushed) { LB.pushed = false; history.back(); }
            else { const u = new URL(location.href); u.hash = ''; history.replaceState(null, '', u); }
        }
        // Back to where that photo is in the grid
        const t = p && document.querySelector(`.tile[data-id="${p.id}"]`);
        if (t) { const r = t.getBoundingClientRect(); if (r.top < 120 || r.bottom > window.innerHeight) t.scrollIntoView({ block: 'center' }); }
        if (LB.lastFocus && LB.lastFocus.focus) LB.lastFocus.focus({ preventScroll: true });
        if (S.active === 'fav' && LB.list.some((q) => !S.favs.has(q.id))) select(S.favs.size ? 'fav' : 0, true);
    }
    window.addEventListener('popstate', () => { if (LB.open && !/p=/.test(location.hash)) { LB.pushed = false; closeLightbox(true); } });

    function step(d) {
        if (!LB.list.length) return;
        show((LB.i + d + LB.list.length) % LB.list.length);
    }

    function show(i) {
        LB.i = i;
        const p = LB.list[i];
        const { img, fav, dl, count, name, root } = LB.el;
        const big = sizeFor(Math.max(window.innerWidth, window.innerHeight * (p.w / p.h)));
        name.textContent = baseName(p.name);
        count.textContent = (i + 1) + ' / ' + LB.list.length;
        fav.classList.toggle('on', S.favs.has(p.id));
        dl.href = downloadUrl(p);
        if (p.local) dl.setAttribute('download', p.name); else dl.removeAttribute('download');
        root.classList.add('busy');
        img.classList.remove('loaded');
        img.alt = baseName(p.name);
        img.style.aspectRatio = p.w + '/' + p.h;
        // Show the grid's copy straight away (already loaded), then swap in the sharp one
        const small = document.querySelector(`.tile[data-id="${p.id}"] img.loaded`);
        if (small) { img.src = small.currentSrc || small.src; img.classList.add('loaded'); }
        const hi = new Image();
        setSrc(hi, p, big, () => root.classList.remove('busy'));
        const done = () => { if (LB.list[LB.i] === p) { img.src = hi.src; img.classList.add('loaded'); root.classList.remove('busy'); } };
        hi.addEventListener('load', done);
        history.replaceState(history.state, '', hashFor(p));
        // Get the next and previous photos ready
        [1, -1].forEach((d) => { const q = LB.list[(i + d + LB.list.length) % LB.list.length]; if (q && q !== p) setSrc(new Image(), q, sizeFor(Math.max(window.innerWidth, window.innerHeight * (q.w / q.h))), () => {}); });
        if (LB.timer) restartProgress();
    }

    function play(on) {
        clearInterval(LB.timer);
        LB.timer = null;
        if (!LB.el) return;
        LB.el.root.classList.toggle('playing', !!on);
        LB.el.playBtn.replaceChildren(icon(on ? 'pause' : 'play'));
        LB.el.playBtn.setAttribute('aria-label', on ? 'Pause slideshow' : 'Play slideshow');
        if (!on) return;
        LB.timer = setInterval(() => step(1), (CFG.slideshowSeconds || 4) * 1000);
        restartProgress();
        track('slideshow');
    }
    function restartProgress() {
        const bar = LB.el.root.querySelector('.lb-progress');
        bar.style.animation = 'none';
        void bar.offsetWidth;
        bar.style.animation = `lb-progress ${CFG.slideshowSeconds || 4}s linear`;
    }

    /* =====================================================================
       SAMPLE DATA (shown until Google Drive is connected)
       ===================================================================== */
    function demoGalleries() {
        const P = (url, full, w, hh) => ({ id: url.replace(/\W+/g, '-'), name: url.split('/').pop().replace(/-(800|1200)(?=\.jpg$)/, ''), url: '../' + url, full: '../' + full, w, h: hh, local: true });
        const cert = ['02', '03', '04', '06', '06-06'].map((n) => P(`images/graphic/illustrator/web/APPRECIATION-${n}-1200.jpg`, `images/graphic/illustrator/web/APPRECIATION-${n}.jpg`, 1200, 856));
        cert.push(P('images/graphic/illustrator/web/Untitled-1-01-1200.jpg', 'images/graphic/illustrator/web/Untitled-1-01.jpg', 1200, 675));
        const eng = [];
        ['01', '02', '03', '04'].forEach((n) => eng.push(P(`images/engineering/bench-vise/bench-vise-${n}-800.jpg`, `images/engineering/bench-vise/bench-vise-${n}.jpg`, 1200, 848)));
        ['01', '02', '03', '04'].forEach((n) => eng.push(P(`images/engineering/final-year-project/fyp-${n}-800.jpg`, `images/engineering/final-year-project/fyp-${n}.jpg`, 900, 1200)));
        ['01', '02', '03', '04', '05'].forEach((n) => eng.push(P(`images/engineering/coffee-machine/coffee-machine-${n}-800.jpg`, `images/engineering/coffee-machine/coffee-machine-${n}.jpg`, 1200, 600)));
        ['01', '02', '03', '04', '05'].forEach((n) => eng.push(P(`images/engineering/designathon-2026/hygiene-station-${n}-800.jpg`, `images/engineering/designathon-2026/hygiene-station-${n}.jpg`, 1200, n === '03' || n === '04' ? 800 : 600)));
        ['01', '02', '03', '04'].forEach((n) => eng.push(P(`images/engineering/designathon/designathon-hub-${n}.jpg`, `images/engineering/designathon/designathon-hub-${n}.jpg`, 1600, 800)));
        eng.push(P('images/works/a-journal-of-becoming-mackrine-natasha-awuor-birthday-journal/01-1xzhT8Pp-mvsefe4w-800.jpg', 'images/works/a-journal-of-becoming-mackrine-natasha-awuor-birthday-journal/01-1xzhT8Pp-mvsefe4w.jpg', 1200, 1717));
        const mixed = [];
        for (let i = 0; i < Math.max(cert.length, eng.length); i++) { if (eng[i]) mixed.push(eng[i]); if (cert[i]) mixed.push(cert[i]); }
        const mk = (o) => Object.assign({ demo: true, status: 'public', downloads: true, folderId: '', coverId: '', description: '' }, o);
        const cols = (list) => list.map((c, i) => ({ name: c[0], id: '', photos: c[1].map((p) => Object.assign({}, p, { c: i })) }));
        return [
            mk({ slug: 'camp-meeting-sample', title: 'Camp Meeting · SDA Church Ngong Road', date: new Date(Date.UTC(2026, 7, 10)), dateText: '10 August 2026', location: 'Ngong Road, Nairobi',
                description: 'Sample gallery. Your Google Drive photos will appear here, sorted into collections from the sub-folders.',
                collections: cols([['Highlights', mixed.slice(0, 12)], ['Certificates', cert], ['Projects', eng]]), coverIndex: 8 }),
            mk({ slug: 'design-work-sample', title: 'Design & Engineering', date: new Date(Date.UTC(2026, 4, 2)), dateText: '2 May 2026', location: 'Nairobi', collections: cols([['All photos', eng]]), coverIndex: 13 }),
            mk({ slug: 'certificates-sample', title: 'Appreciation Certificates', date: null, dateText: '', location: 'SDA Church Ngong Road', collections: cols([['All photos', cert]]), coverIndex: 0 })
        ];
    }

    /* ---------- Start ---------- */
    async function start() {
        const slug = new URLSearchParams(location.search).get('g');
        let galleries;
        try { galleries = await loadGalleries(); }
        catch (e) { showError(e); return; }
        if (!slug) { renderList(galleries); return; }
        const g = galleries.find((x) => x.slug === slug);
        if (!g) { showError({ title: 'Gallery not found', message: 'This gallery link is not right, or the gallery has been taken down.' }, true); return; }
        renderGallery(g);
    }
    start();
})();
