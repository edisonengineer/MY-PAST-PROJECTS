/* =========================================================================
   CV tailor page (cv-tailor/index.html): steps 1–5 and the three output tabs.
   The logic is in js/cv-tailor-core.js. The person's own CV (the "master CV")
   comes from js/cv-mycv.js, which handles logging in, the terms, the account
   copy, uploads and the editor, and then calls CVTailorUI.boot(master).

   The job description, choices, saved jobs and prompt stay in this browser
   (per account; removed when you log out). The preview can only show lines
   from the master CV, word for word: to change a sentence, change it in
   "My CV", so every tailored CV, letter and email stays true.
   ========================================================================= */
(function () {
    'use strict';

    const C = window.CVTailor;
    let M = null;
    const app = document.getElementById('cvt-app');
    if (!app || !C) return;

    let KEY = { draft: 'cvTailor.draft.v1', jobs: 'cvTailor.jobs.v1', prompt: 'cvTailor.prompt.v1', preset: 'cvTailor.preset.v1', ai: 'cvTailor.ai.v1' };
    let OPTS = {};
    const isEmpty = () => !M || (!M.experience.length && !M.projects.length && !M.summary.text && !M.education.length);
    const $ = (id) => document.getElementById(id);
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const store = {
        get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
        set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode / full: keep working without saving */ } },
        del(k) { try { localStorage.removeItem(k); } catch (e) { /* ignore */ } }
    };
    const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

    const blank = () => ({ jd: '', role: '', company: '', recipient: '', to: '', subject: 0, focus: 'auto', length: 1, include: {}, order: {}, photo: false, email: true, sources: false, tab: 'cv', ai: true, template: 'executive' });
    const TEMPLATES = ['minimal', 'executive', 'technical'];   // CV designs (css/cv-tailor.css .tpl-*): same text, different look
    let state = blank();
    let analysis = null, result = null;
    // The last AI tailor (js/cv-ai.js), kept per account with the job it was for: { h (job hash), at, ai }
    let aiStore = null;
    const jobHash = () => C.hash(String(state.jd || '').trim());
    const aiFor = () => (aiStore && aiStore.ai && aiStore.h === jobHash() ? aiStore.ai : null);   // for this job, shown or not
    const aiNow = () => (state.ai !== false ? aiFor() : null);                                     // shown in the preview
    const view = () => { const ai = aiNow(); return ai && !isEmpty() ? C.applyAi(result.cv, M, ai, [state.jd, state.role, state.company, state.recipient].join('\n')) : null; };
    const shownCv = () => { const v = view(); return v ? v.cv : result.cv; };

    const el = {
        jd: $('cvt-jd'), role: $('cvt-role'), company: $('cvt-company'), focus: $('cvt-focus'), length: $('cvt-length'),
        photo: $('cvt-photo'), email: $('cvt-email'), status: $('cvt-status'),
        match: $('cvt-match'), pick: $('cvt-pick'), paper: $('cvt-paper'), stage: $('cvt-stage'), pages: $('cvt-pages'),
        instructions: $('cvt-instructions'), preset: $('cvt-preset'), prompt: $('cvt-prompt'),
        jobs: $('cvt-jobs'), check: $('cvt-check-text'), checkOut: $('cvt-check-out'),
        recipient: $('cvt-recipient'), letter: $('cvt-letter'), letterStage: $('cvt-letter-stage'), letterPages: $('cvt-letter-pages'), letterTone: $('cvt-letter-tone'),
        sources: $('cvt-sources'), subjects: $('cvt-subjects'), to: $('cvt-to'), body: $('cvt-email-body'), mailto: $('cvt-mailto')
    };
    const TABS = ['cv', 'letter', 'email'];
    let letter = null, mail = null;

    /* ---------- form <-> state ---------- */
    Object.keys(C.FOCUS).forEach((k) => el.focus.insertAdjacentHTML('beforeend', '<option value="' + k + '">' + esc(C.FOCUS[k].label) + '</option>'));
    Object.keys(C.PRESETS).forEach((k) => el.preset.insertAdjacentHTML('beforeend', '<option value="' + k + '">' + esc(C.PRESETS[k].label) + '</option>'));
    function fillForm() {
        el.jd.value = state.jd; el.role.value = state.role; el.company.value = state.company;
        el.focus.value = C.FOCUS[state.focus] ? state.focus : 'auto'; el.length.value = String(state.length === 2 ? 2 : 1);
        el.photo.checked = !!state.photo; el.email.checked = state.email !== false;
        el.recipient.value = state.recipient || ''; el.to.value = state.to || ''; el.sources.checked = !!state.sources;
    }
    const save = debounce(() => store.set(KEY.draft, state), 250);
    function say(msg) { el.status.textContent = msg; clearTimeout(say.t); say.t = setTimeout(() => { el.status.textContent = ''; }, 4000); }

    /* ---------- 2. match analysis ---------- */
    function renderMatch() {
        if (!state.jd.trim()) {
            el.match.innerHTML = '<p class="cvt-empty">Paste a job description above to see which of its requirements your real experience covers.</p>';
            return;
        }
        const a = analysis;
        const LEVEL = { required: 'Required', mentioned: 'Mentioned', preferred: 'Nice to have' };
        const STATUS = { matched: 'You have it', partial: 'Course only', gap: 'Not in your CV' };
        const chip = (t) => '<li class="cvt-chip is-' + t.status + '" title="' + esc(STATUS[t.status] + ' · ' + LEVEL[t.level] + (t.evidence.length ? '\nFound in: ' + t.evidence.slice(0, 6).map((e) => e.label).join('\n') : '') + (t.note ? '\n' + t.note : '')) + '">' +
            '<span class="cvt-dot" aria-hidden="true"></span>' + esc(t.label) + (t.level === 'required' ? ' <b class="cvt-req">required</b>' : t.level === 'preferred' ? ' <i class="cvt-pref">nice to have</i>' : '') +
            '<span class="sr-only"> (' + STATUS[t.status] + ')</span></li>';
        const groups = Object.keys(C.GROUPS).map((g) => {
            const list = a.terms.filter((t) => t.group === g);
            if (!list.length) return '';
            const ordered = list.slice().sort((x, y) => ['matched', 'partial', 'gap'].indexOf(x.status) - ['matched', 'partial', 'gap'].indexOf(y.status));
            return '<div class="cvt-group"><h4>' + esc(C.GROUPS[g]) + '</h4><ul class="cvt-chips">' + ordered.map(chip).join('') + '</ul></div>';
        }).join('');
        const warn = a.terms.filter((t) => t.status === 'partial').map((t) => '<li><strong>' + esc(t.label) + ':</strong> ' + esc(t.note) + '</li>')
            .concat(a.checks.map((c) => '<li>' + esc(c) + '</li>'));
        const gapsReq = a.terms.filter((t) => t.level === 'required' && t.status === 'gap' && t.group !== 'other');
        const evidence = a.terms.filter((t) => t.status !== 'gap' && t.group !== 'other').map((t) =>
            '<li><strong>' + esc(t.label) + '</strong><span>' + t.evidence.slice(0, 5).map((e) => esc(e.label)).join(' · ') + (t.evidence.length > 5 ? ' · +' + (t.evidence.length - 5) + ' more' : '') + '</span></li>').join('');
        el.match.innerHTML =
            '<div class="cvt-score"><div class="cvt-meter" role="img" aria-label="' + a.coverage + '% of the weighted requirements are covered by your CV"><span style="width:' + a.coverage + '%"></span></div>' +
            '<p><strong>' + a.coverage + '%</strong> of what the job asks for is backed by your real CV · ' + a.counts.matched + ' matched, ' + a.counts.partial + ' course only, ' + a.counts.gap + ' gaps' +
            (a.counts.required ? ' · ' + (a.counts.required - a.counts.requiredGaps) + ' of ' + a.counts.required + ' required' : '') + '</p></div>' +
            (gapsReq.length ? '<p class="cvt-gapnote"><strong>Required but not in your CV:</strong> ' + gapsReq.map((t) => esc(t.label)).join(', ') + '. The tailored CV will not claim these.</p>' : '') +
            (warn.length ? '<ul class="cvt-warnings">' + warn.join('') + '</ul>' : '') +
            '<div class="cvt-legend"><span class="cvt-chip is-matched"><span class="cvt-dot"></span>You have it</span><span class="cvt-chip is-partial"><span class="cvt-dot"></span>Course only, don\'t claim</span><span class="cvt-chip is-gap"><span class="cvt-dot"></span>Not in your CV</span></div>' +
            groups +
            (evidence ? '<details class="cvt-evidence"><summary>Where each match was found</summary><ul>' + evidence + '</ul></details>' : '');
    }

    /* ---------- 3. choose & order ---------- */
    function order(key) { return result.order(key); }
    function bar(id) {
        const s = result.ranking.score[id] || 0;
        const why = result.ranking.why[id] || [];
        const max = Math.max(1, ...Object.values(result.ranking.score));
        return '<span class="cvt-rel" title="' + esc(why.length ? 'Matches: ' + why.join(', ') : 'No direct match with this job') + '"><span style="width:' + Math.round(100 * s / max) + '%"></span></span>';
    }
    function row(id, label, sub, container, i, n, cls) {
        const on = result.included(id);
        return '<li class="cvt-row' + (cls ? ' ' + cls : '') + (on ? '' : ' is-off') + '" data-id="' + esc(id) + '">' +
            '<label><input type="checkbox" data-inc="' + esc(id) + '"' + (on ? ' checked' : '') + '><span><span class="cvt-row-t">' + label + '</span>' + (sub ? '<small>' + sub + '</small>' : '') + '</span></label>' +
            bar(id) +
            (container ? '<span class="cvt-move"><button type="button" data-move="' + esc(container) + '" data-dir="-1" data-id="' + esc(id) + '" aria-label="Move up"' + (i === 0 ? ' disabled' : '') + '>↑</button>' +
                '<button type="button" data-move="' + esc(container) + '" data-dir="1" data-id="' + esc(id) + '" aria-label="Move down"' + (i === n - 1 ? ' disabled' : '') + '>↓</button></span>' : '') + '</li>';
    }
    function renderPick() {
        const byId = (list) => new Map(list.map((x) => [x.id, x]));
        const exp = byId(M.experience), prj = byId(M.projects), sk = byId(M.skills), ce = byId(M.certificates), ed = byId(M.education);
        const sub = (list, key) => { const ids = order(key); return '<ul class="cvt-sub">' + ids.map((id, i) => row(id, esc(list.get(id).text), '', key, i, ids.length, 'is-bullet')).join('') + '</ul>'; };
        const section = (title, body, hint) => '<div class="cvt-sec"><h4>' + title + (hint ? ' <small>' + hint + '</small>' : '') + '</h4>' + body + '</div>';
        const ex = order('experience');
        const pr = order('projects');
        const ks = result.cv.keySkills;
        let html = section('Profile', '<ul class="cvt-list">' + row(M.summary.id, 'Profile summary', esc(M.summary.text.slice(0, 120)) + '…') +
            row('key-skills', 'Relevant skills line', ks.length ? esc(ks.join(' · ')) : 'Only skills the job asks for that your CV proves') + '</ul>');
        html += section('Experience', '<ul class="cvt-list">' + ex.map((id, i) => {
            const x = exp.get(id);
            return row(id, esc(x.role), esc(x.org + ' · ' + x.dates), 'experience', i, ex.length) + (x.points.length ? '<li class="cvt-nest">' + sub(byId(x.points), id) + '</li>' : '');
        }).join('') + '</ul>', 'kept in date order by default');
        html += section('Projects', '<ul class="cvt-list">' + pr.map((id, i) => {
            const p = prj.get(id);
            return row(id, esc(p.title), esc([p.category === 'graphic' ? 'Graphic design' : 'Engineering', p.year, p.tags.slice(0, 4).join(', ')].filter(Boolean).join(' · ')), 'projects', i, pr.length) + (p.points.length && result.included(id) ? '<li class="cvt-nest">' + sub(byId(p.points), id) + '</li>' : '');
        }).join('') + '</ul>', 'most relevant first');
        const sl = order('skills');
        html += section('Skills', '<ul class="cvt-list">' + sl.map((id, i) => row(id, esc(sk.get(id).text), '', 'skills', i, sl.length)).join('') + '</ul>');
        const el2 = order('education');
        html += section('Education', '<ul class="cvt-list">' + el2.map((id, i) => row(id, esc(ed.get(id).title), esc(ed.get(id).org + ' · ' + ed.get(id).dates), 'education', i, el2.length)).join('') + '</ul>');
        const cl = order('certificates');
        const KIND = { certification: 'Certificate', award: 'Award', course: 'Training course (not the certification)' };
        html += section('Certifications &amp; training', '<ul class="cvt-list">' + cl.map((id, i) => row(id, esc(ce.get(id).title), esc(ce.get(id).issuer + ' · ' + KIND[ce.get(id).kind]), 'certificates', i, cl.length)).join('') + '</ul>' +
            (M.hidden.certificates ? '<p class="cvt-hint">' + M.hidden.certificates + ' certificate(s) marked "not for the job portfolio" are left out.</p>' : ''));
        html += section('Other', '<ul class="cvt-list">' + row('languages', 'Languages', esc(M.languages.join(' · '))) + row('memberships', 'Memberships', esc(M.memberships.length + ' listed')) + '</ul>' +
            (M.hidden.projects ? '<p class="cvt-hint">' + M.hidden.projects + ' project(s) marked "not for the job portfolio" are left out.</p>' : ''));
        el.pick.innerHTML = html;
    }

    /* ---------- the tailored CV preview (only master lines, never edited text) ---------- */
    const short = (u) => String(u || '').replace(/^https?:\/\/(www\.)?/, '').replace(/\/$/, '');
    const mailOf = (p) => p.email || OPTS.email || '';
    function renderPaper() {
        if (isEmpty()) {
            el.paper.classList.remove('is-compact');
            el.paper.innerHTML = '<div class="cvt-placeholder"><h2>Your tailored CV appears here</h2><p>Add your CV in <strong>My CV</strong> (upload a PDF or Word file, or paste it), then paste a job description.</p></div>';
            return fitPaper();
        }
        const v = view(), cv = v ? v.cv : result.cv, p = cv.person;
        const mail = mailOf(p);
        // AI lines the fact check is unsure about: marked on screen only (never printed)
        const fl = (f) => (f && f.length ? ' class="cvp-flag" title="' + esc('Check: ' + f.map((x) => x.text).join(', ') + ' is not in your CV') + '"' : '');
        const li = (b) => '<li' + fl(b.flag) + '>' + esc(b.text) + '</li>';
        const contact = [esc(p.location), esc(p.phone), state.email !== false && mail ? esc(mail) : '', p.linkedin ? '<a href="' + esc(p.linkedin) + '">' + esc(short(p.linkedin)) + '</a>' : '', p.website ? '<a href="' + esc(p.website) + '">' + esc(short(p.website)) + '</a>' : ''].filter(Boolean).join('<span class="cvp-dot" aria-hidden="true"> · </span>');
        const h = (t) => '<h2>' + t + '</h2>';
        // Pills are real text with a real ", " between them (visually hidden), so PDF text and ATS read "SolidWorks, AutoCAD"
        const pills = (list, flag) => '<span class="cvp-pills' + (flag && flag.length ? ' cvp-flag" title="' + esc('Check: ' + flag.map((x) => x.text).join(', ') + ' is not in your CV') : '') + '">' +
            list.map((x) => '<span class="cvp-pill">' + esc(x) + '</span>').join('<span class="cvp-sep">, </span>') + '</span>';
        // "Nexus CAD Studio, Nairobi" -> organisation + a place shown on the right (only a short trailing place name)
        const ORGISH = /\b(?:university|college|school|institute|ltd|limited|inc|plc|association|society|company|group|studio|council|ministry|bank|agency|foundation|hospital|centre|center)\b|\(|\)/i;
        const where = (org) => {
            const m = /^(.+),\s*([A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+)?)$/.exec(String(org || ''));
            return m && !ORGISH.test(m[2]) ? { org: m[1], loc: m[2] } : { org: org, loc: '' };
        };
        const item = (title, date, org, loc, body) => '<article class="cvp-item"><header><h3>' + esc(title) + '</h3>' + (date ? '<span class="cvp-date">' + esc(date) + '</span>' : '') + '</header>' +
            (org || loc ? '<p class="cvp-sub"><span class="cvp-org">' + esc(org) + '</span>' + (loc ? '<span class="cvp-loc">' + esc(loc) + '</span>' : '') + '</p>' : '') + body + '</article>';
        const tpl = TEMPLATES.includes(state.template) ? state.template : 'executive';
        let head = '<header class="cvp-head">' + (state.photo && OPTS.photo ? '<img class="cvp-photo" src="' + esc(OPTS.photo) + '" alt="" data-remove-on-error>' : '') +
            '<div class="cvp-id"><h1>' + esc(p.name) + '</h1><p class="cvp-title"><span' + fl(p.titleFlag) + '>' + esc(p.title) + '</span></p><p class="cvp-contact">' + contact + '</p></div></header>';
        let main = '';
        const keys = cv.keySkills.length ? '<p class="cvp-key"><strong>Relevant skills:</strong> ' + pills(cv.keySkills, cv.keySkillsFlag) + '</p>' : '';
        if (cv.summary) main += '<section class="cvp-profile">' + h('Profile') + '<p><span' + fl(cv.summary.flag) + '>' + esc(cv.summary.text) + '</span></p>' + keys + '</section>';
        else if (keys) main += '<section class="cvp-profile">' + keys + '</section>';
        if (cv.experience.length) main += '<section>' + h('Experience') + cv.experience.map((x) => { const w = where(x.org); return item(x.role, x.dates, w.org, w.loc, x.points.length ? '<ul>' + x.points.map(li).join('') + '</ul>' : ''); }).join('') + '</section>';
        if (cv.projects.length) main += '<section>' + h('Selected projects') + cv.projects.map((pr) => item(pr.title, pr.year, pr.subtitle, '',
            (pr.summary ? '<p class="cvp-desc">' + esc(pr.summary) + '</p>' : '') + (pr.points.length ? '<ul>' + pr.points.map(li).join('') + '</ul>' : '') +
            (pr.tags.length ? '<p class="cvp-tags">' + pills(pr.tags) + '</p>' : ''))).join('') + '</section>';
        if (cv.education.length) main += '<section>' + h('Education') + cv.education.map((e) => { const w = where(e.org); return item(e.title, e.dates, w.org, w.loc, e.note ? '<p class="cvp-desc">' + esc(e.note) + '</p>' : ''); }).join('') + '</section>';
        const side = [];
        const skill = (s) => {
            const m = /^([^:]{2,60}):\s*(.+)$/.exec(s.text);
            return m ? '<li><span class="cvp-skill-h">' + esc(m[1]) + '<span class="cvp-sep">: </span></span>' + pills(m[2].split(/\s*,\s*/).filter(Boolean)) + '</li>'
                : '<li>' + pills([s.text]) + '</li>';
        };
        if (cv.skills.length) side.push('<section class="cvp-skills">' + h('Skills') + '<ul>' + cv.skills.map(skill).join('') + '</ul></section>');
        if (cv.certificates.length) side.push('<section>' + h('Certifications &amp; training') + '<ul class="cvp-certs">' + cv.certificates.map((c) => '<li><strong>' + esc(c.title) + '</strong><span class="cvp-issuer"> · ' + esc(c.issuer) + '</span></li>').join('') + '</ul></section>');
        if (cv.languages.length) side.push('<section>' + h('Languages') + '<ul class="cvp-plain">' + cv.languages.map((l) => '<li>' + esc(l) + '</li>').join('') + '</ul></section>');
        if (cv.memberships.length) side.push('<section>' + h('Memberships') + '<ul class="cvp-plain">' + cv.memberships.map((m) => '<li>' + esc(m) + '</li>').join('') + '</ul></section>');
        el.paper.classList.toggle('is-compact', state.length !== 2);
        el.paper.classList.toggle('is-ai', !!v);
        TEMPLATES.forEach((t) => el.paper.classList.toggle('tpl-' + t, t === tpl));
        // Main column first in the page's text, so PDF readers and ATS read profile and experience before the sidebar
        el.paper.innerHTML = head + '<div class="cvp-body"><div class="cvp-main">' + main + '</div>' + (side.length ? '<aside class="cvp-side">' + side.join('') + '</aside>' : '') + '</div>';
        app.querySelectorAll('[data-tpl]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.tpl === tpl ? 'true' : 'false'));
        fitPaper();
    }
    // Shrink the A4 sheet to fit the column on screen (printing always uses the real size)
    function fitSheet(stage, paper, label, max, extra) {
        if (!stage.offsetParent) return fitSheet.last[paper.id] || 0;   // hidden tab: measured when it is shown
        const w = stage.clientWidth;
        const pw = paper.offsetWidth;
        const s = pw ? Math.min(1, w / pw) : 1;
        paper.style.transform = s < 1 ? 'scale(' + s + ')' : '';
        stage.style.height = Math.ceil(paper.offsetHeight * s) + 'px';
        // Printed: A4 with 12 mm top/bottom margins (css/cv-tailor.css @page), so 273 mm of text per page
        const mm = paper.offsetWidth / 210, cs = getComputedStyle(paper);
        const last = paper.lastElementChild;
        const content = last ? last.offsetTop + last.offsetHeight - parseFloat(cs.paddingTop) : 0;   // the sheet has a min-height, so measure the text
        const pages = paper.querySelector('.cvp-body') ? printedPages(paper, mm, s) : content / (273 * mm);
        label.textContent = (extra || '') + '≈ ' + (Math.ceil(pages * 10) / 10).toFixed(1) + ' page' + (pages > 1.05 ? 's' : '') + ' (A4)';
        label.classList.toggle('is-over', pages > max + 0.02);
        fitSheet.last[paper.id] = pages;
        return pages;
    }
    fitSheet.last = {};
    /* Pages as Chrome prints them: entries, bullets and the header never split (css/cv-tailor.css), so an entry
       that doesn't fit moves whole to the next page and leaves a gap. Lays the blocks out page by page the same way.
       Returns e.g. 2.3 = two full pages and 30 % of a third. In the two-column design each column counts on its own. */
    const ATOM = '.cvp-head, .cvp-profile, .cvp-item, .cvt-paper h2, .cvp-side li, .cvp-side section > p, .cvp-main section > p';
    function printedPages(paper, mm, s) {
        // 273 mm per printed page, less a small margin: Chrome's print layout runs a little taller than the screen
        const H = 269 * mm, r0 = paper.getBoundingClientRect(), top0 = r0.top + parseFloat(getComputedStyle(paper).paddingTop) * s;
        const box = (e) => { const r = e.getBoundingClientRect(); return { t: (r.top - top0) / s, b: (r.bottom - top0) / s, h2: e.tagName === 'H2' }; };
        const atoms = (root) => [...root.querySelectorAll(ATOM)].filter((e) => !e.parentElement.closest('.cvp-profile, .cvp-item, .cvp-side li')).map(box);
        const head = paper.querySelector('.cvp-head'), main = paper.querySelector('.cvp-main'), side = paper.querySelector('.cvp-side');
        const lay = (list) => {
            list.sort((a, b) => a.t - b.t);
            let off = 0, page = 0, end = 0;
            for (let i = 0; i < list.length; i++) {
                const a = list[i], keep = a.h2 && list[i + 1] ? list[i + 1] : null;   // a heading moves with the block after it
                const tall = (keep ? keep.b : a.b) - a.t;
                let t = a.t + off;
                while (t >= (page + 1) * H) page++;
                if (t + tall > (page + 1) * H && tall <= H) { off += (page + 1) * H - t; t = (page + 1) * H; page++; }
                end = Math.max(end, a.b + off);
                if (keep) { end = Math.max(end, keep.b + off); i++; }
            }
            return end / H;
        };
        const heads = head ? [box(head)] : [];
        if (paper.classList.contains('tpl-technical') && side) return Math.max(lay(heads.concat(main ? atoms(main) : [])), lay(heads.concat(atoms(side))));
        return lay(heads.concat(atoms(paper.querySelector('.cvp-body'))));
    }
    const fitPaper = () => fitSheet(el.stage, el.paper, el.pages, state.length === 2 ? 2 : 1);
    const fitLetter = () => fitSheet(el.letterStage, el.letter, el.letterPages, 1, letter ? letter.words + ' words · ' : '');
    const fitAll = () => { fitPaper(); fitLetter(); };
    // Untick the least relevant lines, one at a time, until the CV fits the chosen length
    function fitToLength() {
        const max = state.length === 2 ? 2 : 1;
        let removed = 0;
        if (!el.stage.offsetParent) return 0;   // the CV tab is hidden: nothing to measure
        for (let guard = 0; guard < 40 && fitPaper() > max + 0.005; guard++) {
            const id = C.trimOrder(result).find((x) => result.included(x));
            if (!id) break;
            state.include[id] = false;
            removed++;
            result = C.compose(M, analysis, { length: state.length }, state);
            renderPaper();
        }
        renderPick(); renderApplication(); save();
        return removed;
    }

    /* ---------- cover letter & application email (facts from the master CV only) ---------- */
    function renderApplication() {
        const ins = el.instructions.value;
        if (isEmpty()) {
            letter = null; mail = { subjects: [], body: '', to: '' };
            el.letter.innerHTML = '<div class="cvt-placeholder"><h2>Your cover letter appears here</h2><p>It is written only from your own CV, so add your CV in <strong>My CV</strong> first.</p></div>';
            el.subjects.innerHTML = ''; el.body.textContent = 'Add your CV in My CV first: the email is built from it.';
            el.mailto.href = 'mailto:'; renderPrompt(); fitLetter();
            return;
        }
        letter = C.coverLetter(result.cv, analysis, M, target(), ins);
        mail = C.applicationEmail(result.cv, analysis, M, target(), ins);
        const ai = aiNow();
        if (ai && ai.cover_letter && ai.cover_letter.paragraphs.length) {
            const L = ai.cover_letter, paras = L.paragraphs;
            letter = Object.assign({}, letter, { ai: true, salutation: L.salutation || letter.salutation, signoff: L.signoff || letter.signoff, paragraphs: paras.map((t) => [{ t }]),
                words: paras.join(' ').split(/\s+/).filter(Boolean).length,
                plain: [L.salutation || letter.salutation].concat(paras, [(L.signoff || letter.signoff) + '\n\n' + M.person.name]).join('\n\n') });
        }
        if (ai && ai.email && ai.email.body) mail = Object.assign({}, mail, { subjects: [ai.email.subject].filter(Boolean).concat(mail.subjects.filter((x) => x !== ai.email.subject)), body: ai.email.body });
        const part = (x) => x.src ? '<span class="cvl-fact" data-src="' + esc(x.src) + '" title="From: ' + esc(srcLabel(x.src)) + '">' + esc(x.t) + '</span>' : esc(x.t);
        const p = M.person;
        el.letter.classList.toggle('show-sources', !!state.sources);
        el.letter.innerHTML = '<header class="cvl-head"><h1>' + esc(p.name) + '</h1><p>' + [p.location, p.phone, state.email !== false ? mailOf(p) : '', short(p.linkedin)].filter(Boolean).map(esc).join(' · ') + '</p></header>' +
            '<p class="cvl-date">' + esc(letter.date) + '</p>' +
            '<p class="cvl-to">' + esc(letter.recipient) + (letter.company ? '<br>' + esc(letter.company) : '') + '</p>' +
            (letter.role ? '<p class="cvl-re"><strong>Re: Application for ' + esc(letter.role) + '</strong></p>' : '') +
            '<p>' + esc(letter.salutation) + '</p>' +
            letter.paragraphs.map((ps) => '<p>' + ps.map(part).join('').replace(/\s+([.,])/g, '$1') + '</p>').join('') +
            '<p class="cvl-sign">' + esc(letter.signoff) + '<br><br>' + esc(p.name) + '</p>';
        el.letterTone.textContent = letter.ai ? 'Written by AI from your CV for this job. Read it once before sending; untick "Show the AI version" to see the plain draft.' : 'Tone: ' + (letter.tone.warm ? 'warm' : 'formal') + (letter.tone.concise ? ', concise' : '') + ' (from your instructions in step 4).';
        fitLetter();
        // Email
        if (!(state.subject < mail.subjects.length)) state.subject = 0;
        el.subjects.innerHTML = mail.subjects.map((sub, i) => '<li><label><input type="radio" name="cvt-subject" value="' + i + '"' + (i === state.subject ? ' checked' : '') + '> <span>' + esc(sub) + '</span></label>' +
            '<button type="button" class="btn btn-outline cvt-sm" data-act="copy-subject" data-i="' + i + '">Copy</button></li>').join('');
        if (!el.to.value && !state.to && mail.to) el.to.placeholder = mail.to;
        el.body.textContent = mail.body;
        updateMailto();
        renderPrompt();
    }
    function srcLabel(id) {
        if (id === 'job') return 'what you typed in step 1';
        if (id === 'match') return 'skills the job asks for that your CV proves (step 2)';
        if (id === 'headline') return 'your CV title';
        if (id === 'person' || id === 'languages') return 'your contact details / languages';
        const it = C.itemsOf(M).find((x) => x.id === id);
        return it ? it.label : id;
    }
    function mailTo() { return (el.to.value || state.to || mail.to || '').trim(); }
    function updateMailto() {
        const q = 'subject=' + encodeURIComponent(mail.subjects[state.subject] || '') + '&body=' + encodeURIComponent(mail.body.replace(/\n/g, '\r\n'));
        el.mailto.href = 'mailto:' + encodeURIComponent(mailTo()).replace(/%40/g, '@') + '?' + q;
    }

    /* ---------- output tabs ---------- */
    function showTab(tab, focus) {
        state.tab = TABS.includes(tab) ? tab : 'cv';
        TABS.forEach((t) => {
            const on = t === state.tab, b = $('cvt-tab-' + t);
            b.setAttribute('aria-selected', on ? 'true' : 'false');
            b.tabIndex = on ? 0 : -1;
            $('cvt-panel-' + t).hidden = !on;
            if (on && focus) b.focus();
        });
        document.body.dataset.cvtTab = state.tab;
        fitAll(); save();
    }
    app.querySelector('.cvt-tabs').addEventListener('keydown', (e) => {
        const i = TABS.indexOf(state.tab);
        const j = e.key === 'ArrowRight' ? (i + 1) % 3 : e.key === 'ArrowLeft' ? (i + 2) % 3 : e.key === 'Home' ? 0 : e.key === 'End' ? 2 : -1;
        if (j < 0) return;
        e.preventDefault(); showTab(TABS[j], true);
    });

    /* ---------- 4. AI hand-off ---------- */
    const target = () => ({ role: state.role.trim(), company: state.company.trim(), recipient: (state.recipient || '').trim(), jd: state.jd, length: state.length });
    const extras = () => ({ letter, email: mail });
    function renderPrompt() {
        el.prompt.value = isEmpty() ? 'Add your CV in My CV first: the prompt only uses facts from your own CV.' : state.jd.trim() ? C.prompt(result.cv, analysis, target(), el.instructions.value, extras()) : 'Paste a job description first: the prompt is built from it and from the lines you ticked.';
    }

    function refresh(full) {
        if (full || !analysis) analysis = C.analyse(state.jd, M, state.focus, target());
        result = C.compose(M, analysis, { length: state.length }, state);
        if (full) { renderMatch(); document.dispatchEvent(new CustomEvent('cvt:job')); }
        renderPick();
        renderPaper();
        renderApplication();
    }
    const renderApplicationSoon = debounce(() => renderApplication(), 250);
    const refreshSoon = debounce(() => {
        refresh(true);
        if (state.jd.trim() && !Object.keys(state.include).length && !Object.keys(state.order).length) {
            const n = fitToLength();
            if (n) say('Unticked ' + n + ' less relevant line(s) to fit ' + (state.length === 2 ? '2 pages' : '1 page') + '.');
        }
    }, 350);

    /* ---------- events ---------- */
    app.addEventListener('input', (e) => {
        const t = e.target;
        if (t === el.jd || t === el.role || t === el.company) {
            state[t === el.jd ? 'jd' : t === el.role ? 'role' : 'company'] = t.value;
            save(); refreshSoon();
        } else if (t === el.recipient) {
            state.recipient = t.value; save(); renderApplicationSoon();
        } else if (t === el.to) {
            state.to = t.value; save(); updateMailto();
        } else if (t === el.instructions) {
            store.set(KEY.prompt, t.value); renderApplicationSoon();
        }
    });
    app.addEventListener('change', (e) => {
        const t = e.target;
        if (t === el.focus) { state.focus = t.value; save(); refresh(true); }
        else if (t === el.length) { state.length = t.value === '2' ? 2 : 1; save(); refresh(false); if (fitPaper() > state.length + 0.02) say('Over ' + state.length + ' page(s): use "Fit to length" or untick lines in step 3.'); }
        else if (t === el.photo || t === el.email) { state[t === el.photo ? 'photo' : 'email'] = t.checked; save(); renderPaper(); renderApplication(); }
        else if (t === el.sources) { state.sources = t.checked; save(); el.letter.classList.toggle('show-sources', t.checked); }
        else if (t.name === 'cvt-subject') { state.subject = Number(t.value) || 0; save(); updateMailto(); }
        else if (t.dataset.inc) { state.include[t.dataset.inc] = t.checked; save(); refresh(false); }
        else if (t === el.preset) {
            const p = C.PRESETS[t.value];
            if (!p) return;
            if (el.instructions.value.trim() && el.instructions.value !== (C.PRESETS[store.get(KEY.preset, 'balanced')] || {}).text && !confirm('Replace your prompt with the "' + p.label + '" preset?')) { t.value = store.get(KEY.preset, 'balanced'); return; }
            el.instructions.value = p.text; store.set(KEY.prompt, p.text); store.set(KEY.preset, t.value); renderApplication();
        }
    });
    app.addEventListener('click', (e) => {
        const b = e.target.closest('button');
        if (!b) return;
        if (b.getAttribute('role') === 'tab') { showTab(b.id.replace('cvt-tab-', '')); return; }
        if (b.dataset.tpl) { state.template = b.dataset.tpl; save(); renderPaper(); say('Template: ' + b.textContent.trim() + '. Same text, so it stays fully ATS-readable.'); return; }
        if (b.dataset.move) {
            const key = b.dataset.move, ids = order(key), i = ids.indexOf(b.dataset.id), j = i + Number(b.dataset.dir);
            if (i < 0 || j < 0 || j >= ids.length) return;
            [ids[i], ids[j]] = [ids[j], ids[i]];
            state.order[key] = ids; save(); refresh(false);
            const again = el.pick.querySelector('button[data-move="' + CSS.escape(key) + '"][data-id="' + CSS.escape(b.dataset.id) + '"][data-dir="' + b.dataset.dir + '"]');
            if (again && !again.disabled) again.focus();
            return;
        }
        const act = b.dataset.act;
        if (!act) return;
        const name = () => ['cv', state.company, state.role, new Date().toISOString().slice(0, 10)].filter(Boolean).join('-').toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/-+/g, '-');
        if (act === 'analyse') { refresh(true); el.match.scrollIntoView({ behavior: 'smooth', block: 'start' }); }
        else if (act === 'fit') {
            const n = fitToLength(), over = (fitSheet.last[el.paper.id] || 0) > (state.length === 2 ? 2 : 1) + 0.005;
            say(over ? (n ? 'Unticked ' + n + ' line(s), but it is still over: untick a role or shorten your profile in step 3, or choose 2 pages.' : 'Only your profile, roles and degree are left and it is still over: untick a role in step 3, shorten lines in My CV, or choose 2 pages.')
                : n ? 'Unticked ' + n + ' of the least relevant line(s) so it fits. Tick any of them again in step 3.' : 'It already fits.');
        }
        else if (act === 'reset-choices') { state.include = {}; state.order = {}; save(); refresh(false); say('Choices reset to the job\'s ranking.'); }
        else if (act === 'new') {
            if ((state.jd.trim() || Object.keys(state.include).length) && !confirm('Clear this job and start a new one? Saved jobs and your prompt are kept.')) return;
            state = Object.assign(blank(), { photo: state.photo, email: state.email, focus: state.focus, length: state.length, tab: state.tab, sources: state.sources, template: state.template });
            document.dispatchEvent(new CustomEvent('cvt:job'));
            store.set(KEY.draft, state); fillForm(); refresh(true); el.jd.focus(); say('Cleared. Paste the next job description.');
        } else if (act === 'save-job') {
            const jobs = store.get(KEY.jobs, []);
            const label = [state.role, state.company].filter(Boolean).join(' · ') || 'Job ' + new Date().toLocaleDateString();
            const idx = jobs.findIndex((j) => j.label === label);
            const item = { label, saved: new Date().toISOString(), state: JSON.parse(JSON.stringify(state)) };
            if (idx >= 0) jobs[idx] = item; else jobs.unshift(item);
            store.set(KEY.jobs, jobs.slice(0, 25)); renderJobs(label); say('Saved "' + label + '" in this browser.');
        } else if (act === 'load-job') {
            const j = store.get(KEY.jobs, []).find((x) => x.label === el.jobs.value);
            if (!j) return;
            state = Object.assign(blank(), j.state); store.set(KEY.draft, state); fillForm(); refresh(true); say('Loaded "' + j.label + '".');
        } else if (act === 'delete-job') {
            const v = el.jobs.value;
            if (!v || !confirm('Delete the saved job "' + v + '"?')) return;
            store.set(KEY.jobs, store.get(KEY.jobs, []).filter((x) => x.label !== v)); renderJobs(); say('Deleted.');
        } else if (act === 'reset-prompt') {
            el.instructions.value = C.PRESETS.balanced.text; el.preset.value = 'balanced'; store.del(KEY.prompt); store.set(KEY.preset, 'balanced'); renderApplication(); say('Prompt reset to the default.');
        } else if (act === 'copy-prompt') copy(el.prompt.value, 'Full prompt copied (CV, cover letter and email). Check every line the AI gives you against this page.');
        else if (act === 'copy-letter') { if (letter) copy(letter.plain, 'Cover letter copied.'); }
        else if (act === 'copy-email') copy(mail.body, 'Email copied. Attach your CV and cover letter PDFs before sending.');
        else if (act === 'copy-subject') copy(mail.subjects[Number(b.dataset.i)] || '', 'Subject line copied.');
        else if (act === 'copy-md') copy(C.markdown(shownCv(), target()), 'Markdown CV copied.');
        else if (act === 'copy-json') copy(JSON.stringify(C.payload(result.cv, analysis, target(), extras()), null, 2), 'JSON copied.');
        else if (act === 'dl-md') download(name() + '.md', C.markdown(shownCv(), target()), 'text/markdown');
        else if (act === 'dl-json') download(name() + '.json', JSON.stringify(Object.assign({ job_description: state.jd }, C.payload(result.cv, analysis, target(), extras())), null, 2), 'application/json');
        else if (act === 'print') {
            const before = document.title;
            document.title = [M.person.name || 'My', state.tab === 'letter' ? 'Cover Letter' : 'CV', state.company, state.role].filter(Boolean).join(' - ');
            const back = () => { document.title = before; window.removeEventListener('afterprint', back); };
            window.addEventListener('afterprint', back);
            window.print();
            setTimeout(back, 1500);
        } else if (act === 'check') renderCheck();
    });
    window.addEventListener('resize', debounce(fitAll, 120));
    window.addEventListener('beforeprint', () => { el.paper.style.transform = ''; el.letter.style.transform = ''; });
    window.addEventListener('afterprint', fitAll);

    function renderJobs(selected) {
        const jobs = store.get(KEY.jobs, []);
        el.jobs.innerHTML = jobs.length ? jobs.map((j) => '<option' + (j.label === selected ? ' selected' : '') + ' value="' + esc(j.label) + '">' + esc(j.label) + ' (' + esc(j.saved.slice(0, 10)) + ')</option>').join('') : '<option value="">No saved jobs yet</option>';
        el.jobs.disabled = !jobs.length;
    }

    function copy(text, msg) {
        const done = () => say(msg);
        if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
        function fallback() {
            const ta = document.createElement('textarea');
            ta.value = text; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.opacity = '0';
            document.body.appendChild(ta); ta.select();
            try { document.execCommand('copy'); done(); } catch (e) { say('Copy failed: select the text and copy it by hand.'); }
            ta.remove();
        }
    }
    function download(file, text, type) {
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([text], { type: type + ';charset=utf-8' }));
        a.download = file;
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 2000);
        say('Downloaded ' + file + '.');
    }

    /* ---------- 5. fact check pasted AI text ---------- */
    function renderCheck() {
        const text = el.check.value;
        if (!text.trim()) { el.checkOut.innerHTML = '<p class="cvt-empty">Paste the text an AI assistant wrote for you, then check it.</p>'; return; }
        if (isEmpty()) { el.checkOut.innerHTML = '<p class="cvt-empty">Add your CV in My CV first: the check compares the text with it.</p>'; return; }
        const flags = C.factCheck(text, M);
        const KIND = { number: 'Number', term: 'Tool / skill', cert: 'Certification', claim: 'Wording', id: 'Source id', name: 'Name' };
        el.checkOut.innerHTML = flags.length
            ? '<p class="cvt-gapnote"><strong>' + flags.length + ' thing(s) to check</strong> before you use this text. Remove anything that isn\'t true, or add it to My CV first if it is.</p><ul class="cvt-flags">' +
                flags.map((f) => '<li><span class="cvt-flag-k">' + esc(KIND[f.kind] || f.kind) + '</span> <strong>' + esc(f.text) + '</strong><span>' + esc(f.note) + '</span></li>').join('') + '</ul>'
            : '<p class="cvt-ok">No unknown numbers, tools, certifications or names found. Still read it once against your CV: this check can\'t judge meaning.</p>';
    }

    /* ---------- start: called by js/cv-mycv.js once the person's CV is known ----------
       opts: { prefix (per-account localStorage key prefix), email (account email, shown when the CV has none),
               photo (picture for the CV header, Edison's own copy only) } */
    let booted = false;
    function boot(master, opts) {
        OPTS = opts || {};
        M = master;
        const pre = OPTS.prefix || 'cvTailor.';
        KEY = { draft: pre + 'draft.v1', jobs: pre + 'jobs.v1', prompt: pre + 'prompt.v1', preset: pre + 'preset.v1', ai: pre + 'ai.v1' };
        aiStore = store.get(KEY.ai, null);
        state = Object.assign(blank(), store.get(KEY.draft, {}));
        el.photo.closest('label').hidden = !OPTS.photo;
        el.instructions.value = store.get(KEY.prompt, null) || C.PRESETS.balanced.text;
        el.preset.value = store.get(KEY.preset, 'balanced');
        fillForm();
        renderJobs();
        analysis = null;
        refresh(true);
        showTab(state.tab);
        if (!booted && document.fonts && document.fonts.ready) document.fonts.ready.then(fitAll);
        booted = true;
    }
    // The CV changed (edited, uploaded, restored): everything is rebuilt from it
    function setMaster(master) {
        M = master;
        if (!booted) return;
        analysis = null;
        refresh(true);
    }
    /* ---------- for js/cv-ai.js ---------- */
    // What the AI is sent: the job, your preferences and the lines ticked in step 3 (with their ids)
    function aiContext() {
        if (!result) return null;
        return { jd: state.jd, target: target(), instructions: el.instructions.value, data: C.payload(result.cv, analysis, target()), name: M && M.person.name };
    }
    function setAi(ai) {
        aiStore = ai ? { h: jobHash(), at: new Date().toISOString(), ai } : null;
        if (aiStore) store.set(KEY.ai, aiStore); else store.del(KEY.ai);
        state.ai = true; save();
        renderPaper(); renderApplication();
    }
    function showAi(on) { state.ai = !!on; save(); renderPaper(); renderApplication(); }
    const aiInfo = () => ({ ai: aiFor(), shown: !!aiNow(), at: aiStore && aiStore.at, view: view() });
    window.CVTailorUI = { boot, setMaster, say, fitAll, isEmpty, aiContext, setAi, showAi, aiInfo, showTab: (t) => showTab(t) };
})();
