/* =========================================================================
   AI CV tailor backend (Cloudflare Worker). Setup: worker/README.md

   POST /tailor   { t (account login token), d (device id), jd, target, instructions, data }
     1. the Google Sheet checks the login and takes 1 credit (cv-ai-spend);
        the free tailor is refused if this device or connection already had one
     2. Claude tailors the CV, letter, email and interview questions (JSON)
     3. if Claude fails, the credit goes back (cv-ai-refund)
   -> { ok: true, ai, left }  or  { ok: false, error, left? }

   The Claude key and the sheet secret are Worker secrets: they never reach
   the browser. Only pages listed in ALLOWED_ORIGINS may call this.
   ========================================================================= */
import Anthropic from '@anthropic-ai/sdk';
import { readRequest, buildMessages, clean, SCHEMA } from './tailor.js';

const json = (data, status, origin) => new Response(JSON.stringify(data), {
    status: status || 200,
    headers: Object.assign({ 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' }, cors(origin))
});
function cors(origin) {
    if (!origin) return {};
    return { 'access-control-allow-origin': origin, 'access-control-allow-methods': 'POST, OPTIONS', 'access-control-allow-headers': 'content-type', 'access-control-max-age': '86400', vary: 'origin' };
}
function allowed(env, origin) {
    const list = String(env.ALLOWED_ORIGINS || '').split(',').map((s) => s.trim()).filter(Boolean);
    return origin && list.includes(origin) ? origin : '';
}

// The Google Sheet web app (tools/google-sheet-script.gs, "AI CV tailor" section)
export async function sheet(env, action, params) {
    const res = await fetch(env.SHEET_API, {
        method: 'POST',
        headers: { 'content-type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams(Object.assign({ action, secret: env.SHEET_SECRET || '' }, params)).toString(),
        redirect: 'follow'
    });
    try { return await res.json(); } catch (e) { return { ok: false, error: 'sheet' }; }
}

export async function askClaude(env, input) {
    const client = new Anthropic({ apiKey: env.ANTHROPIC_API_KEY, timeout: 5 * 60 * 1000 });
    const { system, messages } = buildMessages(input);
    const stream = client.beta.messages.stream({
        model: env.MODEL || 'claude-opus-5-5',
        max_tokens: 32000,
        system,
        messages,
        output_config: { effort: 'medium', format: { type: 'json_schema', schema: SCHEMA } },
        // If Claude declines on a safety check, the API retries on a suitable model in the same call
        betas: ['server-side-fallback-2026-07-01'],
        fallbacks: 'default'
    });
    const msg = await stream.finalMessage();
    if (msg.stop_reason === 'refusal') throw new Failure('refused');
    if (msg.stop_reason === 'max_tokens') throw new Failure('too-long');
    const out = msg.content.filter((b) => b.type === 'text').map((b) => b.text).join('');
    let ai;
    try { ai = JSON.parse(out); } catch (e) { throw new Failure('ai'); }
    return clean(ai, input.data);
}

// A scrambled code for the visitor's internet connection, so the sheet can limit free tailors
// per connection without ever storing an IP address. Same IP + same secret = same code.
export async function netCode(env, ip) {
    if (!ip) return '';
    const key = await crypto.subtle.importKey('raw', new TextEncoder().encode('net|' + env.SHEET_SECRET), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    const sig = new Uint8Array(await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(ip)));
    return Array.from(sig.slice(0, 16), (b) => b.toString(16).padStart(2, '0')).join('');
}

class Failure extends Error { constructor(code) { super(code); this.code = code; } }

function failureCode(err) {
    if (err instanceof Failure) return err.code;
    if (err instanceof Anthropic.RateLimitError) return 'ai-busy';
    if (err instanceof Anthropic.AuthenticationError || err instanceof Anthropic.PermissionDeniedError) return 'setup';
    if (err instanceof Anthropic.BadRequestError) return 'ai';
    if (err instanceof Anthropic.APIError) return err.status >= 500 ? 'ai-busy' : 'ai';
    return 'ai';
}

export async function tailor(request, env, origin) {
    if (!env.ANTHROPIC_API_KEY || !env.SHEET_SECRET || !env.SHEET_API) return json({ ok: false, error: 'setup' }, 503, origin);
    let body;
    try { body = await request.json(); } catch (e) { return json({ ok: false, error: 'invalid' }, 400, origin); }
    const t = String((body && body.t) || '');
    if (!t || t.length > 600) return json({ ok: false, error: 'login' }, 401, origin);
    const r = readRequest(body);
    if (r.error) return json({ ok: false, error: r.error }, 400, origin);

    const job = crypto.randomUUID();
    const dev = /^[a-z0-9-]{16,64}$/i.test(String(body.d || '')) ? String(body.d) : '';
    const net = await netCode(env, request.headers.get('cf-connecting-ip') || '');
    const spend = await sheet(env, 'cv-ai-spend', { t, job, dev, net });
    if (!spend || !spend.ok) {
        const e = (spend && spend.error) || 'sheet';
        return json({ ok: false, error: e, left: spend && spend.left }, e === 'login' ? 401 : e === 'credits' || e === 'free-used' ? 402 : e === 'busy' ? 429 : 502, origin);
    }
    try {
        const ai = await askClaude(env, r.input);
        return json({ ok: true, ai, left: spend.left }, 200, origin);
    } catch (err) {
        const code = failureCode(err);
        console.error('tailor failed: ' + code + ' ' + (err && err.message));
        const back = await sheet(env, 'cv-ai-refund', { t, job, why: code }).catch(() => null);
        return json({ ok: false, error: code, refunded: !!(back && back.ok), left: back && back.ok ? back.left : spend.left }, code === 'ai-busy' ? 503 : 502, origin);
    }
}

export default {
    async fetch(request, env) {
        const url = new URL(request.url);
        const origin = allowed(env, request.headers.get('origin'));
        if (request.method === 'OPTIONS') return new Response(null, { status: origin ? 204 : 403, headers: cors(origin) });
        if (url.pathname === '/health') return json({ ok: true, ready: !!(env.ANTHROPIC_API_KEY && env.SHEET_SECRET && env.SHEET_API) }, 200, origin);
        if (url.pathname !== '/tailor' || request.method !== 'POST') return json({ ok: false, error: 'not-found' }, 404, origin);
        if (!origin) return json({ ok: false, error: 'origin' }, 403);
        return tailor(request, env, origin);
    }
};
