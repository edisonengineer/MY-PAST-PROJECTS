/* Tests for the AI CV tailor Worker, with the Google Sheet and Claude faked:
     cd worker && npm install && npm test
   Nothing is sent anywhere and no key is needed. */
import assert from 'node:assert/strict';
import worker from './src/index.js';
import { readRequest, clean, SCHEMA } from './src/tailor.js';

const ORIGIN = 'https://edisonengineer.github.io';
const env = { ANTHROPIC_API_KEY: 'test-key', SHEET_SECRET: 's3cret', SHEET_API: 'https://sheet.example/exec', ALLOWED_ORIGINS: ORIGIN, MODEL: 'claude-opus-5-5' };

const data = {
    target: { role: 'Design Engineer', company: 'Acme' },
    verified_cv: {
        person: { name: 'Jane Doe', title: 'Mechanical Engineer' },
        summary: { id: 'summary-1', text: 'Mechanical engineer with SolidWorks experience.' },
        experience: [{ id: 'exp-a', role: 'Intern', organisation: 'KIRDI', dates: '2024', bullets: [{ id: 'exp-a-1', text: 'Modelled 12 parts in SolidWorks.' }] }],
        projects: [{ id: 'prj-b', title: 'Bench vise', bullets: [{ id: 'prj-b-1', text: 'Designed a bench vise.' }] }],
        skills: [], education: [], certificates_and_training: []
    }
};
const jd = 'We are hiring a Design Engineer to produce SolidWorks models, drawings and FEA for fabricated steel products in Nairobi.';
const answer = {
    match: { score: 140, verdict: 'Good fit.', strengths: ['SolidWorks'], gaps: [{ requirement: 'FEA', advice: 'Mention coursework.' }], ats_keywords_used: ['SolidWorks'], ats_keywords_missing: ['FEA'] },
    cv: {
        headline: 'Mechanical Design Engineer', summary: 'Design-focused mechanical engineer.', key_skills: ['SolidWorks'],
        experience: [{ id: 'exp-a', bullets: [{ text: 'Modelled 12 parts in SolidWorks for production.', sources: ['exp-a-1', 'made-up-id'] }] }, { id: 'exp-fake', bullets: [{ text: 'Invented.', sources: [] }] }],
        projects: [{ id: 'prj-b', bullets: [{ text: 'Designed a bench vise.', sources: ['prj-b-1'] }] }]
    },
    cover_letter: { salutation: 'Dear Hiring Team,', paragraphs: ['P1', 'P2', 'P3'], signoff: 'Yours sincerely,' },
    email: { subject: 'Jane Doe - Design Engineer', body: 'Hello' },
    interview: [{ question: 'Tell us about SolidWorks.', why_they_ask: 'Core tool.', answer_from_your_cv: 'KIRDI parts.' }],
    notes_for_you: ['Check FEA.']
};

// --- fake network ---
let calls = [], sheetReply = {}, claudeMode = 'ok', claudeBody = null;
function sse(events) {
    const text = events.map((e) => 'event: ' + e.type + '\ndata: ' + JSON.stringify(e) + '\n\n').join('');
    return new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream', 'request-id': 'req_test' } });
}
globalThis.fetch = async (input, init) => {
    const url = String(input && input.url ? input.url : input);
    if (url.startsWith(env.SHEET_API)) {
        const p = Object.fromEntries(new URLSearchParams(init.body));
        calls.push(p);
        return new Response(JSON.stringify(sheetReply[p.action] || { ok: false }), { headers: { 'content-type': 'application/json' } });
    }
    if (url.includes('api.anthropic.com')) {
        claudeBody = JSON.parse(init.body);
        calls.push({ action: 'claude', headers: init.headers });
        if (claudeMode === 'overloaded') return new Response(JSON.stringify({ type: 'error', error: { type: 'overloaded_error', message: 'Overloaded' } }), { status: 529, headers: { 'content-type': 'application/json', 'x-should-retry': 'false' } });
        const text = JSON.stringify(answer);
        return sse([
            { type: 'message_start', message: { id: 'msg_1', type: 'message', role: 'assistant', model: env.MODEL, content: [], stop_reason: null, stop_sequence: null, usage: { input_tokens: 10, output_tokens: 0 } } },
            { type: 'content_block_start', index: 0, content_block: { type: 'text', text: '' } },
            { type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: text.slice(0, 50) } },
            { type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: text.slice(50) } },
            { type: 'content_block_stop', index: 0 },
            { type: 'message_delta', delta: { stop_reason: claudeMode === 'refusal' ? 'refusal' : 'end_turn', stop_sequence: null }, usage: { output_tokens: 200 } },
            { type: 'message_stop' }
        ]);
    }
    throw new Error('unexpected fetch ' + url);
};
const post = (body, origin) => worker.fetch(new Request('https://w.example/tailor', { method: 'POST', headers: Object.assign({ 'content-type': 'application/json' }, origin === null ? {} : { origin: origin || ORIGIN }), body: JSON.stringify(body) }), env);
const good = { t: 'tok.sig', jd, target: data.target, instructions: 'Warm tone', data };

let n = 0;
async function test(name, fn) { calls = []; claudeMode = 'ok'; claudeBody = null; sheetReply = {}; await fn(); n++; console.log('ok', name); }

await test('schema: every object is closed and lists all its keys', () => {
    const walk = (s) => {
        if (s.type === 'object') { assert.equal(s.additionalProperties, false); assert.deepEqual(s.required.slice().sort(), Object.keys(s.properties).sort()); Object.values(s.properties).forEach(walk); }
        if (s.type === 'array') walk(s.items);
    };
    walk(SCHEMA);
});
await test('readRequest refuses a short job description or an empty CV', () => {
    assert.equal(readRequest({ jd: 'short', data }).error, 'jd-short');
    assert.equal(readRequest({ jd, data: { verified_cv: { experience: [], projects: [] } } }).error, 'cv-empty');
    assert.equal(readRequest({ jd: 'x'.repeat(20001), data }).error, 'jd-long');
    assert.ok(readRequest({ jd, data }).input);
});
await test('clean() drops unknown roles and source ids and caps the score', () => {
    const c = clean(answer, data);
    assert.equal(c.match.score, 100);
    assert.deepEqual(c.cv.experience.map((x) => x.id), ['exp-a']);
    assert.deepEqual(c.cv.experience[0].bullets[0].sources, ['exp-a-1']);
});
await test('other websites are refused', async () => {
    const r = await post(good, 'https://evil.example');
    assert.equal(r.status, 403);
    assert.equal(calls.length, 0);
});
await test('CORS preflight from the site', async () => {
    const r = await worker.fetch(new Request('https://w.example/tailor', { method: 'OPTIONS', headers: { origin: ORIGIN } }), env);
    assert.equal(r.status, 204);
    assert.equal(r.headers.get('access-control-allow-origin'), ORIGIN);
});
await test('the device id and a scrambled network code go to the sheet, never the IP', async () => {
    sheetReply['cv-ai-spend'] = { ok: false, error: 'free-used', left: 0 };
    const body = JSON.stringify(Object.assign({}, good, { d: 'dev-test-0000-0000-0001' }));
    const r = await worker.fetch(new Request('https://w.example/tailor', { method: 'POST', headers: { origin: ORIGIN, 'cf-connecting-ip': '197.248.10.20' }, body }), env);
    assert.equal(r.status, 402);
    assert.equal((await r.json()).error, 'free-used');
    const c = calls.find((x) => x.action === 'cv-ai-spend');
    assert.equal(c.dev, 'dev-test-0000-0000-0001');
    assert.match(c.net, /^[a-f0-9]{32}$/);
    assert.ok(!JSON.stringify(c).includes('197.248'));
    assert.ok(!calls.some((x) => x.action === 'claude'));
});
await test('no credits: Claude is not called', async () => {
    sheetReply['cv-ai-spend'] = { ok: false, error: 'credits', left: 0 };
    const r = await post(good);
    assert.equal(r.status, 402);
    assert.equal((await r.json()).error, 'credits');
    assert.ok(!calls.some((c) => c.action === 'claude'));
    assert.equal(calls[0].secret, 's3cret');
});
await test('happy path: credit taken, Claude asked with the schema and fallbacks, answer cleaned', async () => {
    sheetReply['cv-ai-spend'] = { ok: true, left: 4 };
    const r = await post(good);
    const out = await r.json();
    assert.equal(r.status, 200, JSON.stringify(out));
    assert.equal(out.ok, true);
    assert.equal(out.left, 4);
    assert.equal(out.ai.cv.experience.length, 1);
    assert.equal(claudeBody.model, 'claude-opus-5-5');
    assert.equal(claudeBody.output_config.format.type, 'json_schema');
    assert.equal(claudeBody.fallbacks, 'default');
    assert.ok(claudeBody.messages[0].content.includes('<job_description>'));
    assert.ok(!('thinking' in claudeBody) || claudeBody.thinking.type === 'adaptive');
    assert.ok(!calls.some((c) => c.action === 'cv-ai-refund'));
});
await test('Claude refuses: the credit is given back', async () => {
    sheetReply['cv-ai-spend'] = { ok: true, left: 2 };
    sheetReply['cv-ai-refund'] = { ok: true, left: 3 };
    claudeMode = 'refusal';
    const out = await (await post(good)).json();
    assert.equal(out.error, 'refused');
    assert.equal(out.refunded, true);
    assert.equal(out.left, 3);
    const spend = calls.find((c) => c.action === 'cv-ai-spend'), back = calls.find((c) => c.action === 'cv-ai-refund');
    assert.equal(spend.job, back.job);
});
await test('Claude overloaded: busy error and refund', async () => {
    sheetReply['cv-ai-spend'] = { ok: true, left: 2 };
    sheetReply['cv-ai-refund'] = { ok: true, left: 3 };
    claudeMode = 'overloaded';
    const r = await worker.fetch(new Request('https://w.example/tailor', { method: 'POST', headers: { origin: ORIGIN }, body: JSON.stringify(good) }), Object.assign({}, env));
    const out = await r.json();
    assert.equal(out.error, 'ai-busy');
    assert.equal(out.refunded, true);
});
await test('not set up: clear error, nothing called', async () => {
    const r = await worker.fetch(new Request('https://w.example/tailor', { method: 'POST', headers: { origin: ORIGIN }, body: JSON.stringify(good) }), Object.assign({}, env, { ANTHROPIC_API_KEY: '' }));
    assert.equal((await r.json()).error, 'setup');
    assert.equal(calls.length, 0);
});
console.log('\n' + n + ' worker tests passed');
