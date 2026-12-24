DASHBOARD_HTML = r'''<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Agile Agent Team</title>
  <style>
    :root { color-scheme: dark; --bg:#070a0d; --panel:#0b1016; --border:#2b3744; --text:#d7e0ea; --muted:#7d8a99; --green:#62e6a8; --orange:#ff9e64; --purple:#b7a6ff; --red:#ff7b72; }
    * { box-sizing: border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:13px; }
    header { display:flex; gap:16px; align-items:center; padding:10px 14px; border-bottom:1px solid var(--border); background:#0a0e12; }
    header b { letter-spacing:.04em; } .muted{color:var(--muted)} .green{color:var(--green)} .orange{color:var(--orange)} .purple{color:var(--purple)}
    main { display:grid; grid-template-columns:300px minmax(0,1fr) 420px; gap:12px; padding:12px; height:calc(100vh - 45px); }
    section { border:1px solid var(--border); background:var(--panel); padding:12px; overflow:auto; }
    h2 { font-size:11px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted); margin:0 0 10px; }
    textarea { width:100%; min-height:110px; background:#070a0d; color:var(--text); border:1px dashed #465362; padding:10px; font:inherit; resize:vertical; }
    button { background:#0d1218; color:var(--text); border:1px solid #33404d; border-radius:5px; padding:7px 10px; font:inherit; cursor:pointer; }
    button:hover { border-color:var(--green); } button.primary { color:var(--green); border-color:var(--green); }
    .agent { border:1px dashed #465362; padding:8px; margin:0 0 8px; }
    .sub { margin-left:22px; border-style:dotted; }
    .status { float:right; color:var(--muted); } .running{color:var(--green)} .waiting_approval{color:var(--orange)} .done{color:#8fb8dd} .stopped{color:var(--red)}
    .agent.skipped { opacity:.35; } .status.skipped{color:var(--muted); font-style:italic}
    select, input { width:100%; background:#070a0d; color:var(--text); border:1px dashed #465362; padding:7px; font:inherit; margin:0 0 8px; }
    label { display:block; color:var(--muted); font-size:11px; margin:0 0 4px; }
    .event { border-bottom:1px solid #1d2731; padding:7px 0; white-space:pre-wrap; word-break:break-word; }
    .tokens { color:var(--purple); font-size:12px; margin-top:4px; }
    .model { font-size:12px; margin-top:2px; }
    .tokens .est { color:var(--muted); font-style:italic; }
    .activity { color:var(--muted); font-size:12px; margin-top:4px; }
    .activity.stuck { color:var(--red); font-weight:bold; }
    .runs { max-height:160px; overflow:auto; margin:0 0 10px; }
    .runrow { display:flex; gap:4px; margin:0 0 4px; }
    .runitem { display:block; flex:1; min-width:0; text-align:left; margin:0; padding:5px 7px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .rundel { margin:0; padding:5px 8px; color:var(--muted); }
    .rundel:hover { color:var(--red); border-color:var(--red); }
    .runitem.current { border-color:var(--green); }
    .failed,.interrupted{color:var(--red)} .cancelled{color:var(--muted)} .completed{color:#8fb8dd}
    .approval { border:1px dashed var(--orange); padding:10px; margin:10px 0; white-space:pre-wrap; word-break:break-word; }
    .approval pre { margin:6px 0; padding:6px; background:#070a0d; border:1px solid #1d2731; white-space:pre-wrap; word-break:break-word; max-height:420px; overflow:auto; }
    /* Pending approvals stay in reach wherever the page is scrolled. */
    .dock { position:fixed; right:16px; bottom:16px; z-index:20; width:min(460px, calc(100vw - 32px)); max-height:45vh; overflow:auto; background:#140f0a; border:1px solid var(--orange); border-radius:6px; padding:10px; box-shadow:0 8px 28px rgba(0,0,0,.65); }
    .dock[hidden], .modal[hidden] { display:none; }
    .dockitem { display:flex; gap:6px; align-items:center; margin:8px 0 0; }
    .dockitem .what { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .dockitem button { padding:5px 8px; }
    /* Large view of one approval, for long diffs. */
    .modal { position:fixed; inset:0; z-index:30; background:rgba(0,0,0,.72); display:flex; align-items:center; justify-content:center; }
    .modalbox { width:96vw; height:92vh; display:flex; flex-direction:column; background:var(--panel); border:1px solid var(--orange); border-radius:6px; }
    .modalhead, .modalfoot { display:flex; gap:8px; align-items:center; padding:10px 12px; }
    .modalhead { border-bottom:1px solid var(--border); } .modalfoot { border-top:1px solid var(--border); }
    .approval.modalbody { outline:none; flex:1; overflow:auto; margin:0; border:none; padding:12px; font-size:13px; }
    .approval.modalbody pre { max-height:none; }
    .modalbody.nowrap pre { white-space:pre; word-break:normal; overflow-x:auto; }
    .diff .add { color:var(--green); } .diff .del { color:var(--red); } .diff .hunk { color:var(--purple); } .diff .meta { color:var(--muted); }
    .timing { color:#8fb8dd; font-size:12px; margin-top:4px; }
    .speed { color:#d6b36a; font-size:12px; margin-top:4px; }
    .speed .est { color:var(--muted); font-style:italic; }
    .slowest { margin:4px 0 0; padding-left:16px; color:#8fb8dd; font-size:12px; }
    .verdict { font-size:12px; margin-top:4px; } .verdict.pass{color:var(--green)} .verdict.fail{color:var(--red); font-weight:bold}
    .fixloop { border:1px dashed var(--orange); padding:8px; margin:8px 0; }
    .report { border:1px solid var(--green); padding:8px; margin:0 0 12px; white-space:pre-wrap; word-break:break-word; max-height:60vh; overflow:auto; }
    .fixloop ol { margin:4px 0 0; padding-left:18px; } .fixloop li { margin:0 0 4px; white-space:pre-wrap; word-break:break-word; }
    @media (max-width:1100px){ main{grid-template-columns:260px minmax(0,1fr);} #right{grid-column:1/-1;} }
  </style>
</head>
<body>
<header>
  <b>AGILE AGENT TEAM</b>
  <span class="purple">PO</span><span>ARCHITECT</span><span class="green">DEVELOPER</span><span>TESTER</span><span class="orange">QA</span>
  <span id="meta" class="muted" style="margin-left:auto"></span>
</header>
<main>
  <section>
    <h2>New run</h2>
    <label for="workflow">Workflow</label>
    <select id="workflow" onchange="onWorkflowChange()"></select>
    <div id="workflowInfo" class="muted" style="margin:0 0 8px"></div>
    <div id="targetBox" style="display:none">
      <label for="target">Git target (ref hoặc range)</label>
      <input id="target" placeholder="main...dev" value="main...dev" />
    </div>
    <textarea id="task" placeholder="Nhập yêu cầu công việc...">Tạo một tính năng nhỏ và kiểm chứng bằng test.</textarea>
    <details id="priorBox"><summary>Phân tích hoặc kế hoạch có sẵn (không bắt buộc)</summary>
      <textarea id="prior" placeholder="Dán phân tích, kế hoạch hoặc ghi chú bạn đã có. Agent kiểm chứng từng nhận định rồi làm tiếp."></textarea>
    </details>
    <div id="continueBox" class="muted"></div>
    <p><button class="primary" onclick="createRun()">Run agent team</button>
    <button onclick="cancelRun()">Cancel</button></p>
    <h2>Runs gần đây</h2>
    <div id="runs" class="runs muted">Chưa có run.</div>
    <h2>Run</h2>
    <div id="runInfo" class="muted">Chưa có run.</div>
    <div id="fixLoop"></div>
    <div id="resumeBox"></div>
    <div id="approvals"></div>
  </section>
  <section>
    <h2>Agent tree</h2>
    <div id="tree"></div>
  </section>
  <section id="right">
    <div id="report"></div>
    <h2>Events / output</h2>
    <div id="events" class="muted">Events sẽ hiện tại đây.</div>
  </section>
</main>
<div id="dock" class="dock" hidden></div>
<div id="modal" class="modal" hidden onclick="if(event.target===this)closeApproval()">
  <div class="modalbox" role="dialog" aria-modal="true" aria-labelledby="modalTitle">
    <div class="modalhead"><b id="modalTitle" class="orange" style="flex:1">approval required</b>
      <label style="margin:0;display:flex;gap:4px;align-items:center"><input type="checkbox" id="modalWrap" style="width:auto;margin:0" checked onchange="document.getElementById('modalBody').classList.toggle('nowrap', !this.checked)"> Xuống dòng</label>
      <button onclick="closeApproval()" title="Đóng (Esc)">✕</button></div>
    <div id="modalBody" class="approval modalbody" tabindex="-1"></div>
    <div class="modalfoot"><button class="primary" id="modalApprove">Approve</button>
      <button id="modalReject">Reject</button><span class="muted" style="margin-left:auto">Esc để đóng</span></div>
  </div>
</div>
<script>
let currentRunId = null;
let shownApprovals = null;
let shownFixLoop = null;
let shownReport = null;
let continueFrom = null;
let pendingApprovals = [];
let openApprovalId = null;
let timer = null;
const FINAL = ['completed','failed','cancelled','interrupted'];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(path, options={}) {
  const res = await fetch(path, {headers:{'Content-Type':'application/json'}, ...options});
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
async function loadMeta(){
  const h = await api('/health');
  document.getElementById('meta').textContent = `${h.provider_mode} · ${h.model} · lệnh: ${h.sandbox==='docker'?'Docker sandbox':'trên máy'}`;
  const agents = await api('/api/agents');
  renderTree(agents.agents, {});
  workflows = (await api('/api/workflows')).workflows;
  document.getElementById('workflow').innerHTML = workflows.map(w=>`<option value="${esc(w.id)}">${esc(w.name)}${w.custom?' (tự tạo)':''}</option>`).join('');
  onWorkflowChange();
  await loadRuns();
}
async function loadRuns(){
  const runs = (await api('/api/runs')).runs || [];
  document.getElementById('runs').innerHTML = runs.length ? runs.slice(0,20).map(r=>`<div class="runrow"><button class="runitem ${r.id===currentRunId?'current':''}" onclick="openRun('${esc(r.id)}')" title="${esc(r.task)}"><span class="${esc(r.status)}">${esc(r.status)}</span> · ${esc(r.workflow)} · ${esc(r.task)}</button>${FINAL.includes(r.status)?`<button class="rundel" onclick="deleteRun('${esc(r.id)}')" title="Xóa run này">✕</button>`:''}</div>`).join('') : 'Chưa có run.';
}
async function deleteRun(id){
  if (!confirm(`Xóa run ${id}? Events, approvals, checkpoints và snapshot của run sẽ bị xóa hẳn. File trong workspace không bị đổi.`)) return;
  try { await api(`/api/runs/${id}/delete`, {method:'POST', body:'{}'}); }
  catch (err) { alert(err.message); return; }
  if (id === currentRunId) {
    currentRunId = null; shownApprovals = null; shownFixLoop = null; shownReport = null;
    clearInterval(timer); timer = null;
    document.getElementById('runInfo').textContent = 'Chưa có run.';
    for (const box of ['fixLoop','resumeBox','approvals','report']) document.getElementById(box).innerHTML = '';
    pendingApprovals = []; renderDock(); closeApproval();
    document.getElementById('events').textContent = 'Events sẽ hiện tại đây.';
    renderTree((await api('/api/agents')).agents, {});
  }
  if (continueFrom === id) setContinue(null);
  await loadRuns();
}
async function openRun(id){
  currentRunId = id;
  await poll();
  await loadRuns();
}
function startPolling(){ clearInterval(timer); timer = setInterval(poll, 1200); }
let workflows = [];
function selectedWorkflow(){
  return workflows.find(w => w.id === document.getElementById('workflow').value);
}
function onWorkflowChange(){
  const w = selectedWorkflow();
  if (!w) return;
  document.getElementById('workflowInfo').textContent = `${w.description} (${w.agents.length} agents${w.read_only?', read-only':''}${w.fix_loop?', có vòng sửa lỗi':''}${w.custom?`, workflow tự tạo từ ${w.source}`:''})`;
  document.getElementById('targetBox').style.display = w.requires_target ? '' : 'none';
  if (!currentRunId) renderTree(agentsCache, Object.fromEntries(allAgentIds().map(id => [id, w.agents.includes(id)?'idle':'skipped'])));
}
let agentsCache = [];
function allAgentIds(){ return agentsCache.flatMap(p => [p.id, ...p.subagents.map(s=>s.id)]); }
const fmt = n => Number(n || 0).toLocaleString('en-US');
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
    return `${esc(a.agent_id)} → ${esc(a.action)}\n${esc(JSON.stringify(p,null,2))}`;
  }
  const content = String(p.content ?? '');
  const summary = d.unchanged ? 'nội dung giống hệt file hiện tại' : `${d.new_file?'file mới · ':''}<span class="green">+${fmt(d.added)}</span> <span style="color:var(--red)">−${fmt(d.removed)}</span> dòng`;
  const cut = d.truncated ? `\n<span class="orange">Diff dài nên chỉ hiện phần đầu; còn ${fmt(d.omitted_lines)} dòng diff. Toàn bộ nội dung mới ở bên dưới.</span>` : '';
  return `${esc(a.agent_id)} → write_file <b>${esc(p.path)}</b>\n${summary}${d.note?`\n<span class="orange">${esc(d.note)}</span>`:''}`
    + (d.text ? `<pre class="diff">${diffLinesHtml(d.text)}</pre>` : '\n')
    + cut
    + `<details><summary>Toàn bộ nội dung mới (${fmt(content.length)} ký tự)</summary><pre>${esc(content)}</pre></details>`;
}
function approvalLabel(a){
  const p = a.payload || {};
  if (a.action === 'ask_user') return `${esc(a.agent_id)} hỏi: ${esc(p.question)}`;
  if (a.action === 'write_file') {
    const d = p.diff || {};
    const counts = d.unchanged ? ' · không đổi' : (d.added != null ? ` <span class="green">+${fmt(d.added)}</span> <span style="color:var(--red)">−${fmt(d.removed)}</span>` : '');
    return `${esc(a.agent_id)} → write_file <b>${esc(p.path)}</b>${counts}`;
  }
  if (a.action === 'run_command') return `${esc(a.agent_id)} → run_command <b>${esc(p.command)}</b>`;
  if (p.mcp_server) return `${esc(a.agent_id)} → ${esc(p.mcp_server)}/${esc(p.mcp_tool)}`;
  return `${esc(a.agent_id)} → ${esc(a.action)}`;
}
function renderDock(){
  const dock = document.getElementById('dock');
  dock.hidden = !pendingApprovals.length;
  dock.innerHTML = `<b class="orange">${pendingApprovals.length} việc chờ bạn duyệt</b>` + pendingApprovals.map(a => a.action === 'ask_user'
    ? `<div class="dockitem"><span class="what" title="${esc((a.payload||{}).question)}">${approvalLabel(a)}</span><button class="primary" onclick="showQuestion('${a.id}')">Trả lời</button></div>`
    : `<div class="dockitem"><span class="what">${approvalLabel(a)}</span><button onclick="openApproval('${a.id}')" title="Xem lớn">⤢ Xem</button><button class="primary" onclick="decide('${a.id}','approved')">Approve</button><button onclick="decide('${a.id}','rejected')">Reject</button></div>`).join('');
}
function showQuestion(id){
  const box = document.getElementById(`answer-${id}`);
  if (box) { box.scrollIntoView({behavior:'smooth', block:'center'}); box.focus({preventScroll:true}); }
}
function openApproval(id){
  const a = pendingApprovals.find(x => x.id === id);
  if (!a) return;
  openApprovalId = id;
  document.getElementById('modalTitle').innerHTML = `approval required · ${approvalLabel(a)}`;
  const note = a.payload && a.payload.resume_note ? `<span style="color:var(--red)">${esc(a.payload.resume_note)}</span>\n` : '';
  document.getElementById('modalBody').innerHTML = note + approvalBody(a);
  document.getElementById('modalBody').classList.toggle('nowrap', !document.getElementById('modalWrap').checked);
  document.getElementById('modalApprove').onclick = () => decide(id, 'approved');
  document.getElementById('modalReject').onclick = () => decide(id, 'rejected');
  document.getElementById('modal').hidden = false;
  document.getElementById('modalBody').scrollTop = 0;
  // Focus the content, not Approve, so Enter or Space cannot approve by accident.
  document.getElementById('modalBody').focus();
}
function closeApproval(){
  openApprovalId = null;
  document.getElementById('modal').hidden = true;
}
document.addEventListener('keydown', e => { if (e.key === 'Escape' && openApprovalId) closeApproval(); });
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
    ? `<span style="color:var(--red)">${list.length ? `Vẫn không đạt sau ${list.length} lần sửa (giới hạn ${fix.max_attempts}).` : 'Không đạt; vòng sửa lỗi đang tắt (AGENT_MAX_FIX_ATTEMPTS=0).'}</span>`
    : `<span class="orange">Vòng sửa lỗi: ${list.length}/${fix.max_attempts} lần</span>`;
  const items = list.map(a => `<li>Lần ${a.attempt}: ${esc(a.failed_agent)} báo FAIL → ${esc(fix.fixer)} sửa lại<details><summary class="muted">Báo cáo lỗi</summary>${esc(a.report)}</details></li>`).join('');
  return `<div class="fixloop">${head}${items?`<ol>${items}</ol>`:''}</div>`;
}
let modelsCache = {};
function byModelHtml(byModel){
  const entries = Object.entries(byModel || {});
  if (entries.length < 2) return '';
  return `<div class="tokens">Theo model: ${entries.map(([m, u]) => `${esc(m)} ${u.estimated?'~':''}${fmt(u.total_tokens)}`).join(' · ')}</div>`;
}
function agentHtml(a, statuses, sub=false, usage={}, activity={}, stuckAfter=0, times={}, fix=null, speeds={}){
  const st = statuses[a.id] || 'idle';
  const model = st !== 'skipped' && modelsCache[a.id] ? `<div class="muted model">${esc(modelsCache[a.id])}</div>` : '';
  return `<div class="agent ${sub?'sub':''} ${st==='skipped'?'skipped':''}"><b>${esc(a.name)}</b><span class="status ${esc(st)}">${esc(st)}</span><div class="muted">${esc(a.mission)}</div>${model}${verdictHtml(a.id, fix)}${activityHtml(activity[a.id], stuckAfter)}${tokensHtml(usage[a.id])}${speedHtml(speeds[a.id])}${timingHtml(times[a.id])}</div>`;
}
function renderTree(tree, statuses, usage={}, activity={}, stuckAfter=0, times={}, fix=null, speeds={}){
  agentsCache = tree;
  document.getElementById('tree').innerHTML = tree.map(p => agentHtml(p,statuses,false,usage,activity,stuckAfter,times,fix,speeds) + p.subagents.map(s=>agentHtml(s,statuses,true,usage,activity,stuckAfter,times,fix,speeds)).join('')).join('');
}
async function createRun(){
  const task = document.getElementById('task').value;
  const w = selectedWorkflow();
  const body = {task, workflow: w ? w.id : undefined};
  if (w && w.requires_target) body.target = document.getElementById('target').value;
  const prior = document.getElementById('prior').value.trim();
  if (prior) body.prior = prior;
  if (continueFrom) body.continue_from = continueFrom;
  let run;
  try { run = await api('/api/runs', {method:'POST', body:JSON.stringify(body)}); }
  catch (err) { document.getElementById('runInfo').innerHTML = `<span style="color:var(--red)">${esc(err.message)}</span>`; return; }
  currentRunId = run.id;
  document.getElementById('prior').value = '';
  setContinue(null);
  await poll();
  await loadRuns();
}
// Start the next run from a finished run's result (continue_from).
function setContinue(runId, workflowId){
  continueFrom = runId;
  if (runId && workflowId) { document.getElementById('workflow').value = workflowId; onWorkflowChange(); }
  document.getElementById('continueBox').innerHTML = runId
    ? `Run mới sẽ chạy tiếp từ kết quả của run <b>${esc(runId)}</b>. Nhập yêu cầu tiếp theo rồi bấm Run. <button onclick="setContinue(null)">Bỏ</button>`
    : '';
}
let restoreWorkspace = false;
async function resumeRun(){
  if (!currentRunId) return;
  const body = JSON.stringify({restore_workspace: restoreWorkspace});
  restoreWorkspace = false;
  try { await api(`/api/runs/${currentRunId}/resume`, {method:'POST', body}); }
  catch (err) { document.getElementById('resumeBox').innerHTML = `<span style="color:var(--red)">${esc(err.message)}</span>`; return; }
  await poll();
  await loadRuns();
}
async function cancelRun(){
  if (!currentRunId) return;
  await api(`/api/runs/${currentRunId}/cancel`, {method:'POST', body:'{}'});
  await poll();
}
async function decide(approvalId, decision){
  if (approvalId === openApprovalId) closeApproval();
  await api(`/api/runs/${currentRunId}/approve`, {method:'POST', body:JSON.stringify({approval_id:approvalId, decision})});
  await poll();
}
async function answerQuestion(approvalId){
  const box = document.getElementById(`answer-${approvalId}`);
  const answer = box ? box.value.trim() : '';
  if (!answer) { box && box.focus(); return; }
  try { await api(`/api/runs/${currentRunId}/approve`, {method:'POST', body:JSON.stringify({approval_id:approvalId, decision:'approved', answer})}); }
  catch (err) { alert(err.message); return; }
  await poll();
}
function questionHtml(a){
  const p = a.payload || {};
  const opts = (p.options||[]).map(o => `<button type="button" onclick="document.getElementById('answer-${a.id}').value=this.dataset.v" data-v="${esc(o)}">${esc(o)}</button>`).join(' ');
  return `<div class="approval"><span class="orange">${esc(a.agent_id)} hỏi bạn</span>\n<b>${esc(p.question)}</b>${opts?`\n${opts}`:''}
    <textarea id="answer-${a.id}" placeholder="Câu trả lời của bạn"></textarea>
    <p><button class="primary" onclick="answerQuestion('${a.id}')">Trả lời</button>
    <button onclick="decide('${a.id}','rejected')">Bỏ qua</button> <span class="muted">Bỏ qua thì agent tự ghi giả định rồi làm tiếp.</span></p></div>`;
}
async function poll(){
  if (!currentRunId) return;
  const run = await api(`/api/runs/${currentRunId}`);
  const usage = run.token_usage || {agents:{}, total:null};
  modelsCache = run.models || {};
  const times = run.timing || {agents:{}, total:null, slowest:[]};
  const speeds = run.token_speed || {agents:{}, by_model:{}, total:null};
  document.getElementById('runInfo').innerHTML = `<b>${esc(run.id)}</b> · ${esc(run.status)}<br><span class="purple">${esc(run.workflow)}</span>${run.target?` · ${esc(run.target)}`:''}<br>${esc(run.task)}${run.parent_run_id?`<br><span class="muted">Chạy tiếp từ run ${esc(run.parent_run_id)}</span>`:run.prior?`<br><span class="muted">Có phân tích/kế hoạch có sẵn</span>`:''}` + tokensHtml(usage.total, true) + byModelHtml(usage.by_model) + speedHtml(speeds.total, 'Tốc độ ') + speedByModelHtml(speeds.by_model) + timingHtml(times.total, true) + slowestHtml(times.slowest) + (run.error?`<br><span style="color:var(--red)">${esc(run.error)}</span>`:'');
  // Redrawn only when it changes, so an opened failure report stays open.
  const fix = run.fix_loop;
  const fixKey = currentRunId + ':' + (fix ? `${(fix.attempts||[]).length}:${fix.failed}` : '');
  if (fixKey !== shownFixLoop) { shownFixLoop = fixKey; document.getElementById('fixLoop').innerHTML = fixLoopHtml(fix); }
  // The run's result (e.g. the analysis or brainstorming report), redrawn
  // only when it changes so a selection or the scroll position stays.
  const reportKey = currentRunId + ':' + (run.result || '');
  if (reportKey !== shownReport) {
    shownReport = reportKey;
    document.getElementById('report').innerHTML = run.result
      ? `<h2>Kết quả</h2><p><a href="/api/runs/${encodeURIComponent(run.id)}/report" download="${esc(run.workflow)}-${esc(run.id)}.md">Tải báo cáo (.md)</a> · <button onclick="setContinue('${esc(run.id)}','${esc(run.workflow)}')">Chạy tiếp từ kết quả này</button></p><div class="report">${esc(run.result)}</div>`
      : '';
  }
  const activity = run.activity || {};
  renderTree(run.agents, run.agent_status || {}, usage.agents || {}, activity, run.stuck_after_seconds, times.agents || {}, run.fix_loop, speeds.agents || {});
  const stuck = Object.entries(activity).filter(([,a])=>a.stuck).map(([id])=>id);
  if (stuck.length) document.getElementById('runInfo').innerHTML += `<br><span style="color:var(--red)">Có thể bị treo: ${esc(stuck.join(', '))}</span>`;
  const done = (run.checkpoints||[]).length;
  const counts = (run.journal && run.journal.counts) || {};
  const saved = counts.model_result
    ? `<br><span class="muted">Bước ${esc(run.resume_from)} chạy tiếp từ chỗ dừng: ${counts.model_result} lần gọi model và ${counts.tool_result||0} kết quả tool đã lưu được dùng lại.</span>`
    : '';
  const point = run.restore_point;
  const restore = point
    ? `<br><label><input type="checkbox" ${restoreWorkspace?'checked':''} onchange="restoreWorkspace=this.checked"> Khôi phục workspace về snapshot ${point.step_index < 0 ? 'trước khi run bắt đầu' : 'sau bước ' + esc(point.agent_id)} rồi chạy lại bước ${esc(run.resume_from)} từ đầu</label><br><span class="muted">Trạng thái hiện tại được snapshot trước, nên không mất gì.</span>`
    : '';
  document.getElementById('resumeBox').innerHTML = run.resumable
    ? `<p><button class="primary" onclick="resumeRun()">Resume từ ${esc(run.resume_from)}</button><br><span class="muted">${done} bước đã xong sẽ được giữ lại, không chạy lại.</span>${saved}${restore}</p>`
    : '';
  const pending = (run.approvals||[]).filter(a=>a.status==='pending');
  // Redraw approval cards only when they change, so an opened "full content"
  // section and the diff's scroll position stay while the page polls.
  const approvalKey = currentRunId + ':' + pending.map(a=>a.id).join(',');
  if (approvalKey !== shownApprovals) {
  shownApprovals = approvalKey;
  document.getElementById('approvals').innerHTML = pending.map(a=> a.action === 'ask_user' ? questionHtml(a) : `
    <div class="approval"><span class="orange">approval required</span>\n${a.payload&&a.payload.resume_note?`<span style="color:var(--red)">${esc(a.payload.resume_note)}</span>\n`:''}${approvalBody(a)}
    <p><button class="primary" onclick="decide('${a.id}','approved')">Approve</button>
    <button onclick="decide('${a.id}','rejected')">Reject</button>
    <button onclick="openApproval('${a.id}')">⤢ Xem lớn</button></p></div>`).join('');
  pendingApprovals = pending;
  renderDock();
  // Decided elsewhere, expired or the run ended: the large view goes too.
  if (openApprovalId && !pending.some(a => a.id === openApprovalId)) closeApproval();
  }
  document.getElementById('events').innerHTML = (run.events||[]).map(e=>`
    <div class="event"><span class="muted">${esc(e.created_at)}</span> <span class="green">${esc(e.type)}</span> ${e.agent_id?esc(e.agent_id):''}\n${esc(e.message)}${e.data&&e.data.usage?tokensHtml(e.data.usage, true):''}${e.data&&e.data.speed?speedHtml(e.data.speed):''}${e.data&&e.data.output?`\n${esc(e.data.output)}`:''}</div>`).join('');
  if (FINAL.includes(run.status)) { if (timer) { clearInterval(timer); timer = null; loadRuns(); } }
  else if (!timer) startPolling();
}
loadMeta().catch(err => document.getElementById('meta').textContent = err.message);
</script>
</body>
</html>
'''
