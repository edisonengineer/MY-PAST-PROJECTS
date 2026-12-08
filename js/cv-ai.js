/* =========================================================================
   CV tailor: "Tailor with AI" card (cv-tailor/index.html, #cvt-ai).
   Sends the job, the person's preferences and the CV lines ticked in step 3
   to the Cloudflare Worker (worker/, address in js/config.js cvAi.api),
   which takes a credit from the Google Sheet and asks Claude. The answer is
   shown in the preview, letter and email tabs by js/cv-tailor.js (applyAi in
   js/cv-tailor-core.js fact-checks every new sentence against the CV).
   Credits: 1 free per account, then packs bought by M-Pesa (js/pages.js
   NexusMpesa); balances live in the sheet's "CV AI credits" tab.
   ========================================================================= */
(function () {
    'use strict';

    const card = document.getElementById('cvt-ai');
    if (!card) return;
    const CFG = window.SITE_CONFIG || {};
    const AI = CFG.cvAi || {};
    const SHEET = CFG.reviewsApi || '';
    const PAY = CFG.payments || {};
    const $ = (id) => document.getElementById(id);
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const el = { credits: $('cvt-ai-credits'), run: $('cvt-ai-run'), buyBtn: $('cvt-ai-buy-btn'), buy: $('cvt-ai-buy'), out: $('cvt-ai-out'),
        msg: $('cvt-ai-msg'), useWrap: $('cvt-ai-use-wrap'), use: $('cvt-ai-use') };
    const UI = () => window.CVTailorUI;
    const user = () => (window.NexusAccount && window.NexusAccount.user()) || null;
    const track = (p) => { if (window.goatcounter && window.goatcounter.count) window.goatcounter.count({ path: p, event: true }); };

    let balance = null, busy = false, paying = null;
    // A random id for this browser, so one person gets one free AI tailor even with several emails
    const DEVICE = (() => {
        const make = () => (window.crypto && crypto.randomUUID ? crypto.randomUUID() : 'd' + Date.now().toString(36) + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2));
        try { let d = localStorage.getItem('nexus-device'); if (!/^[a-z0-9-]{16,64}$/i.test(d || '')) { d = make(); localStorage.setItem('nexus-device', d); } return d; } catch (e) { return make(); }
    })();
    const PACKS = (AI.packs || [{ id: 'cv1', price: 100, credits: 1 }, { id: 'cv10', price: 500, credits: 10 }]);

    const ERR = {
        login: 'Your login has ended. Log in again (top of the page) and try again.',
        credits: 'You have no AI tailors left. Buy a pack below: it takes a minute with M-Pesa.',
        'free-used': 'The free AI tailor has already been used on this device or connection (one per person). Buy a pack below: KES 100 for one, by M-Pesa.',
        busy: 'That\'s a lot of AI tailors in one hour. Please try again a bit later.',
        'ai-busy': 'The AI is very busy right now. Your credit was given back: try again in a minute.',
        refused: 'The AI could not tailor this one. Your credit was given back. Check the job description is a real job advert.',
        'too-long': 'This CV and job together were too long for one go. Your credit was given back: untick some lines in step 3 and try again.',
        ai: 'The AI did not finish. Your credit was given back: please try again.',
        'jd-short': 'Paste the whole job advert in step 1 first (responsibilities and requirements).',
        'jd-long': 'The job description is very long: paste only the job advert itself.',
        'cv-long': 'Too many lines are ticked for the AI. Untick some in step 3, or choose 1 page.',
        'cv-empty': 'Add your CV in My CV first: the AI only works from your own CV.',
        setup: 'The AI tailor is being set up. Please try again later.',
        origin: 'The AI tailor only works on this website.',
        sheet: 'Could not check your credits right now. Please try again in a minute.',
        network: 'Could not reach the AI service. Check your internet connection and try again.'
    };
    function say(text, kind) {
        el.msg.textContent = text || '';
        el.msg.className = 'cvt-ai-msg' + (kind ? ' is-' + kind : '');
        el.msg.hidden = !text;
    }

    /* ---------- credits ---------- */
    async function loadBalance() {
        const u = user();
        if (!u || !SHEET) { balance = null; paintCredits(); return; }
        try {
            const r = await (await fetch(SHEET + (SHEET.includes('?') ? '&' : '?') + new URLSearchParams({ action: 'cv-ai-balance', t: u.t, d: DEVICE }))).json();
            balance = r && r.ok ? { left: Number(r.left) || 0, free: !!r.free, freeUsed: !!r.freeUsed } : null;
        } catch (e) { balance = null; }
        paintCredits();
    }
    function paintCredits() {
        if (!AI.api) { el.credits.textContent = ''; return; }
        if (!user()) { el.credits.textContent = '(log in to use it)'; return; }
        if (!balance) { el.credits.textContent = ''; return; }
        el.credits.textContent = balance.free ? '(1 free try)' : balance.freeUsed ? '(free try used on this device)' : '(' + balance.left + ' left)';
        el.run.querySelector('span').textContent = balance.left > 0 ? 'Tailor with AI (1 credit)' : 'Tailor with AI';
    }

    /* ---------- buy a pack (M-Pesa prompt, else pay the till by hand) ---------- */
    function openBuy() {
        if (paying) return;
        el.buy.hidden = false;
        const mp = window.NexusMpesa;
        if (!user()) { el.buy.innerHTML = '<p class="cvt-help">Log in first (top of the page): credits are kept in your account.</p>'; return; }
        if (!mp || !mp.enabled()) {
            const wa = CFG.whatsapp || '254708639473';
            el.buy.innerHTML = '<div class="cvt-ai-packs">' + PACKS.map((p) => '<p><strong>' + esc(p.credits + ' AI tailor' + (p.credits > 1 ? 's' : '')) + '</strong> · KES ' + p.price.toLocaleString('en-US') + '</p>').join('') + '</div>' +
                '<p class="cvt-help">Pay by M-Pesa to Buy Goods Till <strong data-no-i18n>' + esc(PAY.mpesaTill || '') + '</strong>, then send the M-Pesa message and your account email on ' +
                '<a href="https://wa.me/' + esc(wa) + '" target="_blank" rel="noopener">WhatsApp</a>. Your credits are added the same day.</p>';
            return;
        }
        el.buy.innerHTML = '<div class="cvt-ai-packs" role="radiogroup" aria-label="Credit packs">' + PACKS.map((p, i) =>
            '<label class="cvt-ai-pack"><input type="radio" name="cvt-ai-pack" value="' + esc(p.id) + '"' + (i === PACKS.length - 1 ? ' checked' : '') + '>' +
            '<span><strong>' + esc(p.credits + ' AI tailor' + (p.credits > 1 ? 's' : '')) + '</strong> <span data-no-i18n>KES ' + p.price.toLocaleString('en-US') + '</span>' +
            (p.credits > 1 ? ' <small>(KES ' + Math.round(p.price / p.credits) + ' each)</small>' : '') + '</span></label>').join('') + '</div>' +
            '<div class="field"><label for="cvt-ai-phone">M-Pesa phone number</label><input id="cvt-ai-phone" type="tel" inputmode="tel" autocomplete="tel" placeholder="07XX XXX XXX"></div>' +
            '<p class="cvt-actions"><button type="button" class="btn btn-mpesa" id="cvt-ai-pay"></button> <button type="button" class="btn btn-outline" id="cvt-ai-buy-close">Not now</button></p>' +
            '<div id="cvt-ai-pay-panel" hidden></div>';
        const pack = () => PACKS.find((p) => p.id === (el.buy.querySelector('input[name="cvt-ai-pack"]:checked') || {}).value) || PACKS[0];
        mp.style();
        const btn = $('cvt-ai-pay'), paint = () => { btn.innerHTML = mp.button(pack().price); };
        paint();
        el.buy.addEventListener('change', paint);
        $('cvt-ai-buy-close').addEventListener('click', () => { el.buy.hidden = true; });
        btn.addEventListener('click', () => {
            const phone = mp.normalize($('cvt-ai-phone').value);
            if (!phone) { say('Type the M-Pesa phone number, e.g. 0712 345 678.', 'error'); $('cvt-ai-phone').focus(); return; }
            const u = user(), p = pack(), panel = $('cvt-ai-pay-panel');
            if (!u) { say(ERR.login, 'error'); return; }
            say('');
            track('cv-ai-buy-' + p.id);
            paying = mp.pay({ api: SHEET, amount: p.price, panel, params: { for: 'cv', pack: p.id, t: u.t, phone },
                onPaid: async () => {
                    paying = null;
                    panel.innerHTML = '<p class="cvt-ok">Paid. Thank you! Your credits are being added…</p>';
                    await loadBalance();
                    if (balance && balance.left > 0) { el.buy.hidden = true; say('Paid: you now have ' + balance.left + ' AI tailor' + (balance.left === 1 ? '' : 's') + '. A receipt is in your email.', 'ok'); }
                    track('cv-ai-paid-' + p.id);
                },
                onStop: (m) => { paying = null; panel.hidden = true; if (m) say(m, 'error'); } });
        });
    }

    /* ---------- run ---------- */
    const STEPS = ['Reading the job description…', 'Matching it with your CV…', 'Rewriting your profile and bullets…', 'Writing your cover letter and email…', 'Preparing likely interview questions…', 'Checking every line against your CV…'];
    async function run() {
        if (busy) return;
        const ui = UI(), ctx = ui && ui.aiContext();
        if (!AI.api) { say(ERR.setup, 'error'); return; }
        const u = user();
        if (!u) { say('Log in first (top of the page). Your first AI tailor is free.', 'error'); return; }
        if (!ctx || ui.isEmpty()) { say(ERR['cv-empty'], 'error'); return; }
        if (String(ctx.jd || '').trim().length < 80) { say(ERR['jd-short'], 'error'); $('cvt-jd').focus(); return; }
        if (balance && balance.left < 1) { say(balance.freeUsed ? ERR['free-used'] : ERR.credits, 'error'); openBuy(); return; }
        busy = true; el.run.disabled = true; say('');
        let i = 0;
        el.out.innerHTML = '<div class="cvt-ai-wait" role="status"><span class="cvt-ai-spin" aria-hidden="true"></span> <span id="cvt-ai-step">' + esc(STEPS[0]) + '</span><small>This takes about a minute. Keep this page open.</small></div>';
        const timer = setInterval(() => { i = Math.min(i + 1, STEPS.length - 1); const s = $('cvt-ai-step'); if (s) s.textContent = STEPS[i]; }, 9000);
        track('cv-ai-run');
        let r;
        try {
            const ctrl = 'AbortController' in window ? new AbortController() : null;
            const stop = ctrl ? setTimeout(() => ctrl.abort(), 5 * 60000) : 0;
            const res = await fetch(AI.api, { method: 'POST', headers: { 'content-type': 'application/json' }, signal: ctrl ? ctrl.signal : undefined,
                body: JSON.stringify({ t: u.t, d: DEVICE, jd: ctx.jd, target: ctx.target, instructions: ctx.instructions, data: ctx.data }) });
            clearTimeout(stop);
            r = await res.json().catch(() => ({ ok: false, error: 'network' }));
        } catch (e) { r = { ok: false, error: 'network' }; }
        clearInterval(timer);
        busy = false; el.run.disabled = false;
        if (r && typeof r.left === 'number' && balance) { balance.left = r.left; balance.free = false; paintCredits(); }
        if (!r || !r.ok) {
            const e = (r && r.error) || 'network';
            say(ERR[e] || ERR.ai, 'error');
            if (e === 'credits' || e === 'free-used') { balance = { left: 0, free: false, freeUsed: e === 'free-used' }; paintCredits(); openBuy(); }
            render();
            track('cv-ai-error-' + e);
            return;
        }
        ui.setAi(r.ai);
        if (!balance) loadBalance();
        render();
        const flagged = (ui.aiInfo().view || { flagged: [] }).flagged.length;
        say('Done. Your CV, cover letter and email below now use the AI version' + (flagged ? ': ' + flagged + ' line(s) are marked for you to check.' : '.'), 'ok');
    }

    /* ---------- results ---------- */
    function render() {
        const ui = UI();
        const info = ui && ui.aiInfo();
        const ai = info && info.ai;
        el.useWrap.hidden = !ai;
        if (!ai) { if (!busy) el.out.innerHTML = ''; return; }
        el.use.checked = info.shown;
        const m = ai.match, flagged = (info.view || { flagged: [] }).flagged;
        const tone = m.score >= 75 ? 'good' : m.score >= 50 ? 'mid' : 'low';
        const chips = (a, cls) => (a.length ? '<p class="cvt-ai-chips">' + a.map((k) => '<span class="' + cls + '">' + esc(k) + '</span>').join('') + '</p>' : '<p class="cvt-hint">None.</p>');
        let html = '<div class="cvt-ai-score is-' + tone + '"><div class="cvt-ai-ring" role="img" aria-label="Match score ' + m.score + ' out of 100" style="--p:' + m.score + '"><span>' + m.score + '</span></div>' +
            '<div><p class="cvt-ai-verdict"><strong>Match score</strong> ' + esc(m.verdict) + '</p>' +
            (info.at ? '<p class="cvt-hint">Tailored ' + esc(new Date(info.at).toLocaleString()) + '. Changing the ticks in step 3 keeps this wording; a new job needs a new AI tailor.</p>' : '') + '</div></div>';
        if (flagged.length) html += '<div class="cvt-ai-flags"><h3>Check ' + flagged.length + ' line(s) before you send</h3><p class="cvt-help">These contain numbers, tools, certificates or names that are not in your CV. They are marked in the preview (on screen only). Edit My CV if they are true, or untick "Show the AI version".</p><ul>' +
            flagged.slice(0, 12).map((f) => '<li><strong>' + esc(f.where) + ':</strong> ' + f.flags.map((x) => '<mark>' + esc(x.text) + '</mark>').join(', ') + '</li>').join('') + '</ul></div>';
        else html += '<p class="cvt-ok">Every AI sentence passed the check against your CV: no new numbers, tools, certificates or names.</p>';
        html += '<div class="cvt-ai-cols"><div><h3>Your strengths for this job</h3><ul>' + m.strengths.map((s) => '<li>' + esc(s) + '</li>').join('') + '</ul></div>' +
            '<div><h3>Gaps, and what to do about them</h3>' + (m.gaps.length ? '<ul>' + m.gaps.map((g) => '<li><strong>' + esc(g.requirement) + '</strong><br>' + esc(g.advice) + '</li>').join('') + '</ul>' : '<p class="cvt-hint">No big gaps found.</p>') + '</div></div>';
        html += '<h3>ATS keywords</h3><p class="cvt-help">Applicant tracking systems scan for the advert\'s words. In your tailored CV:</p>' + chips(m.ats_keywords_used, 'is-in') +
            '<p class="cvt-help">Asked for, but not in your CV (not added, because your CV can\'t prove them):</p>' + chips(m.ats_keywords_missing, 'is-out');
        if (ai.interview.length) html += '<h3>Likely interview questions</h3><div class="cvt-ai-qs">' + ai.interview.map((q, i) =>
            '<details' + (i === 0 ? ' open' : '') + '><summary>' + esc(q.question) + '</summary><p><small>Why they ask:</small> ' + esc(q.why_they_ask) + '</p><p><small>Answer from your CV:</small> ' + esc(q.answer_from_your_cv) + '</p></details>').join('') + '</div>';
        if (ai.notes_for_you.length) html += '<h3>Notes for you</h3><ul>' + ai.notes_for_you.map((n) => '<li>' + esc(n) + '</li>').join('') + '</ul>';
        html += '<p class="cvt-actions"><button type="button" class="btn btn-navy" data-ai-go="cv">See the tailored CV</button> <button type="button" class="btn btn-outline" data-ai-go="letter">Cover letter</button> <button type="button" class="btn btn-outline" data-ai-go="email">Email</button></p>';
        el.out.innerHTML = html;
    }

    /* ---------- events ---------- */
    el.run.addEventListener('click', run);
    el.buyBtn.addEventListener('click', () => { if (el.buy.hidden) openBuy(); else el.buy.hidden = true; });
    el.use.addEventListener('change', () => { UI().showAi(el.use.checked); render(); });
    el.out.addEventListener('click', (e) => {
        const b = e.target.closest('[data-ai-go]');
        if (!b) return;
        UI().showTab(b.dataset.aiGo);
        const out = document.querySelector('.cvt-tabs');
        if (out) out.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    document.addEventListener('cvt:job', () => { if (!busy) render(); });

    if (!AI.api) {
        el.run.disabled = true; el.buyBtn.hidden = true;
        say('Coming soon: the AI tailor is being switched on.', '');
    }
    // js/account.js loads after this file: start once every script has run.
    // CVTailorUI boots after the CV loads and then sends 'cvt:job', which draws a saved AI result.
    function init() {
        if (window.NexusAccount) window.NexusAccount.onChange(() => { loadBalance(); render(); });
        if (UI() && UI().aiContext()) render();
        loadBalance();
    }
    if (window.NexusAccount || document.readyState === 'complete') init(); else document.addEventListener('DOMContentLoaded', init);
})();
