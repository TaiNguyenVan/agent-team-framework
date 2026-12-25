// Agent Team dashboard. Plain JavaScript, no build step and no libraries.
// It polls GET /api/runs/{id} and redraws; parts that hold user state
// (an opened <details>, a scroll position, a typed answer) are redrawn
// only when their content changes.
let currentRunId = null;
let shownApprovals = null;
let shownFixLoop = null;
let shownReport = null;
let shownEvents = null;
let continueFrom = null;
let timer = null;
let lastRun = null;
let lastPendingCount = 0;
let autoResultShown = null;
let polledRunId = null;
const FINAL = ['completed','failed','cancelled','interrupted'];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const $ = id => document.getElementById(id);
const STATUS_LABEL = {
  idle:'chờ', skipped:'bỏ qua', running:'đang chạy', waiting_approval:'chờ duyệt', done:'xong', stopped:'dừng',
  queued:'đang xếp hàng', completed:'hoàn tất', failed:'lỗi', cancelled:'đã dừng', interrupted:'bị ngắt',
};
const statusLabel = s => STATUS_LABEL[s] || s || '';
const pill = s => `<span class="pill ${esc(s)}" title="${esc(s)}"><span class="dot ${esc(s)}"></span>${esc(statusLabel(s))}</span>`;

async function api(path, options={}) {
  const res = await fetch(path, {headers:{'Content-Type':'application/json'}, ...options});
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

// Theme (dark by default), kept in localStorage.
function applyTheme(theme){
  document.documentElement.dataset.theme = theme;
  $('themeBtn').textContent = theme === 'dark' ? 'Sáng' : 'Tối';
}
function toggleTheme(){
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  try { localStorage.setItem('agent-team-theme', next); } catch (e) {}
  applyTheme(next);
}

// Tabs on the right: approvals, timeline, events, result.
function showTab(name){
  document.querySelectorAll('.tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.tabpane').forEach(p => p.classList.toggle('active', p.dataset.pane === name));
  try { localStorage.setItem('agent-team-tab', name); } catch (e) {}
}

async function loadMeta(){
  const h = await api('/health');
  $('meta').innerHTML = [
    `<span class="chip">chế độ <b>${esc(h.provider_mode)}</b></span>`,
    `<span class="chip">model <b>${esc(h.model)}</b></span>`,
    `<span class="chip">lệnh <b>${h.sandbox==='docker'?'Docker sandbox':'trên máy'}</b></span>`,
    h.version ? `<span class="chip">v${esc(h.version)}</span>` : '',
  ].join('');
  const agents = await api('/api/agents');
  renderTree(agents.agents, {});
  workflows = (await api('/api/workflows')).workflows;
  $('workflow').innerHTML = workflows.map(w=>`<option value="${esc(w.id)}">${esc(w.name)}${w.custom?' (tự tạo)':''}</option>`).join('');
  onWorkflowChange();
  await loadRuns();
}
async function loadRuns(){
  const runs = (await api('/api/runs')).runs || [];
  $('runs').innerHTML = runs.length ? runs.slice(0,20).map(r=>`<button type="button" class="runitem ${r.id===currentRunId?'current':''}" onclick="openRun('${esc(r.id)}')" title="${esc(statusLabel(r.status))} · ${esc(r.task)}"><span class="dot ${esc(r.status)}"></span><span class="wf">${esc(r.workflow)}</span><span class="task">${esc(r.task)}</span></button>`).join('') : 'Chưa có run.';
}
async function openRun(id){
  currentRunId = id;
  await poll();
  await loadRuns();
}
function startPolling(){ clearInterval(timer); timer = setInterval(poll, 1200); }
let workflows = [];
function selectedWorkflow(){
  return workflows.find(w => w.id === $('workflow').value);
}
function onWorkflowChange(){
  const w = selectedWorkflow();
  if (!w) return;
  $('workflowInfo').textContent = `${w.description} (${w.agents.length} agents${w.read_only?', read-only':''}${w.fix_loop?', có vòng sửa lỗi':''}${w.custom?`, workflow tự tạo từ ${w.source}`:''})`;
  $('targetBox').style.display = w.requires_target ? '' : 'none';
  if (!currentRunId) renderTree(agentsCache, Object.fromEntries(allAgentIds().map(id => [id, w.agents.includes(id)?'idle':'skipped'])));
}
let agentsCache = [];
function allAgentIds(){ return agentsCache.flatMap(p => [p.id, ...p.subagents.map(s=>s.id)]); }
function agentName(id){
  for (const p of agentsCache) { if (p.id === id) return p.name; for (const s of p.subagents) if (s.id === id) return s.name; }
  return id;
}
const fmt = n => Number(n || 0).toLocaleString('en-US');
const compact = n => { n = Number(n || 0); return n >= 1e6 ? `${(n/1e6).toFixed(1)}M` : n >= 1e4 ? `${(n/1e3).toFixed(1)}k` : fmt(n); };
function tokensHtml(u, withTotal=false){
  if (!u || !u.model_calls) return '';
  const approx = u.estimated ? '~' : '';
  const total = withTotal ? `<b>${approx}${fmt(u.total_tokens)}</b> tokens · ` : '';
  return `<div class="tokens">${total}in ${approx}${fmt(u.input_tokens)} · out ${approx}${fmt(u.output_tokens)} · ${fmt(u.model_calls)} call${u.model_calls===1?'':'s'}${u.estimated?' <span class="est">(ước tính)</span>':''}</div>`;
}
const secs = n => `${Math.round(Number(n||0))} giây`;
function dur(ms){
  ms = Number(ms || 0);
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms/1000).toFixed(1)} giây`;
  const m = Math.floor(ms/60000), sec = Math.round((ms % 60000)/1000);
  return `${m} phút${sec?` ${sec} giây`:''}`;
}
function timingHtml(t, withTotal=false){
  if (!t || !(t.model_calls || t.tool_calls)) return '';
  const parts = [`model ${dur(t.model_ms)} (${fmt(t.model_calls)} lần)`];
  if (t.tool_calls) parts.push(`tool ${dur(t.tool_ms)} (${fmt(t.tool_calls)} lần)`);
  if (t.retry_wait_ms) parts.push(`chờ thử lại ${dur(t.retry_wait_ms)}`);
  if (t.approval_wait_ms) parts.push(`chờ duyệt ${dur(t.approval_wait_ms)}`);
  return `<div class="timing">${withTotal?'Thời gian làm việc ':''}<b>${dur(t.active_ms)}</b> · ${parts.join(' · ')}</div>`;
}
const rate = n => Number(n).toLocaleString('en-US', {maximumFractionDigits: 1});
function speedHtml(s, label=''){
  if (!s || s.tokens_per_second == null) return '';
  const approx = s.estimated ? '~' : '';
  const parts = [`<b>${approx}${rate(s.tokens_per_second)}</b> tokens/s`];
  if (s.first_token_ms != null) parts.push(`token đầu ${dur(s.first_token_ms)}`);
  if (s.generation_tokens_per_second != null) parts.push(`sinh ${approx}${rate(s.generation_tokens_per_second)} tokens/s`);
  return `<div class="speed">${label}${parts.join(' · ')}${s.estimated?' <span class="est">(ước tính)</span>':''}</div>`;
}
function speedByModelHtml(byModel){
  const entries = Object.entries(byModel || {}).filter(([, s]) => s.tokens_per_second != null);
  if (entries.length < 2) return '';
  return `<div class="speed">Tốc độ theo model: ${entries.map(([m, s]) => `${esc(m)} ${s.estimated?'~':''}${rate(s.tokens_per_second)} tokens/s`).join(' · ')}</div>`;
}
function slowestHtml(list){
  if (!list || !list.length) return '';
  return `<div class="timing">Chậm nhất:</div><ol class="slowest">${list.slice(0,5).map(c => `<li>${dur(c.duration_ms)} · ${esc(c.agent_id)} · ${c.kind==='model' ? `model lần ${Number(c.turn)+1}${c.attempts>1?` (${c.attempts} lần thử)`:''}` : `tool ${esc(c.tool)}${c.error?' (lỗi)':''}`}</li>`).join('')}</ol>`;
}
// Tokens per agent as horizontal bars, largest first.
function tokenBarsHtml(agents){
  const entries = Object.entries(agents || {}).filter(([, u]) => u && u.total_tokens).sort((a, b) => b[1].total_tokens - a[1].total_tokens);
  if (entries.length < 2) return '';
  const max = entries[0][1].total_tokens;
  return `<div class="bars"><div class="hint">Tokens theo agent</div>${entries.slice(0, 8).map(([id, u]) =>
    `<div class="barrow"><span class="name" title="${esc(agentName(id))}">${esc(agentName(id))}</span><span class="track"><i style="width:${Math.max(2, Math.round(u.total_tokens / max * 100))}%"></i></span><span class="num">${u.estimated?'~':''}${compact(u.total_tokens)}</span></div>`).join('')}</div>`;
}
function diffLinesHtml(text){
  return esc(text).split('\n').map(line => {
    const cls = line.startsWith('+++') || line.startsWith('---') ? 'meta' : line.startsWith('@@') ? 'hunk' : line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : line.startsWith('\\') ? 'meta' : '';
    return cls ? `<span class="${cls}">${line}</span>` : line;
  }).join('\n');
}
function approvalBody(a){
  const p = a.payload || {};
  const d = p.diff;
  if (a.action !== 'write_file' || !d) {
    return `<b>${esc(agentName(a.agent_id))}</b> → ${esc(a.action)}<pre>${esc(JSON.stringify(p,null,2))}</pre>`;
  }
  const content = String(p.content ?? '');
  const summary = d.unchanged ? 'nội dung giống hệt file hiện tại' : `${d.new_file?'file mới · ':''}<span class="green">+${fmt(d.added)}</span> <span class="red">−${fmt(d.removed)}</span> dòng`;
  const cut = d.truncated ? `\n<span class="orange">Diff dài nên chỉ hiện phần đầu; còn ${fmt(d.omitted_lines)} dòng diff. Toàn bộ nội dung mới ở bên dưới.</span>` : '';
  return `<b>${esc(agentName(a.agent_id))}</b> → write_file <b class="mono">${esc(p.path)}</b>\n${summary}${d.note?`\n<span class="orange">${esc(d.note)}</span>`:''}`
    + (d.text ? `<pre class="diff">${diffLinesHtml(d.text)}</pre>` : '\n')
    + cut
    + `<details><summary>Toàn bộ nội dung mới (${fmt(content.length)} ký tự)</summary><pre>${esc(content)}</pre></details>`;
}
function activityHtml(act, stuckAfter){
  if (!act) return '';
  let what;
  if (act.phase === 'model') {
    const how = act.streaming === true ? `đang nhận dữ liệu (${fmt(act.received_chars)} ký tự)` : act.streaming === false ? 'chờ câu trả lời (không streaming)' : 'đang gọi model';
    what = `${how}${act.attempt>1?` · lần thử ${act.attempt}`:''}`;
  } else if (act.phase === 'retry_wait') {
    what = `gọi model lỗi, chờ thử lại (lần ${act.attempt+1})`;
  } else if (act.phase === 'tool') {
    what = `đang chạy tool ${esc(act.tool)} (${secs(act.phase_seconds)})`;
  } else if (act.phase === 'approval') {
    what = `chờ duyệt ${esc(act.tool)}`;
  } else what = esc(act.phase);
  const last = act.phase === 'model' ? ` · tín hiệu cuối ${secs(act.seconds_since_activity)} trước` : '';
  if (act.stuck) return `<div class="activity stuck">CÓ THỂ BỊ TREO: không nhận được dữ liệu từ model ${secs(act.seconds_since_activity)} (ngưỡng ${secs(stuckAfter)})${act.streaming===false?'. Streaming đang tắt nên câu trả lời dài cũng trông như vậy.':''}</div>`;
  return `<div class="activity">${what}${last}</div>`;
}
function verdictHtml(id, fix){
  if (!fix) return '';
  const n = (fix.attempts || []).length;
  if (id === fix.fixer && n) return `<div class="verdict">lần sửa ${n}/${fix.max_attempts}</div>`;
  const v = (fix.verdicts || {})[id];
  if (!v || !v.verdict) return '';
  const when = v.fix_attempt ? ` · sau lần sửa ${v.fix_attempt}` : '';
  return `<div class="verdict ${esc(v.verdict)}">VERDICT: ${v.verdict === 'fail' ? 'FAIL' : 'PASS'}${when}</div>`;
}
function fixLoopHtml(fix){
  if (!fix) return '';
  const list = fix.attempts || [];
  if (!list.length && !fix.failed) return '';
  const head = fix.failed
    ? `<span class="red">${list.length ? `Vẫn không đạt sau ${list.length} lần sửa (giới hạn ${fix.max_attempts}).` : 'Không đạt; vòng sửa lỗi đang tắt (AGENT_MAX_FIX_ATTEMPTS=0).'}</span>`
    : `<span class="orange">Vòng sửa lỗi: ${list.length}/${fix.max_attempts} lần</span>`;
  const items = list.map(a => `<li>Lần ${a.attempt}: ${esc(a.failed_agent)} báo FAIL → ${esc(fix.fixer)} sửa lại<details><summary>Báo cáo lỗi</summary>${esc(a.report)}</details></li>`).join('');
  return `<div class="fixloop">${head}${items?`<ol>${items}</ol>`:''}</div>`;
}
let modelsCache = {};
function byModelHtml(byModel){
  const entries = Object.entries(byModel || {});
  if (entries.length < 2) return '';
  return `<div class="tokens">Theo model: ${entries.map(([m, u]) => `${esc(m)} ${u.estimated?'~':''}${fmt(u.total_tokens)}`).join(' · ')}</div>`;
}
function initials(name){
  const words = String(name || '?').replace(/[^\p{L}\p{N} ]/gu, ' ').split(/\s+/).filter(Boolean);
  return (words.length > 1 ? words[0][0] + words[1][0] : (words[0] || '?').slice(0, 2)).toUpperCase();
}
function agentHtml(a, statuses, sub=false, usage={}, activity={}, stuckAfter=0, times={}, fix=null, speeds={}){
  const st = statuses[a.id] || 'idle';
  const model = st !== 'skipped' && modelsCache[a.id] ? `<div class="model mono">${esc(modelsCache[a.id])}</div>` : '';
  return `<div class="agent ${sub?'sub':''} ${esc(st)}"><div class="agent-head"><span class="avatar">${esc(initials(a.name))}</span><span class="agent-name" title="${esc(a.name)}">${esc(a.name)}</span>${pill(st)}</div><div class="mission" title="${esc(a.mission)}">${esc(a.mission)}</div>${model}${verdictHtml(a.id, fix)}${activityHtml(activity[a.id], stuckAfter)}${tokensHtml(usage[a.id])}${speedHtml(speeds[a.id])}${timingHtml(times[a.id])}</div>`;
}
function renderTree(tree, statuses, usage={}, activity={}, stuckAfter=0, times={}, fix=null, speeds={}){
  agentsCache = tree;
  $('tree').innerHTML = tree.map(p => {
    const ids = [p.id, ...p.subagents.map(s => s.id)];
    const allSkipped = ids.every(id => statuses[id] === 'skipped');
    const subs = p.subagents.map(s=>agentHtml(s,statuses,true,usage,activity,stuckAfter,times,fix,speeds)).join('');
    return `<div class="team ${allSkipped?'skipped-team':''}">${agentHtml(p,statuses,false,usage,activity,stuckAfter,times,fix,speeds)}${subs?`<div class="subs">${subs}</div>`:''}</div>`;
  }).join('');
}
async function createRun(){
  const task = $('task').value;
  const w = selectedWorkflow();
  const body = {task, workflow: w ? w.id : undefined};
  if (w && w.requires_target) body.target = $('target').value;
  const prior = $('prior').value.trim();
  if (prior) body.prior = prior;
  if (continueFrom) body.continue_from = continueFrom;
  let run;
  try { run = await api('/api/runs', {method:'POST', body:JSON.stringify(body)}); }
  catch (err) { $('runInfo').innerHTML = `<span class="red">${esc(err.message)}</span>`; return; }
  currentRunId = run.id;
  $('prior').value = '';
  setContinue(null);
  showTab('timeline');
  await poll();
  await loadRuns();
}
// Start the next run from a finished run's result (continue_from).
function setContinue(runId, workflowId){
  continueFrom = runId;
  if (runId && workflowId) { $('workflow').value = workflowId; onWorkflowChange(); }
  $('continueBox').innerHTML = runId
    ? `Run mới sẽ chạy tiếp từ kết quả của run <b>${esc(runId)}</b>. Nhập yêu cầu tiếp theo rồi bấm Chạy. <button type="button" onclick="setContinue(null)">Bỏ</button>`
    : '';
  if (runId) $('task').focus();
}
let restoreWorkspace = false;
async function resumeRun(){
  if (!currentRunId) return;
  const body = JSON.stringify({restore_workspace: restoreWorkspace});
  restoreWorkspace = false;
  try { await api(`/api/runs/${currentRunId}/resume`, {method:'POST', body}); }
  catch (err) { $('resumeBox').innerHTML = `<span class="red">${esc(err.message)}</span>`; return; }
  await poll();
  await loadRuns();
}
async function cancelRun(){
  if (!currentRunId) return;
  await api(`/api/runs/${currentRunId}/cancel`, {method:'POST', body:'{}'});
  await poll();
}
async function decide(approvalId, decision){
  await api(`/api/runs/${currentRunId}/approve`, {method:'POST', body:JSON.stringify({approval_id:approvalId, decision})});
  await poll();
}
async function answerQuestion(approvalId){
  const box = $(`answer-${approvalId}`);
  const answer = box ? box.value.trim() : '';
  if (!answer) { box && box.focus(); return; }
  try { await api(`/api/runs/${currentRunId}/approve`, {method:'POST', body:JSON.stringify({approval_id:approvalId, decision:'approved', answer})}); }
  catch (err) { alert(err.message); return; }
  await poll();
}
function questionHtml(a){
  const p = a.payload || {};
  const opts = (p.options||[]).map(o => `<button type="button" onclick="document.getElementById('answer-${a.id}').value=this.dataset.v" data-v="${esc(o)}">${esc(o)}</button>`).join(' ');
  return `<div class="approval"><span class="tag">${esc(agentName(a.agent_id))} hỏi bạn</span>\n<b>${esc(p.question)}</b>${opts?`\n${opts}`:''}
    <textarea id="answer-${a.id}" placeholder="Câu trả lời của bạn"></textarea>
    <div class="actions"><button class="primary" type="button" onclick="answerQuestion('${a.id}')">Trả lời</button>
    <button type="button" onclick="decide('${a.id}','rejected')">Bỏ qua</button></div><span class="hint">Bỏ qua thì agent tự ghi giả định rồi làm tiếp.</span></div>`;
}
function approvalHtml(a){
  return `<div class="approval"><span class="tag">Cần duyệt</span>\n${a.payload&&a.payload.resume_note?`<span class="red">${esc(a.payload.resume_note)}</span>\n`:''}${approvalBody(a)}
    <div class="actions"><button class="primary" type="button" onclick="decide('${a.id}','approved')">Duyệt</button>
    <button class="danger" type="button" onclick="decide('${a.id}','rejected')">Từ chối</button></div></div>`;
}

// Events: grouped by kind, filtered by agent, text and errors.
function eventKind(type){
  if (/ERROR|FAILED|TIMEOUT|INTERRUPTED|DISCARDED|UNAVAILABLE/.test(type)) return 'error';
  if (type.startsWith('RUN_')) return 'run';
  if (type.startsWith('AGENT_')) return 'agent';
  if (type.startsWith('TOOL_')) return 'tool';
  if (type.startsWith('APPROVAL_')) return 'approval';
  if (type.startsWith('MODEL_')) return 'model';
  return '';
}
function clock(iso){
  const d = new Date(iso);
  return isNaN(d) ? esc(iso) : d.toLocaleTimeString('vi-VN', {hour12:false});
}
function eventHtml(e){
  const data = e.data || {};
  const out = data.output ? `<details><summary>Output (${fmt(String(data.output).length)} ký tự)</summary><pre>${esc(data.output)}</pre></details>` : '';
  return `<div class="event"><div class="event-head"><span class="time" title="${esc(e.created_at)}">${clock(e.created_at)}</span><span class="etype ${eventKind(e.type)}">${esc(e.type)}</span>${e.agent_id?`<span class="who">${esc(agentName(e.agent_id))}</span>`:''}</div><div class="msg">${esc(e.message)}</div>${data.usage?tokensHtml(data.usage, true):''}${data.speed?speedHtml(data.speed):''}${out}</div>`;
}
function renderEvents(force=false){
  const run = lastRun;
  if (!run) return;
  const events = run.events || [];
  const agentSel = $('eventAgent');
  const ids = [...new Set(events.map(e => e.agent_id).filter(Boolean))];
  const optKey = ids.join(',');
  if (agentSel.dataset.key !== optKey) {
    const keep = agentSel.value;
    agentSel.innerHTML = `<option value="">Mọi agent</option>` + ids.map(id => `<option value="${esc(id)}">${esc(agentName(id))}</option>`).join('');
    agentSel.value = ids.includes(keep) ? keep : '';
    agentSel.dataset.key = optKey;
  }
  const who = agentSel.value, text = $('eventSearch').value.trim().toLowerCase(), errorsOnly = $('eventErrors').checked;
  const key = `${run.id}:${events.length}:${who}:${text}:${errorsOnly}`;
  if (!force && key === shownEvents) return;
  shownEvents = key;
  const list = events.filter(e => (!who || e.agent_id === who)
    && (!errorsOnly || eventKind(e.type) === 'error')
    && (!text || `${e.type} ${e.message} ${e.agent_id||''}`.toLowerCase().includes(text)));
  // Newest first, so the latest event is at the top without scrolling.
  $('events').innerHTML = list.length ? list.slice().reverse().map(eventHtml).join('') : '<div class="empty-state">Không có sự kiện nào khớp.</div>';
}

// Timeline: one row per agent, a bar from AGENT_STARTED to AGENT_FINISHED
// (several bars when a fix loop reruns it), hatched while waiting for you.
function timelineData(events, active){
  const rows = new Map();
  let t0 = null, tLast = null;
  const row = id => { if (!rows.has(id)) rows.set(id, {id, segs:[], waits:[], open:null, openWait:null}); return rows.get(id); };
  for (const e of events) {
    const t = Date.parse(e.created_at);
    if (isNaN(t)) continue;
    if (t0 === null) t0 = t;
    tLast = t;
    if (!e.agent_id) {
      if (/^RUN_(ERROR|CANCELLED|INTERRUPTED|FINISHED)$/.test(e.type)) {
        for (const r of rows.values()) {
          if (r.open) { r.segs.push({...r.open, end:t}); r.open = null; }
          if (r.openWait !== null) { r.waits.push({start:r.openWait, end:t}); r.openWait = null; }
        }
      }
      continue;
    }
    const r = row(e.agent_id);
    if (e.type === 'AGENT_STARTED') {
      if (r.open) r.segs.push({...r.open, end:t});
      r.open = {start:t, fix:/fix attempt/i.test(e.message || '')};
    } else if (e.type === 'AGENT_FINISHED') {
      if (r.open) { r.segs.push({...r.open, end:t}); r.open = null; }
    } else if (e.type === 'APPROVAL_REQUESTED') {
      r.openWait = t;
    } else if ((e.type === 'APPROVAL_DECIDED' || e.type === 'APPROVAL_TIMEOUT') && r.openWait !== null) {
      r.waits.push({start:r.openWait, end:t}); r.openWait = null;
    }
  }
  if (t0 === null) return null;
  const end = active ? Math.max(Date.now(), tLast) : tLast;
  for (const r of rows.values()) {
    if (r.open) { r.segs.push({...r.open, end, running:active}); r.open = null; }
    if (r.openWait !== null) { r.waits.push({start:r.openWait, end}); r.openWait = null; }
  }
  return {t0, end, rows:[...rows.values()].filter(r => r.segs.length)};
}
function timelineHtml(run){
  const tl = timelineData(run.events || [], !FINAL.includes(run.status));
  if (!tl || !tl.rows.length) return '<div class="empty-state">Chưa có agent nào bắt đầu.</div>';
  const span = Math.max(1, tl.end - tl.t0);
  const pos = (a, b) => `left:${((a - tl.t0) / span * 100).toFixed(2)}%;width:${Math.max(0.4, (b - a) / span * 100).toFixed(2)}%`;
  const rows = tl.rows.map(r => `<div class="tl-row"><span class="tl-name" title="${esc(agentName(r.id))}">${esc(agentName(r.id))}</span><div class="tl-track">${
    r.segs.map(s => `<span class="tl-seg ${s.running?'running':''} ${s.fix?'fix':''}" style="${pos(s.start, s.end)}" title="${esc(agentName(r.id))}: ${dur(s.end - s.start)}${s.fix?' (lần sửa)':''}"></span>`).join('')
  }${r.waits.map(w => `<span class="tl-wait" style="${pos(w.start, w.end)}" title="Chờ duyệt ${dur(w.end - w.start)}"></span>`).join('')}</div></div>`).join('');
  return `<div class="tl"><div class="tl-axis"><span>0</span><span>${dur(span/2)}</span><span>${dur(span)}</span></div>${rows}
    <div class="tl-legend"><span><i style="background:var(--blue)"></i>đã chạy</span><span><i style="background:var(--green)"></i>đang chạy</span><span><i style="background:var(--accent2)"></i>lần sửa lỗi</span><span><i style="background:var(--orange)"></i>chờ bạn duyệt</span></div></div>`;
}

function renderKpis(run, usage, speeds, times, pendingCount){
  $('kpis').classList.remove('empty');
  const w = workflows.find(x => x.id === run.workflow);
  const ids = w ? w.agents : Object.keys(run.agent_status || {}).filter(id => run.agent_status[id] !== 'skipped');
  const done = ids.filter(id => (run.agent_status || {})[id] === 'done').length;
  $('kpiStatus').innerHTML = pill(run.status);
  $('kpiProgress').textContent = `${done}/${ids.length} bước`;
  $('kpiBar').style.width = `${ids.length ? Math.round(done / ids.length * 100) : 0}%`;
  const total = usage.total;
  $('kpiTokens').textContent = total && total.model_calls ? `${total.estimated?'~':''}${compact(total.total_tokens)}` : '–';
  const sp = speeds.total;
  $('kpiSpeed').textContent = sp && sp.tokens_per_second != null ? `${sp.estimated?'~':''}${rate(sp.tokens_per_second)} tok/s` : '–';
  const tt = times.total;
  $('kpiTime').textContent = tt && (tt.model_calls || tt.tool_calls) ? dur(tt.active_ms) : '–';
  $('kpiPending').textContent = pendingCount ? `${pendingCount} việc` : 'Không';
  $('kpiPending').parentElement.classList.toggle('alert', pendingCount > 0);
  const badge = $('pendingBadge');
  badge.textContent = pendingCount; badge.hidden = !pendingCount;
  document.title = pendingCount ? `(${pendingCount}) Cần duyệt · Agent Team` : 'Agent Team';
}

async function poll(){
  if (!currentRunId) return;
  const run = await api(`/api/runs/${currentRunId}`);
  lastRun = run;
  if (run.id !== polledRunId) { polledRunId = run.id; lastPendingCount = 0; }
  const usage = run.token_usage || {agents:{}, total:null};
  modelsCache = run.models || {};
  const times = run.timing || {agents:{}, total:null, slowest:[]};
  const speeds = run.token_speed || {agents:{}, by_model:{}, total:null};
  const pending = (run.approvals||[]).filter(a=>a.status==='pending');
  const activity = run.activity || {};
  // The tree first: it sets agentsCache, which agentName() reads below.
  renderTree(run.agents, run.agent_status || {}, usage.agents || {}, activity, run.stuck_after_seconds, times.agents || {}, run.fix_loop, speeds.agents || {});
  renderKpis(run, usage, speeds, times, pending.length);
  const stuck = Object.entries(activity).filter(([,a])=>a.stuck).map(([id])=>id);
  const notes = run.parent_run_id ? `<div class="hint">Chạy tiếp từ run ${esc(run.parent_run_id)}</div>` : run.prior ? `<div class="hint">Có phân tích/kế hoạch có sẵn</div>` : '';
  $('runInfo').innerHTML = `<div class="runhead">${pill(run.status)}<span class="runid mono">${esc(run.id)}</span></div>`
    + `<div class="runtask">${esc(run.task)}</div>`
    + `<dl class="kv"><dt>Workflow</dt><dd class="purple">${esc(run.workflow)}</dd>${run.target?`<dt>Target</dt><dd class="mono">${esc(run.target)}</dd>`:''}</dl>${notes}`
    + tokensHtml(usage.total, true) + byModelHtml(usage.by_model) + speedHtml(speeds.total, 'Tốc độ ') + speedByModelHtml(speeds.by_model) + timingHtml(times.total, true) + slowestHtml(times.slowest)
    + tokenBarsHtml(usage.agents)
    + (run.error?`<div class="red" style="margin-top:8px">${esc(run.error)}</div>`:'')
    + (stuck.length?`<div class="red" style="margin-top:6px">Có thể bị treo: ${esc(stuck.map(agentName).join(', '))}</div>`:'');
  // Redrawn only when it changes, so an opened failure report stays open.
  const fix = run.fix_loop;
  const fixKey = currentRunId + ':' + (fix ? `${(fix.attempts||[]).length}:${fix.failed}` : '');
  if (fixKey !== shownFixLoop) { shownFixLoop = fixKey; $('fixLoop').innerHTML = fixLoopHtml(fix); }
  // The run's result (e.g. the analysis or brainstorming report), redrawn
  // only when it changes so a selection or the scroll position stays.
  const reportKey = currentRunId + ':' + (run.result || '');
  if (reportKey !== shownReport) {
    shownReport = reportKey;
    $('report').className = run.result ? '' : 'empty-state';
    $('report').innerHTML = run.result
      ? `<div class="report-actions"><a class="ghost" href="/api/runs/${encodeURIComponent(run.id)}/report" download="${esc(run.workflow)}-${esc(run.id)}.md">Tải báo cáo (.md)</a><button type="button" onclick="setContinue('${esc(run.id)}','${esc(run.workflow)}')">Chạy tiếp từ kết quả này</button></div><div class="report">${esc(run.result)}</div>`
      : 'Kết quả hiện khi run xong.';
  }
  const done = (run.checkpoints||[]).length;
  const counts = (run.journal && run.journal.counts) || {};
  const saved = counts.model_result
    ? `<br><span class="hint">Bước ${esc(run.resume_from)} chạy tiếp từ chỗ dừng: ${counts.model_result} lần gọi model và ${counts.tool_result||0} kết quả tool đã lưu được dùng lại.</span>`
    : '';
  const point = run.restore_point;
  const restore = point
    ? `<br><label class="check"><input type="checkbox" ${restoreWorkspace?'checked':''} onchange="restoreWorkspace=this.checked"> Khôi phục workspace về snapshot ${point.step_index < 0 ? 'trước khi run bắt đầu' : 'sau bước ' + esc(point.agent_id)} rồi chạy lại bước ${esc(run.resume_from)} từ đầu</label><span class="hint">Trạng thái hiện tại được snapshot trước, nên không mất gì.</span>`
    : '';
  $('resumeBox').innerHTML = run.resumable
    ? `<div style="margin-top:10px"><button class="primary" type="button" onclick="resumeRun()">Resume từ ${esc(run.resume_from)}</button><br><span class="hint">${done} bước đã xong sẽ được giữ lại, không chạy lại.</span>${saved}${restore}</div>`
    : '';
  // Redraw approval cards only when they change, so an opened "full content"
  // section, the diff's scroll position and a typed answer stay while the page polls.
  const approvalKey = currentRunId + ':' + pending.map(a=>a.id).join(',');
  if (approvalKey !== shownApprovals) {
    shownApprovals = approvalKey;
    $('approvals').innerHTML = pending.map(a => a.action === 'ask_user' ? questionHtml(a) : approvalHtml(a)).join('');
    $('noApprovals').hidden = pending.length > 0;
  }
  // Something new waits for you: open that tab.
  if (pending.length > lastPendingCount) showTab('approvals');
  lastPendingCount = pending.length;
  $('timeline').className = '';
  $('timeline').innerHTML = timelineHtml(run);
  renderEvents();
  if (FINAL.includes(run.status)) {
    if (run.result && autoResultShown !== run.id && !pending.length) { autoResultShown = run.id; showTab('result'); }
    if (timer) { clearInterval(timer); timer = null; loadRuns(); }
  }
  else if (!timer) startPolling();
}

applyTheme(document.documentElement.dataset.theme || 'dark');
let savedTab = 'timeline';
try { savedTab = localStorage.getItem('agent-team-tab') || 'timeline'; } catch (e) {}
showTab(savedTab);
loadMeta().catch(err => { $('meta').innerHTML = `<span class="chip red">${esc(err.message)}</span>`; });
