#!/usr/bin/env node
/* =========================================================================
   Application pack for the job monitor: for each matched job, a tailored
   CV, a cover letter and an application email, built by the SAME engine as
   the website's CV tailor (js/cv-tailor-core.js) from the SAME master data
   (content/cv.js, projects, certificates). So every line is true: nothing
   is invented, gaps are never claimed, prep courses never count as
   certifications.

     node application_pack.js <jobs.json> <out-dir>

   jobs.json:  [{ "id": "...", "title": "...", "company": "...", "url": "...", "text": "full advert",
                  "cv_file": "" }]   (cv_file: a client's CV tailor backup; empty = your website CV)
   Writes to out-dir, per job:  <slug>-CV.pdf  <slug>-Cover-Letter.pdf
   (HTML instead if no Chrome/Chromium is found), and prints a JSON list:
     [{ id, role, company, general, fit: { coverage, matched, gaps, requiredGaps, checks },
        email: { to, subjects, body }, files: [...] }]
   ========================================================================= */
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..');
const CVM = require(path.join(ROOT, 'tools', 'cv-master.js'));
const C = require(path.join(ROOT, 'js', 'cv-tailor-core.js'));
const FONTS = path.join(ROOT, 'fonts', 'print');

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fileSlug = (s) => String(s || '').normalize('NFKD').replace(/[^A-Za-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'Job';

/* ---------- role / company from a listing title ---------- */
// "Mechanical Engineer Job at Acme Ltd" / "Mechanical Engineer - Acme Ltd" / "Vacancies at KenGen"
function splitTitle(title, company) {
    let role = String(title || '').trim();
    let org = String(company || '').trim();
    const m = role.match(/^(.*?)\s+(?:jobs?|vacanc(?:y|ies)|opportunit(?:y|ies)|position)?\s*at\s+(.+)$/i) || role.match(/^(.*?)\s+[–—-]\s+(.+)$/);
    if (m && m[1].trim().length > 2) { role = m[1].trim(); if (!org) org = m[2].trim(); }
    role = role.replace(/\s+(?:jobs?|vacanc(?:y|ies))$/i, '').replace(/^\d+\s+/, '').trim();
    org = org.replace(/\s*[,(].*$/, '').replace(/\s+(?:kenya|nairobi|mombasa)$/i, '').trim();
    // Generic "13 Vacancies Open At KenGen": no single role to name
    if (/^(?:\d+\s+)?(?:new\s+)?(?:job\s+)?(?:vacanc|opportunit|career|job|position)/i.test(title)) role = '';
    return { role, company: org };
}

/* ---------- printable pages ---------- */
function fontCss() {
    const face = (fam, w, f) => fs.existsSync(path.join(FONTS, f))
        ? `@font-face{font-family:'${fam}';font-weight:${w};src:url('file://${path.join(FONTS, f)}') format('woff2');}` : '';
    return face('CV Sans', 400, 'cv-sans-400.woff2') + face('CV Sans', 600, 'cv-sans-600.woff2') + face('CV Sans', 700, 'cv-sans-700.woff2') + face('CV Serif', 600, 'cv-serif-600.woff2');
}
const BASE_CSS = `
@page{size:A4;margin:14mm 15mm 12mm}
*{box-sizing:border-box}
body{font-family:'CV Sans',Arial,Helvetica,sans-serif;font-size:9.6pt;line-height:1.36;color:#1d2430;margin:0}
h1{font-family:'CV Serif',Georgia,serif;font-weight:600;font-size:21pt;margin:0;color:#0f2a44}
.title{font-weight:600;color:#2a5d8f;margin:2px 0 4px}
.contact{color:#4a5563;font-size:9pt}
.contact a{color:inherit;text-decoration:none}
h2{font-size:10.5pt;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:#0f2a44;border-bottom:1.2px solid #2a5d8f;padding-bottom:2px;margin:12px 0 6px}
.item{margin:0 0 7px;break-inside:avoid}
.row{display:flex;justify-content:space-between;gap:12px}
.row>.muted{white-space:nowrap}
.row b{font-weight:600}
.muted{color:#5b6573}
ul{margin:2px 0 0 0;padding-left:15px}
li{margin:1px 0}
.chips{margin:0}
p{margin:0 0 8px}
`;

function cvHtml(cv) {
    const p = cv.person;
    const contact = [p.location, p.phone, p.linkedin && `<a href="${esc(p.linkedin)}">LinkedIn</a>`, p.portfolio && `<a href="${esc(p.portfolio)}">${esc(p.portfolio.replace(/^https?:\/\//, '').replace(/\/$/, ''))}</a>`]
        .filter(Boolean).map((x) => (/^</.test(x) ? x : esc(x))).join(' · ');
    const out = [`<h1>${esc(p.name)}</h1><div class="title">${esc(p.title)}</div><div class="contact">${contact}</div>`];
    if (cv.summary) out.push(`<h2>Profile</h2><p>${esc(cv.summary.text)}</p>`);
    if (cv.keySkills.length) out.push(`<h2>Relevant skills</h2><p class="chips">${cv.keySkills.map(esc).join(' · ')}</p>`);
    if (cv.experience.length) {
        out.push('<h2>Experience</h2>');
        cv.experience.forEach((x) => out.push(`<div class="item"><div class="row"><span><b>${esc(x.role)}</b>, ${esc(x.org)}</span><span class="muted">${esc(x.dates)}</span></div>`
            + (x.points.length ? `<ul>${x.points.map((b) => `<li>${esc(b.text)}</li>`).join('')}</ul>` : '') + '</div>'));
    }
    if (cv.projects.length) {
        out.push('<h2>Selected projects</h2>');
        cv.projects.forEach((pr) => out.push(`<div class="item"><div class="row"><b>${esc(pr.title)}</b><span class="muted">${esc(pr.year || '')}</span></div>`
            + `<div>${esc(pr.summary)}</div>` + (pr.points.length ? `<ul>${pr.points.map((b) => `<li>${esc(b.text)}</li>`).join('')}</ul>` : '')
            + (pr.tags && pr.tags.length ? `<div class="muted">Tools: ${pr.tags.map(esc).join(', ')}</div>` : '') + '</div>'));
    }
    if (cv.education.length) {
        out.push('<h2>Education</h2>');
        cv.education.forEach((e) => out.push(`<div class="item"><div class="row"><span><b>${esc(e.title)}</b>, ${esc(e.org)}</span><span class="muted">${esc(e.dates)}</span></div>${e.note ? `<div class="muted">${esc(e.note)}</div>` : ''}</div>`));
    }
    if (cv.skills.length) out.push(`<h2>Skills</h2><ul>${cv.skills.map((s) => `<li>${esc(s.text)}</li>`).join('')}</ul>`);
    if (cv.certificates.length) out.push(`<h2>Certifications &amp; training</h2><ul>${cv.certificates.map((c) => `<li>${esc(c.title)} (${esc(c.issuer)})</li>`).join('')}</ul>`);
    if (cv.languages.length) out.push(`<h2>Languages</h2><p>${cv.languages.map(esc).join(' · ')}</p>`);
    if (cv.memberships.length) out.push(`<h2>Memberships</h2><ul>${cv.memberships.map((m) => `<li>${esc(m)}</li>`).join('')}</ul>`);
    return page(`${p.name} – CV`, out.join('\n'));
}

function letterHtml(letter) {
    // letter.plain is the finished letter as text; keep its paragraphs and line breaks
    const blocks = String(letter.plain).trim().split(/\n{2,}/);
    const body = blocks.map((b, i) => (i === 0 ? `<p class="contact" style="font-size:9.5pt">${esc(b).replace(/\n/g, '<br>')}</p>` : `<p>${esc(b).replace(/\n/g, '<br>')}</p>`)).join('\n');
    return page('Cover letter', `<style>body{font-size:10.5pt;line-height:1.5}p{margin:0 0 11px}</style>${body}`);
}

function page(title, body) {
    return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>${esc(title)}</title><style>${fontCss()}${BASE_CSS}</style></head><body>${body}</body></html>`;
}

/* ---------- HTML -> PDF with headless Chrome / Chromium ---------- */
function findChrome() {
    const candidates = [process.env.CHROME_PATH, 'google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', '/opt/pw-browsers/chromium/chrome-linux/chrome'];
    for (const c of candidates.filter(Boolean)) {
        try { execFileSync(c, ['--version'], { stdio: 'ignore', timeout: 15000 }); return c; } catch (e) { /* try next */ }
    }
    return null;
}

function toPdf(chrome, htmlFile, pdfFile) {
    const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-'));
    try {
        execFileSync(chrome, ['--headless=new', '--no-sandbox', '--disable-gpu', '--no-pdf-header-footer', '--print-to-pdf-no-header',
            `--user-data-dir=${profile}`, `--print-to-pdf=${pdfFile}`, 'file://' + htmlFile], { stdio: 'ignore', timeout: 60000 });
        return fs.existsSync(pdfFile) && fs.statSync(pdfFile).size > 1000;
    } catch (e) {
        return false;
    } finally {
        fs.rmSync(profile, { recursive: true, force: true });
    }
}

const pdfPages = (file) => (fs.readFileSync(file, 'latin1').match(/\/Type\s*\/Page(?![s\w])/g) || []).length;

/* Render the CV; while it runs past one page, untick the least relevant line
   (the website tailor's "Fit to length") and try again. */
function renderCv(master, analysis, outDir, base, chrome) {
    const state = { include: {} };
    let result = C.compose(master, analysis, { length: 1 }, state);
    const htmlFile = path.join(outDir, `${base}-CV.html`);
    const pdfFile = path.join(outDir, `${base}-CV.pdf`);
    for (let round = 0; round < 25; round++) {
        fs.writeFileSync(htmlFile, cvHtml(result.cv));
        if (!chrome || !toPdf(chrome, htmlFile, pdfFile)) return { result, file: htmlFile };
        if (pdfPages(pdfFile) <= 1) break;
        const drop = C.trimOrder(result).filter((id) => state.include[id] !== false).slice(0, 1);
        if (!drop.length) break;
        drop.forEach((id) => { state.include[id] = false; });
        result = C.compose(master, analysis, { length: 1 }, state);
    }
    fs.unlinkSync(htmlFile);
    return { result, file: pdfFile };
}

/* ---------- one job ---------- */
function buildPack(master, job, outDir, chrome) {
    const { role, company } = splitTitle(job.title, job.company);
    const jd = String(job.text || job.title || '');
    const target = { role, company, jd };
    const analysis = C.analyse(jd, master, 'auto', target);
    const base = fileSlug([company, role || 'Application'].filter(Boolean).join(' '));
    const cvOut = renderCv(master, analysis, outDir, base, chrome);
    const result = cvOut.result;
    const letter = C.coverLetter(result.cv, analysis, master, target, '');
    const email = C.applicationEmail(result.cv, analysis, master, target, '');

    // An address belonging to the job site itself (e.g. info@jobsite.co.ke) is not the employer's
    let to = email.to || '';
    try {
        const host = new URL(job.url).hostname.replace(/^www\./, '');
        if (to && to.toLowerCase().endsWith('@' + host.toLowerCase())) to = '';
    } catch (e) { /* bad url: keep */ }

    const files = [cvOut.file];
    const htmlFile = path.join(outDir, `${base}-Cover-Letter.html`);
    fs.writeFileSync(htmlFile, letterHtml(letter));
    const pdfFile = path.join(outDir, `${base}-Cover-Letter.pdf`);
    if (chrome && toPdf(chrome, htmlFile, pdfFile)) { fs.unlinkSync(htmlFile); files.push(pdfFile); } else files.push(htmlFile);

    // Only real tools / skills / certifications (not soft skills, languages or loose keywords)
    const terms = analysis.terms.filter((t) => !['soft', 'lang', 'other'].includes(t.group));
    return {
        id: job.id,
        role, company,
        fit: {
            coverage: analysis.coverage,
            matched: terms.filter((t) => t.status === 'matched').map((t) => t.label),
            gaps: terms.filter((t) => t.status === 'gap').map((t) => t.label + (t.level === 'required' ? ' (required)' : '')),
            requiredGaps: analysis.counts.requiredGaps,
            checks: (analysis.checks || []).map((c) => c.text || c.note || String(c)).slice(0, 4),
        },
        email: { to, subjects: email.subjects, body: email.body },
        general: !role,   // e.g. "7 Vacancies Open At KenGen": pick the role yourself
        files,
    };
}

/* Your CV as the live website has it: CV_SITE_ROOT is a checkout of
   nexuscadstudio.github.io (the workflow makes one). Without it, or if it
   can't be read, this repository's copy of the CV data is used. */
function websiteMaster() {
    const site = process.env.CV_SITE_ROOT;
    if (site) {
        try {
            return require(path.join(site, 'tools', 'cv-master.js')).buildMaster(site);
        } catch (e) {
            console.error(`CV_SITE_ROOT (${site}) could not be read, using this repository's CV: ${e.message}`);
        }
    }
    return CVM.buildMaster(ROOT);
}

/* Your website CV (no cv_file), or a client's CV: a CV tailor backup file
   ({"format":"nexus-cv-tailor","cv":{...}}) or a bare raw CV. */
function masterFor(cvFile, cache) {
    const key = cvFile || 'website';
    if (!cache.has(key)) {
        if (!cvFile) cache.set(key, websiteMaster());
        else {
            const data = JSON.parse(fs.readFileSync(cvFile, 'utf8'));
            const raw = data && data.format === 'nexus-cv-tailor' ? data.cv : data;
            if (!raw || typeof raw !== 'object' || !raw.person) throw new Error('cv_file is not a CV tailor backup');
            cache.set(key, C.normalizeMaster(raw));
        }
    }
    return cache.get(key);
}

function main() {
    const [jobsFile, outDir] = process.argv.slice(2);
    if (!jobsFile || !outDir) { console.error('usage: node application_pack.js <jobs.json> <out-dir>'); process.exit(64); }
    fs.mkdirSync(outDir, { recursive: true });
    const jobs = JSON.parse(fs.readFileSync(jobsFile, 'utf8'));
    const chrome = findChrome();
    if (!chrome) console.error('No Chrome/Chromium found: CV and letter are written as HTML instead of PDF.');
    const masters = new Map();
    const out = [];
    for (const job of jobs) {
        try { out.push(buildPack(masterFor(job.cv_file, masters), job, path.resolve(outDir), chrome)); } catch (e) { console.error(`Pack failed for ${job.id}: ${e.message}`); }
    }
    process.stdout.write(JSON.stringify(out));
}

if (require.main === module) main();
module.exports = { splitTitle, buildPack, cvHtml, letterHtml, masterFor };
