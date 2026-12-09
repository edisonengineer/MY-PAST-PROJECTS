/* =========================================================================
   CV tailor: "Job alerts on Telegram" card (cv-tailor/index.html).

   A logged-in visitor picks their field (and optional keywords), ticks the
   agreement and taps "Get job alerts on Telegram". The Google Sheet script
   saves the settings in its "Job alerts" tab and answers with a one-time
   link to the Telegram bot; pressing Start there connects them. Twice a day
   the job monitor (kenya-job-monitor/) sends them matching jobs with a CV,
   cover letter and email drafted from the CV they saved above.

   The card stays hidden until the bot is connected in the sheet (menu
   Website → Connect the job-alerts Telegram bot). Set-up: docs/cv-tailor.md.
   ========================================================================= */
(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const el = {
        card: $('cvt-alerts'), form: $('cvt-al-form'), field: $('cvt-al-field'), keywords: $('cvt-al-keywords'), ebk: $('cvt-al-ebk'),
        consent: $('cvt-al-consent'), save: $('cvt-al-save'), status: $('cvt-al-status'), open: $('cvt-al-open'), link: $('cvt-al-link'),
        more: $('cvt-al-more'), off: $('cvt-al-off')
    };
    if (!el.card) return;
    const accountScript = document.querySelector('script[src*="account.js"]');
    const API = (accountScript && accountScript.dataset.api) || '';
    const FIELDS = { mechanical: 'Mechanical, CAD & manufacturing', civil: 'Civil & structural', electrical: 'Electrical & electronics', graphic: 'Graphic design' };
    let user = null, current = null, busy = false;

    async function apiGet(params) {
        if (!API) return { ok: false, error: 'setup' };
        try { return await (await fetch(API + (API.includes('?') ? '&' : '?') + new URLSearchParams(params))).json(); }
        catch (e) { return { ok: false, error: 'network' }; }
    }
    async function apiPost(params) {
        if (!API) return { ok: false, error: 'setup' };
        try { return await (await fetch(API, { method: 'POST', body: new URLSearchParams(params) })).json(); }
        catch (e) {
            // Some browsers can't read the reply: send it the simple way, then read the result back
            try { await fetch(API, { method: 'POST', mode: 'no-cors', body: new URLSearchParams(params) }); } catch (err) { return { ok: false, error: 'network' }; }
            const back = await apiGet({ action: 'alerts-get', t: params.t });
            return back.ok ? { ok: true, alerts: back.alerts } : back;
        }
    }

    const ERRORS = {
        consent: 'Please tick the agreement first.', off: 'Job alerts were switched off for this account. Contact Nexus CAD Studio if you think that is a mistake.',
        'not-set-up': 'Job alerts are not available yet. Please try again later.', busy: 'Too many tries. Please wait a few minutes.',
        network: 'Could not reach your account. Check your connection and try again.', login: 'Please log in again.'
    };
    function say(text, bad) { el.status.textContent = text || ''; el.status.classList.toggle('is-error', !!bad); }

    function render(a) {
        current = a;
        el.open.hidden = true;
        el.more.hidden = !a;
        el.consent.closest('label').hidden = !!a;
        if (a) {
            el.field.value = FIELDS[a.field] ? a.field : 'mechanical';
            el.keywords.value = a.keywords || '';
            el.ebk.checked = !!a.ebk;
            el.consent.checked = true;
        }
        el.save.textContent = !a ? 'Get job alerts on Telegram' : a.status === 'Waiting' ? 'Get a new Telegram link' : 'Save changes';
        if (!a) return say('');
        if (a.status === 'Waiting') {
            el.open.hidden = !a.link;
            el.link.href = a.link || '#';
            return say('Almost done: open Telegram and press Start to connect. The link works once.');
        }
        if (a.status === 'Paused') return say('⏸ Paused. Send /resume to the bot in Telegram to start again.');
        if (a.status === 'Off') return say('Job alerts were switched off for this account.', true);
        say('✅ Connected. You get new ' + (FIELDS[a.field] || '') + ' jobs on Telegram twice a day (about 07:20 and 17:20).');
    }

    async function load() {
        user = window.NexusAccount.user();
        if (!user || !user.t) { el.card.hidden = true; return; }
        const r = await apiGet({ action: 'alerts-get', t: user.t });
        if (!r.ok || !r.ready) { el.card.hidden = true; return; }   // the bot isn't connected yet: no card
        el.card.hidden = false;
        render(r.alerts);
    }

    el.save.addEventListener('click', async () => {
        if (busy || !user) return;
        if (!current && !el.consent.checked) return say(ERRORS.consent, true);
        busy = true; el.save.disabled = true; say('Saving…');
        const r = await apiPost({ action: 'alerts-save', t: user.t, field: el.field.value, keywords: el.keywords.value.trim(),
            ebk: el.ebk.checked ? '1' : '0', consent: el.consent.checked || current ? '1' : '0' });
        busy = false; el.save.disabled = false;
        if (!r.ok) return say(ERRORS[r.error] || 'Something went wrong. Please try again.', true);
        render(r.alerts);
        if (current && current.status !== 'Waiting') say('Saved. ' + el.status.textContent.replace(/^✅ /, ''));
    });
    el.off.addEventListener('click', async () => {
        if (busy || !user || !confirm('Turn off job alerts? Your alert settings are deleted; your CV stays in your account.')) return;
        busy = true;
        const r = await apiPost({ action: 'alerts-delete', t: user.t });
        busy = false;
        if (!r.ok) return say(ERRORS[r.error] || 'Something went wrong. Please try again.', true);
        el.consent.checked = false;
        render(null);
        say('Job alerts are off.');
    });

    function start() {
        if (!window.NexusAccount) return;
        window.NexusAccount.onChange(load);
        load();
    }
    // js/account.js loads after this file: start once it is there (it always is by DOMContentLoaded)
    if (window.NexusAccount || document.readyState === 'complete') start(); else document.addEventListener('DOMContentLoaded', start);
})();
