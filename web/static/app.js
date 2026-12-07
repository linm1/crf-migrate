'use strict'
const $ = (id) => document.getElementById(id)
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
const DPI = 100, ROW_CAP = 200

const ICON = {
  go: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M2 8h12M9 3l5 5-5 5"/></svg>',
  up: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M8 13V3M4 7l4-4 4 4M3 14h10"/></svg>',
  down: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M8 3v10M4 9l4 4 4-4M3 2h10"/></svg>',
  check: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M3 8.5l3.5 3.5L13 4.5"/></svg>',
  prev: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M10 3L5 8l5 5"/></svg>',
  next: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M6 3l5 5-5 5"/></svg>',
}
const pill = (btn, label, icon, { go = false, busy = false, disabled = false } = {}) => {
  btn.className = 'pill ' + (go ? 'go' : 'ghost')
  btn.innerHTML = `${esc(busy ? 'Working…' : label)}<span class="ic">${ICON[icon]}</span>`
  btn.disabled = disabled || busy
  btn.setAttribute('aria-busy', busy ? 'true' : 'false')
}

// ---- glyph disc (13×13 matrix in a black disc), from the taste canvas ----
const DIGITS = { 0: ['111', '101', '101', '101', '111'], 1: ['010', '110', '010', '010', '111'], 2: ['111', '001', '111', '100', '111'],
  3: ['111', '001', '111', '001', '111'], 4: ['101', '101', '111', '001', '001'], 5: ['111', '100', '111', '001', '111'],
  6: ['111', '100', '111', '101', '111'], 7: ['111', '001', '010', '010', '010'], 8: ['111', '101', '111', '101', '111'], 9: ['111', '101', '111', '001', '111'] }
const glyphDigits = (a, b) => {
  const on = new Set(), put = (d, r0, c0) => DIGITS[d].forEach((row, r) => [...row].forEach((v, c) => v === '1' && on.add((r0 + r) * 13 + c0 + c)))
  const s = String(a).padStart(2, '0') + String(b).padStart(2, '0')
  put(s[0], 1, 3); put(s[1], 1, 7); put(s[2], 7, 3); put(s[3], 7, 7)
  return on
}
const glyphDraw = (cv, on) => {
  const s = cv.clientWidth, dpr = devicePixelRatio || 1
  if (!s) return
  cv.width = s * dpr; cv.height = s * dpr
  const x = cv.getContext('2d'); x.scale(dpr, dpr)
  x.fillStyle = '#000'; x.beginPath(); x.arc(s / 2, s / 2, s / 2, 0, Math.PI * 2); x.fill()
  const p = s / 16.2, cell = p * .78, o = (s - 13 * p) / 2 + (p - cell) / 2
  for (let r = 0; r < 13; r++) for (let c = 0; c < 13; c++) {
    if ((c - 6) ** 2 + (r - 6) ** 2 > 43.6) continue
    x.fillStyle = on.has(r * 13 + c) ? '#fff' : '#1c1c1c'
    x.beginPath(); x.roundRect(o + c * p, o + r * p, cell, cell, cell * .15); x.fill()
  }
}

// ---- state ----
let S = null            // /api/state
let M = { matches: [], fields: [] }
let sel = null          // selected annotation_id
let fStatus = 'all', fType = 'all'
let outPage = 1, outVer = 0
let busy = ''           // name of the running phase button

async function api(path, { method = 'GET', body, raw } = {}) {
  const opt = { method }
  if (raw) { opt.body = raw; opt.headers = { 'Content-Type': 'application/pdf' } }
  else if (method === 'POST') { opt.body = JSON.stringify(body || {}); opt.headers = { 'Content-Type': 'application/json' } }
  let res
  try { res = await fetch(path, opt) } catch { throw new Error('Cannot reach the local server.') }
  const data = await res.json().catch(() => ({ ok: false, error: `Unexpected response (${res.status}).` }))
  if (!data.ok) throw new Error(data.error || 'Request failed.')
  return data
}
const setErr = (key, msg) => { const el = $('err-' + key); el.hidden = !msg; el.textContent = msg || '' }
const act = async (key, fn) => {
  setErr(key, '')
  try { await fn() } catch (e) { setErr(key, e.message) }
  busy = ''
  render()
}
async function loadAll() {
  S = await api('/api/state')
  M = S.phases['3'] === 'done' ? await api('/api/matches') : { matches: [], fields: [] }
}
const post = async (path, body) => { S = await api(path, { method: 'POST', body }); M = S.phases['3'] === 'done' ? await api('/api/matches') : { matches: [], fields: [] } }

// ---- render ----
const PHASE_NAMES = ['Source', 'Target', 'Match', 'Output']
const count = (k, v, sub) => `<div><span class="k">${esc(k)}</span><span class="num">${esc(v)}</span>${sub ? `<span class="v">${esc(sub)}</span>` : ''}</div>`

function nextAction() {
  const ph = S.phases
  if (!S.uploads.source || !S.uploads.target) return null
  if (ph['1'] !== 'done') return 1
  if (ph['2'] !== 'done') return 2
  if (ph['3'] !== 'done') return 3
  if (ph['4'] !== 'done') return 4
  return null
}

function render() {
  if (!S) return
  const next = nextAction(), ph = S.phases
  // header
  $('strip').innerHTML = PHASE_NAMES.map((n, i) => `<li data-s="${ph[i + 1]}"><i></i>${String(i + 1).padStart(2, '0')} ${n} · ${ph[i + 1]}</li>`).join('')
  const sel0 = $('profile')
  if (sel0.options.length !== S.profiles.length) sel0.innerHTML = S.profiles.map((p) => `<option>${esc(p)}</option>`).join('')
  sel0.value = S.profile
  // disc: completed phases over matched percent
  const done = Object.values(ph).filter((v) => v === 'done').length
  const approved = S.summary.by_status.approved || 0
  const pct = S.summary.total ? Math.min(99, Math.round(approved / S.summary.total * 100)) : 0
  glyphDraw($('disc'), glyphDigits(done, pct))
  $('disc').setAttribute('aria-label', `${done} of 4 phases complete, ${pct} percent of matches approved`)
  // setup
  for (const d of ['source', 'target']) {
    $('drop-' + d).classList.toggle('has', S.uploads[d])
    if (!S.uploads[d]) $('name-' + d).textContent = 'Drop a PDF or click to choose'
    else if (!$('name-' + d).dataset.n) $('name-' + d).textContent = `Uploaded · ${S.pages[d]} pages`
    else $('name-' + d).textContent = `${$('name-' + d).dataset.n} · ${S.pages[d]} pages`
  }
  // extract
  const c = S.counts
  $('counts1').innerHTML = count('Annotations', ph['1'] === 'done' ? c.annotations : '—') + count('Source fields', ph['1'] === 'done' ? c.source_fields : '—') + count('Arrows', ph['1'] === 'done' ? c.arrows : '—')
  $('counts2').innerHTML = count('Target fields', ph['2'] === 'done' ? c.fields : '—')
  pill($('run1'), 'Extract source', 'go', { go: next === 1, busy: busy === 'run1', disabled: !S.uploads.source })
  pill($('run2'), 'Extract target', 'go', { go: next === 2, busy: busy === 'run2', disabled: !S.uploads.target })
  const cats = Object.entries(c.categories).sort((a, b) => b[1] - a[1])
  $('cats').innerHTML = cats.length && ph['1'] === 'done'
    ? `<div class="table-wrap"><table><thead><tr><th>Category</th><th class="r">Annotations</th></tr></thead><tbody>${cats.map(([k, v]) => `<tr><td>${esc(k)}</td><td class="r">${v}</td></tr>`).join('')}</tbody></table></div>` : ''
  // match
  const sm = S.summary, bt = Object.entries(sm.by_type), bs = sm.by_status
  $('sum3').innerHTML = ph['3'] === 'done'
    ? count('Matches', sm.total) + count('Approved', bs.approved || 0) + count('Re-pairing', bs['re-pairing'] || 0) + count('Pending', bs.pending || 0)
      + count('By type', '', bt.map(([k, v]) => `${k} ${v}`).join(' · ')) : ''
  pill($('run3'), ph['3'] === 'done' ? 'Re-run matching' : 'Run matching', 'go', { go: next === 3, busy: busy === 'run3', disabled: ph['1'] !== 'done' || ph['2'] !== 'done' })
  $('review').hidden = ph['3'] !== 'done'
  if (ph['3'] === 'done') renderReview()
  // output
  const approvedN = bs.approved || 0
  pill($('run4'), ph['4'] === 'done' ? 'Regenerate output' : 'Generate output', 'go', { go: next === 4, busy: busy === 'run4', disabled: ph['3'] !== 'done' || !approvedN })
  $('qc').innerHTML = S.qc ? qcSummary(S.qc) : (ph['4'] === 'stale' ? '<div><span class="k">Output</span><span class="v">Stale — matches changed. Generate again.</span></div>' : '')
  $('dl').querySelectorAll('a').forEach((a) => a.remove())
  if (S.has_output && S.qc) {
    $('dl').insertAdjacentHTML('afterbegin',
      `<a class="pill ghost" href="/api/download?what=output" download>Download PDF<span class="ic">${ICON.down}</span></a>` +
      `<a class="pill ghost" href="/api/download?what=qc" download>qc_report.json<span class="ic">${ICON.down}</span></a>`)
  }
  renderOutput()
}

function qcSummary(qc) {
  const parts = Object.entries(qc).slice(0, 8).map(([k, v]) => {
    const val = Array.isArray(v) ? v.length : (v && typeof v === 'object') ? Object.keys(v).length : v
    return count(k.replace(/_/g, ' '), val)
  })
  return parts.join('')
}

function renderReview() {
  const types = [...new Set(M.matches.map((m) => m.match_type))]
  const ft = $('f-type')
  if (ft.dataset.k !== types.join('|')) { ft.innerHTML = ['all', ...types].map((t) => `<option>${esc(t)}</option>`).join(''); ft.dataset.k = types.join('|') }
  ft.value = fType
  const statuses = ['all', 'pending', 'approved', 're-pairing']
  $('f-status').innerHTML = statuses.map((s) => `<button type="button" data-s="${s}" aria-pressed="${fStatus === s}">${s}</button>`).join('')
  const pendingExact = M.matches.filter((m) => m.match_type === 'exact' && m.status !== 'approved').length
  pill($('approve-exact'), `Approve all exact (${pendingExact})`, 'check', { disabled: !pendingExact || !!busy })
  const rows = M.matches.filter((m) => (fStatus === 'all' || m.status === fStatus) && (fType === 'all' || m.match_type === fType))
  const shown = rows.slice(0, ROW_CAP)
  $('mbody').innerHTML = shown.map((m) => `<tr data-id="${esc(m.annotation_id)}" class="${m.annotation_id === sel ? 'sel' : ''}">
    <td class="clip" title="${esc(m.text)}">${esc(m.text) || '—'}</td><td class="clip" title="${esc(m.form)}">${esc(m.form) || '—'}</td>
    <td class="clip" title="${esc(m.field_label)}">${esc(m.field_label) || '—'}</td>
    <td><span class="type ${m.match_type === 'exact' ? 'strong' : ''}">${esc(m.match_type)}</span></td><td class="r">${(m.confidence * 100).toFixed(0)}%</td>
    <td><span class="chip ${m.status === 'approved' ? 'fill' : m.status === 're-pairing' ? 'dash' : ''}">${esc(m.status)}</span></td>
    <td><div class="seg sm" role="group" aria-label="Review ${esc(m.text)}"><button type="button" data-act="approved" aria-pressed="${m.status === 'approved'}">Approve</button><button type="button" data-act="re-pairing" aria-pressed="${m.status === 're-pairing'}">Re-pair</button></div></td></tr>`).join('')
    || '<tr><td colspan="7" class="note">No matches for this filter.</td></tr>'
  $('mnote').textContent = rows.length > ROW_CAP ? `Showing the first ${ROW_CAP} of ${rows.length} rows — narrow the filters to see the rest.` : `${rows.length} row${rows.length === 1 ? '' : 's'}.`
  if (!M.matches.some((m) => m.annotation_id === sel)) sel = null
  renderPreview()
}

function overlay(box, rect, page) {
  const img = box.querySelector('img')
  if (!img || !rect) return
  const put = () => {
    const ov = document.createElement('div'); ov.className = 'ov'
    const w = img.naturalWidth * 72 / DPI, h = img.naturalHeight * 72 / DPI
    ov.style.cssText = `left:${rect[0] / w * 100}%;top:${rect[1] / h * 100}%;width:${(rect[2] - rect[0]) / w * 100}%;height:${(rect[3] - rect[1]) / h * 100}%`
    ov.setAttribute('aria-hidden', 'true'); box.appendChild(ov)
  }
  img.complete ? put() : img.addEventListener('load', put, { once: true })
}
function showPage(box, doc, page, rect, ver = 0) {
  box.innerHTML = ''
  if (!page) { box.textContent = 'No page for this row.'; return }
  const img = new Image()
  img.alt = `${doc} page ${page}`
  img.src = `/api/page.png?doc=${doc}&page=${page}&dpi=${DPI}&v=${ver}`
  img.addEventListener('error', () => { box.textContent = 'Preview unavailable.' }, { once: true })
  box.appendChild(img)
  overlay(box, rect, page)
}
function renderPreview() {
  const m = M.matches.find((x) => x.annotation_id === sel)
  $('assign').hidden = !m
  if (!m) {
    $('cap-src').textContent = 'Source page'; $('cap-tgt').textContent = 'Target page'
    $('pv-src').textContent = $('pv-tgt').textContent = 'Select a row to preview.'
    return
  }
  $('cap-src').textContent = `Source page ${m.source_page}`
  $('cap-tgt').textContent = m.target_page ? `Target page ${m.target_page}` : 'Target page — unmatched'
  showPage($('pv-src'), 'source', m.source_page, m.source_rect)
  showPage($('pv-tgt'), 'target', m.target_page, m.target_page ? m.target_rect : null)
  pill($('a-go'), 'Assign field', 'check', { disabled: !!busy })
  fillFields()
}
function fillFields() {
  const q = $('a-filter').value.trim().toLowerCase()
  const opts = M.fields.filter((f) => !q || `${f.label} ${f.form} p${f.page}`.toLowerCase().includes(q)).slice(0, 300)
  $('a-field').innerHTML = opts.map((f) => `<option value="${esc(f.id)}">${esc(f.label)} · ${esc(f.form) || 'no form'} · p.${f.page}</option>`).join('') || '<option value="">No fields match</option>'
}
function renderOutput() {
  const n = S.pages.output
  $('out-prev').hidden = !(S.has_output && n)
  if ($('out-prev').hidden) return
  outPage = Math.min(Math.max(1, outPage), n)
  $('o-pos').textContent = `Page ${outPage} / ${n}`
  $('o-prev').disabled = outPage <= 1; $('o-next').disabled = outPage >= n
  showPage($('pv-out'), 'output', outPage, null, outVer)
}

// ---- events ----
const runPhase = (n, key) => () => act(key, async () => { busy = 'run' + n; render(); await post('/api/phase/' + n); if (n === 4) { outVer = Date.now(); outPage = 1 } })
$('run1').onclick = runPhase(1, 'extract')
$('run2').onclick = runPhase(2, 'extract')
$('run3').onclick = runPhase(3, 'match')
$('run4').onclick = runPhase(4, 'output')
$('profile').onchange = (e) => act('setup', async () => {
  if (S.phases['1'] !== 'pending' || S.phases['2'] !== 'pending' || S.phases['3'] !== 'pending') {
    if (!confirm('Changing the profile clears extraction, matching and output results. Continue?')) { render(); return }
  }
  await post('/api/profile', { name: e.target.value })
})
$('approve-exact').onclick = () => act('match', async () => { busy = 'x'; await post('/api/matches/approve_exact') })
$('f-status').onclick = (e) => { const b = e.target.closest('button'); if (b) { fStatus = b.dataset.s; render() } }
$('f-type').onchange = (e) => { fType = e.target.value; render() }
$('mbody').onclick = (e) => {
  const tr = e.target.closest('tr[data-id]'); if (!tr) return
  const id = tr.dataset.id, b = e.target.closest('button[data-act]')
  if (b) return act('match', async () => { sel = id; await post('/api/matches/status', { annotation_id: id, status: b.dataset.act }) })
  sel = id; render()
}
$('a-filter').oninput = fillFields
$('a-go').onclick = () => act('match', async () => {
  const fid = $('a-field').value
  if (!sel || !fid) throw new Error('Choose a target field first.')
  busy = 'x'; await post('/api/matches/assign', { annotation_id: sel, field_id: fid })
})
$('o-prev').innerHTML = ICON.prev; $('o-next').innerHTML = ICON.next
$('o-prev').onclick = () => { outPage--; renderOutput() }
$('o-next').onclick = () => { outPage++; renderOutput() }

for (const d of ['source', 'target']) {
  const input = $('file-' + d), zone = $('drop-' + d)
  const upload = (file) => act('setup', async () => {
    if (!file) return
    if (file.size > 100 * 1024 * 1024) throw new Error('File is larger than 100 MB.')
    $('name-' + d).dataset.n = file.name
    S = await api('/api/upload?doc=' + d, { method: 'POST', raw: file })
    M = { matches: [], fields: [] }; sel = null
  })
  input.onchange = () => upload(input.files[0])
  zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('over') })
  zone.addEventListener('dragleave', () => zone.classList.remove('over'))
  zone.addEventListener('drop', (e) => { e.preventDefault(); zone.classList.remove('over'); upload(e.dataTransfer.files[0]) })
}
addEventListener('resize', () => S && render())

loadAll().then(render).catch((e) => setErr('setup', e.message))
