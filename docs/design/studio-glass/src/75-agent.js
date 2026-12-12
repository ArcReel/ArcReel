/* 会话、内容修订和生成审批的本地演示。 */
const PERM = {
  'approval-required': { t: '每次审批', d: '每次修改内容或发起生成前都先问你。' },
  'auto-accept-edits': { t: '自动接受编辑', d: '改脚本、改描述直接写入；生成、删除和覆盖素材仍会先问你。' },
  'auto': { t: '智能放行', d: '本会话可直接发起付费生成。删除或覆盖前会问你。' },
  'full-access': { t: '完全访问', d: '不再询问，适合你信任的长任务。所有操作仍记录在会话里。' }
};
const NEEDS = {
 'script-revision':'按集共享正式脚本修订和撤销记录',
 'estimate-api':'服务端核对可执行范围和本次报价',
 'shot-order':'为网页提供插入、改序和修订校验接口',
 'approval-scope':'审批需区分内容编辑、付费生成、删除和覆盖'
};
const needs = k => `data-needs="${k}" data-needs-t="${esc(NEEDS[k])}"`;
const tgt=k=>S.view==='wb'&&S.stage==='shots'?'' : `<button class="tgt" data-loc="${k}" data-tip="在画布中定位">${shotBy(k) ? `<span class="tgt-th">${frameHTML(shotBy(k))}</span>` : ''}<span class="mono">${idOf(k)}</span><span>${esc(shotBy(k)?.title || '')}</span>${ic('locate', 'i-xs')}</button>`;

/* ---------- 会话数据 ---------- */
const PLAN_RUN = [['盘点第 1 集的缺口', 'done'], ['校对画面描述', 'done'], ['等待这批分镜图完成', 'run'], ['汇总给你看', 'todo']];
const SESSIONS = {
  run: { id: 'run', title: '补齐《暗号》分镜图', status: 'running', when: '刚刚', perm: 'auto', conn: 'cc-sub', model: 'Claude Sonnet 5.5', ctx: 46, cost: 0.80,
    items: [
      { t: 'user', text: '我想先看《暗号》的节奏。缺的分镜图补上，先别做视频。', ctx: ['第 1 集 · 暗号'] },
      { t: 'plan', id: 'p0', rows: PLAN_RUN.map(([x]) => [x, 'todo']).map((r, i) => i === 0 ? [r[0], 'run'] : r) },
      { t: 'work', title: '已检查 3 项', rows: [['book', '读取第 1 集脚本', '9 个分镜'], ['image', '查看分镜图状态', '4 张缺图 · 1 张描述已改'], ['user', '核对角色设定图', '阿岑还没有设定图']] },
      { t: 'text', html: '我把取声券的签名留在画面里了。E1S06 的节目单还要改，这轮先跳过。' },
      { t: 'rec', id: 'r8', k: 's8', title: '已补全 E1S08 画面描述', tag: '直接写入', del: '俯拍椅面。闻铎摊开一张取声券。', add: '俯拍椅面。闻铎摊开一张取声券，银色日期戳下露出签名的末笔。', undo: '撤销会把 E1S08 的描述恢复到修改前的脚本版本。' },
      { t: 'gen', id: 'g1', title: '已提交 4 个分镜图任务', cost: 0.80, tag: '直接执行', rows: ['s5', 's7', 's8', 's9'] },
      { t: 'sub', id: 'sub1' },
      { t: 'plan', id: 'p1', rows: PLAN_RUN }
    ],
    queue: [{ id: 'q1', ctx:['E1S08'], text: '日期要清楚，签名只露一笔' }] },
  /* 子会话：delegate_task 创建的独立会话（parent_session_id），review 角色只有只读工具，不能再委派 */
  sub1: { id: 'sub1', parent: 'run', role: 'review', title: '核对金廊里的灯色', status: 'done', when: '1 分钟前', perm: 'auto', conn: 'cc-api', model: 'Claude Sonnet 5.5', ctx: 22, cost: 0.04, tokens: '12.4k',
    task: '对照前四镜和长廊设定图，看看哪颗水晶发光，是否能让观众发现暗号。只做检查。',
    items: [
      { t: 'work', title: '已检查 3 项', rows: [['book', '读取 E1S01–E1S04 画面描述', ''], ['image', '查看 4 张分镜图', 'v3 · v2 · v1 · v1'], ['user', '查看场景「琥珀宫长廊」设定图', 'v2']] },
      { t: 'text', html: '金廊和人物都在暖光下。<b>E1S03 的新描述让一颗水晶发出冰蓝色微光，旧图仍是琥珀色。</b> 现在很难看出声音从哪儿来。' },
      { t: 'result', html: '建议只让那颗水晶变蓝，按两短一长的节奏闪动。' }
    ] },
  approve: { id: 'approve', title: '修改 E1S06 节目单', status: 'waiting', when: '2 分钟前', perm: 'approval-required', conn: 'cc-sub', model: 'Claude Sonnet 5.5', ctx: 18, cost: 0,
    items: [
      { t: 'user', text: '第 6 镜审核没过。保留闻铎停拍的动作，看看背景怎么改。', ctx: ['@E1S06 闻铎 · 停拍'] },
      { t: 'work', title: '已检查 2 项', rows: [['alert', '查看 E1S06 失败原因', '节目单徽记缺少授权'], ['book', '读取 E1S06 画面描述与台词', '']] },
      { t: 'text', html: '节目单上的乐团徽记缺少授权。我建议换成手绘的休止符，正好呼应闻铎的手势。改完描述后，生成 E1S06 分镜图还会再问你。' },
      { t: 'appr', id: 'a6', k: 's6', kind: 'edit', cat: 'ArcReel · 内容编辑', tool: 'arcreel.edit_script', title: '修改分镜描述',
        del: '印有乐团徽记的节目单', add: '画着手写休止符的节目单',
        impact: 'E1S06 回到「待生成」。其他分镜、资产和时间线不受影响。', cost: '改描述不收费。生成前仍会询问。' }
    ] },
  done: { id: 'done', title: '调整长廊灯色', status: 'done', when: '14:06', perm: 'auto-accept-edits', conn: 'cc-sub', model: 'Claude Sonnet 5.5', ctx: 31, cost: 0.20,
    items: [
      { t: 'user', text: '前四镜的长廊用暖光。暗号响的时候，让一颗水晶变蓝。', ctx: ['E1S01–E1S04'] },
      { t: 'work', title: '已检查 3 项', rows: [['book', '读取 E1S01–E1S04 画面描述', ''], ['image', '对照 4 张分镜图', ''], ['user', '核对场景「琥珀宫长廊」设定图', '']] },
      { t: 'rec', id: 'r3', k: 's3', title: '已修改 E1S03 画面描述', tag: '自动接受编辑 · 直接写入', del: '琥珀色微光', add: '冰蓝色微光', undo: '撤销会把 E1S03 的描述恢复到修改前的脚本版本；分镜图不受影响。' },
      { t: 'conf', k: 's1', title: '已保留你刚改的第 1 镜，Agent 的建议尚未应用', html: 'Agent 的修改基于 14:02 的版本，你在 14:03 改了 E1S01 的画面描述。为了不覆盖你的内容，这次修改没有写入。' },
      { t: 'appr-done', title: '生成 E1S04 分镜图', decision: '你已允许（仅本次）', cost: 0.20 },
      { t: 'text', html: '我改了 E1S03 的灯色。现在显示「描述已改」，画面仍是旧版。' },
      { t: 'compact' }
    ] },
  fail: { id: 'fail', title: '拆分第 2 集取声窗', status: 'error', when: '昨天', perm: 'auto', conn: 'pi-ds', model: 'DeepSeek Flash', ctx: 62, cost: 0.03,
    items: [
      { t: 'user', text: '把《取声窗》拆成分镜。值班表从窗口退出来时，多停一拍。', ctx: ['第 2 集 · 取声窗'] },
      { t: 'work', title: '已完成 2 项 · 1 项失败', rows: [['book', '读取《取声窗》草稿', '已读取'], ['book', '读取第 1 集脚本作为参考', ''], ['alert', '写入第 2 集脚本', '失败', 'err']] },
      { t: 'fail', title: '这一轮没有完成', concl: '模型服务限制了请求频率。', facts: [['来源', 'DeepSeek Flash · 标准 API'], ['类型', 'rate_limit'], ['状态', '429']] }
    ] },
  idle: { id: 'idle', title: '检查洛安的袖口', status: 'idle', when: '周二', perm: 'auto-accept-edits', conn: 'cc-sub', model: 'Claude Sonnet 5.5', ctx: 9, cost: 0.01,
    items: [{ t: 'user', text: '洛安的夹克哪一集才露出蓝色袖口？帮我核对一下。' }, { t: 'text', html: '第 5 集才有。前四集用基础造型，第 5 集有独立的「蓝色袖口」造型。' }] },
  new: { id: 'new', title: '新会话', status: 'idle', when: '刚刚', perm: 'auto', conn: 'cc-sub', model: 'Claude Sonnet 5.5', ctx: 0, cost: 0, items: [], fresh: true },
  setup: { id: 'setup', title: '开始使用 Agent', status: 'idle', when: '', perm: 'auto', conn: null, model: null, ctx: 0, cost: 0, items: [], setup: 'pick' },
  idea: { id: 'idea', title: '从灵感写故事', status: 'waiting', when: '刚刚', perm: 'auto-accept-edits', conn: 'cc-sub', model: 'Claude Sonnet 5.5', ctx: 4, cost: 0, proj: 'idea',
    todo: [['确定方向（3 个问题）', 'run'], ['写故事设定与人物', 'todo'], ['写分集大纲，等你确认', 'todo'], ['写第 1 集正文，存为原文', 'todo']], todoDone: '0/4',
    items: [
      { t: 'user', text: '一个送信到未来的快递员。' },
      { t: 'text', html: '好灵感。我先问 3 个问题把方向定下来，然后写故事设定和分集大纲给你确认，再写正文。<b>正文会存成这个项目的原文</b>，写好就能直接拆成分集。' },
      { t: 'plan', id: 'pi0', live: 'idea' },
      { t: 'ask', id: 'qa', step: 0 }
    ] }
};
const SES_ORDER = ['run', 'approve', 'fail', 'done', 'idle'];
function sessionsFor() {
  if (S.proj === 'idea') return [SESSIONS.idea];
  const l = SES_ORDER.map(k => SESSIONS[k]);
  if(S.ses==='setup') l.unshift(SESSIONS.setup);
  if (S.ses === 'new' || SESSIONS.new.draft || SESSIONS.new.items.length) l.unshift(SESSIONS.new);
  return l;
}
const QUESTIONS = [
  { q: '这个故事主要给谁看？', opts: [['竖屏短剧观众', '节奏快，每集结尾留钩子'], ['小说读者', '慢热，重人物和情绪'], ['先写给自己', '不设限，边写边定']] },
  { q: '想要什么基调？', opts: [['温情治愈', '送信背后是一个个家庭故事'], ['悬疑反转', '信里藏着改变未来的秘密'], ['轻喜剧', '笨拙的快递员和古怪的收件人']] },
  { q: '打算做几集？', opts: [['1 集短片', '3–5 分钟'], ['3 集', '每集 2–3 分钟'], ['还没想好', '先写第 1 集']] }
];
const AG = { qa: { step: 0, ans: [] }, open: {}, ctxOff: false, busyText: null, effort: '中' };

/* 当前选中对象 → Agent 的上下文 */
function selectionCtx() {
  if (S.proj === 'idea' || S.view !== 'wb') return null;
  if(S.ep>1&&S.stage==='script'&&(!SHOTS.length||S.draftFocus))return {kind:'分集',label:`第 ${S.ep} 集 · ${episodeRows()[S.ep-1].t}`};
  if(S.stage==='script'&&S.reader)return {kind:'原文',label:sourceFile().name};
  if (S.stage === 'shots' || S.stage === 'script') { const s = shotBy(S.shot); return s ? { k: s.k, label: `${idOf(s.k)} ${s.title}`, kind: '分镜' } : null; }
  if (S.stage === 'assets' && S.asset) { const f = findAsset(S.asset); return f ? { label: f.a.name, kind: KIND[f.kind].t } : null; }
  if (S.stage === 'edit') { const c = ED.clips.find(x => x.cid === ED.sel.id); return c ? { k: c.k, label: `${idOf(c.k)} ${shotBy(c.k).title}`, kind: '片段' } : null; }
  return null;
}
/* Agent 正在作用的对象 → 画布高亮 */
function agentMarks() {
  const m = {};
  if (S.proj === 'idea') return m;
  if (SESSIONS.run.status === 'running') SHOTS.forEach(s => { if (s.st === 'run' && s.k === 's5') m[s.k] = ['work', 'Agent 正在生成']; });
  const a = SESSIONS.approve.items.find(i => i.t === 'appr' && !i.done);
  if (SESSIONS.approve.status === 'waiting' && a) m[a.k] = ['wait', '等你确认'];
  return m;
}
const markHTML = k => { const m = agentMarks()[k]; return m ? `<span class="ag-mark ${m[0]}"><span class="orb sm">${ic('spark')}</span>${m[1]}</span>` : ''; };
const markCls = k => { const m = agentMarks()[k]; return m ? 'ag-hl ' + m[0] : ''; };

/* ---------- 面板容器：只在项目内存在；宽度由布局引擎给 ---------- */
function renderAgentCol() {
  const col = $('#agentcol'); if (!col) return;
  const on = inProject() && S.agent;
  col.hidden = !inProject();
  col.classList.toggle('open', on);
  col.setAttribute('aria-hidden', on ? 'false' : 'true');
  if (!on) { col.innerHTML = ''; return; }
  if (!$('#agent', col)) col.innerHTML = `<aside class="island agent-pane" aria-label="Agent"><span class="rz rz-l" data-rz="aw" aria-hidden="true"></span><div id="agent" class="agent-in"></div></aside>`;
  bindResizers(col);
  renderAgent();
}

/* ---------- 渲染 ---------- */
function curSession() { return SESSIONS[S.sub || S.ses] || SESSIONS.run; }
function renderAgent() {
  const a = $('#agent'); if (!a) return;
  const s = curSession();
  if (s.setup) { a.innerHTML = agHeadHTML(s, true) + setupHTML(s); bindAgentHead(a); bindSetup(a); return; }
  const running = s.status === 'running';
  const ctx = draftContext(s);
  const child = !!s.parent;
  a.innerHTML = `
    ${agHeadHTML(s)}
    <div class="ag-body scroll" id="ag-body">
      ${child ? subTaskHTML(s) : ''}
      ${s.fresh && !s.items.length ? freshHTML() : s.items.map(it => itemHTML(it, s)).join('')}
      ${running && AG.busyText ? `<div class="msg ai typing-row"><span class="typing"><span></span><span></span><span></span></span><span class="faint">${s.id==='idea'?(IDEA.accepted?'正在写第 1 集正文':'正在整理故事稿'):AG.busyText || ''}</span></div>` : ''}
    </div>
    ${child ? `<div class="ag-sub-foot"><span>${ic('info','i-xs')}此处只读，请回主会话补充要求。</span></div>` : `
    ${s.queue?.length ? queueHTML(s) : ''}
    <div class="ag-compose">
      ${referenceHTML(s,ctx)}
      <textarea id="ag-in" rows="2" placeholder="${running ? '补充或纠正，会排队到这一轮之后' : '让 Agent 做点什么'}" aria-label="给 Agent 的消息"></textarea>
      <div class="cmp-bar">
        <button class="btn btn-icon btn-sm btn-ghost cmp-plus" id="cmp-plus" data-tip="引用分镜、角色、片段，或添加图片" aria-label="添加">${ic('plus', 'i-sm')}</button>
        ${modelChipHTML(s)}
        <button class="cmp-chip perm p-${s.perm}" id="cfg-perm" data-tip="权限：${PERM[s.perm].d}">${ic('shield', 'i-xs')}<span>${PERM[s.perm].t}</span>${ic('chev-d', 'i-xs')}</button>
        <span class="sp"></span>
        ${running ? `<button class="btn btn-icon btn-sm stop-btn" id="ag-stop" data-tip="停止回复：这一轮不再继续；已提交的生成任务照常执行" aria-label="停止回复">${ic('stop', 'i-sm')}</button>` : ''}
        <button class="send" id="ag-send" data-tip="${running ? '加入排队' : '发送'} <span class=kbd>↵</span>" aria-label="${running ? '加入排队' : '发送'}">${ic(running ? 'queue' : 'send', 'i-sm')}</button>
      </div>
    </div>`}`;
  bindAgentHead(a);
  bindAgentBody(a, s); if(S.grid && S.pick)syncScope();
  const body = $('#ag-body', a); body.scrollTop = body.scrollHeight;
}
const sources42=api=>CONNS.filter(c=>(c.meth==='provider')===api);
const fav42=new Set(['cc-sub|Claude Sonnet 5.5','cc-api|Claude Haiku 5.5']);
const star42=on=>`<svg width="17" height="17" aria-hidden="true" viewBox="0 0 24 24" fill="${on?'currentColor':'none'}" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="m12 2.7 3 6.1 6.7 1-4.9 4.7 1.2 6.7-6-3.2-6 3.2 1.2-6.7-4.9-4.7 6.7-1Z"/></svg>`;
function logo42(c,cls=''){
 const key=c.meth==='provider'?c.channel:c.eng, v=c.meth==='provider'?vendorsFor(key):ENGINES[key];
 const paths={cc:Array.from({length:13},(_,i)=>`<path transform="rotate(${i*360/13} 12 12)" d="M12 12 11 2" stroke-width="2.5"/>`).join(''),
 codex:'<path d="M19 5H6a3 3 0 0 0-3 3v8a3 3 0 0 0 3 3h12a3 3 0 0 0 3-3V8a3 3 0 0 0-3-3M7 9l3 3-3 3m6 0h4"/>',
 acp:'<circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="12" r="2.5"/><path d="M6 9v6m1 0q.5-3 8-3"/>',
 anthropic:'<path d="m2 18 6-13 6 13M5 14h6m3-9 6 13" stroke-width="3"/>',
 deepseek:'<path d="M2 10q5 0 7 4 2-10 11-8-3 2-2 6l4 1q-4 1-5 3-9 6-15-6Z M14 10h.1"/>'
 };
 return `<span class="logo42 ${cls}" style="--t:${key==='cc'?'#d9754e':key==='codex'?'var(--ink)':v.tint}" aria-hidden="true">${paths[key]?`<svg viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${paths[key]}</svg>`:v.mono}</span>`;
}
function modelChipHTML(s) {
 const c=connBy(s.conn);
 return `<button class="cmp-chip model" id="cfg-model" aria-label="选择模型" data-tip="${c?esc(connLabel(c)):'未选择'} · ${esc(s.model||'选择模型')}">${c?logo42(c):ic('cpu','i-xs')}<span>${esc((s.model||'选择模型').replace('Claude ',''))}</span>${ic('chev-d','i-xs')}</button>`;
}
function agHeadHTML(s,plain){
 const main=SESSIONS[s.parent]||s, kids=Object.values(SESSIONS).filter(x=>x.parent===main.id),child=!!s.parent;
 const heading=`${child?ic('back','i-sm'):sesStatusIcon(main.status)}<b>${esc(main.title)}</b><span class="ses-st ${main.status}">${SES_T[main.status]}</span>`;
 return `<div class="ag-head">
  ${child?`<button id="ag-back" class="ag-ses" aria-label="返回主会话">${heading}</button>`:`<div class="ag-ses ag-current">${heading}</div>`}
  ${plain||s.status==='done'?'':`<span class="ag-meta"><span class="ctx-ring" style="--p:${s.ctx}" data-tip="已用上下文 ${s.ctx}%${s.cost?' · 会话费用 '+yuan(s.cost):''}"><i></i></span><span class="mono ctx-n">${s.ctx}%</span></span>`}
  <button class="btn btn-icon btn-sm btn-ghost" id="ag-x" data-tip="收起 Agent" aria-label="收起 Agent">${ic('chev-l','i-sm')}</button>
 </div>${kids.length?`<div class="children42 scroll">${kids.map(c=>`<button class="child42 ${s===c?'active':''}" data-sub="${c.id}" ${s===c?'disabled aria-current="true"':''}>
  ${ic('sub','i-xs')}<span>子 Agent</span><b>${esc(c.title)}</b><span class="ses-st ${c.status}">${SES_T[c.status]}</span>${s===c?'':ic('chev-r','i-xs')}</button>`).join('')}</div>`:''}
 ${child?`<div class="ag-subhead"><span class="role">${ic('eye','i-xs')}${s.role==='review'?'审阅 · 只读工具':'通用'}</span><span class="faint">${esc(s.model)} · ${s.tokens} tokens</span></div>`:''}`;
}
function subTaskHTML(s) {
  return `<div class="sub-task"><span class="eyebrow">主 Agent 委派的任务</span><p>${esc(s.task)}</p></div>`;
}
function planHTML(it, s) {
  const rows = it.live === 'idea' ? SESSIONS.idea.todo : it.rows;
  const latest = s.items.filter(x => x.t === 'plan').pop() === it; if(!latest)return '';
  const done = rows.filter(r => r[1] === 'done').length;
  const open = AG.open['plan' + it.id] ?? latest;
  const cur = rows.find(r => r[1] === 'run');
  return `<div class="plan ${latest ? 'latest' : 'old'} ${open ? 'open' : ''}">
    <button class="plan-h" data-open="plan${it.id}">${ic('list', 'i-xs')}<b>${latest ? '计划' : '计划已更新'}</b><span class="faint">${done}/${rows.length}${cur && !open ? ' · ' + esc(cur[0]) : ''}</span>${ic('chev-d', 'i-xs')}</button>
    ${open ? `<ol class="plan-l" aria-label="计划">${rows.map(([t, st]) => `<li class="${st}"><span class="tl-ic">${st === 'done' ? ic('check', 'i-xs') : st === 'run' ? '<i class="breath"></i>' : '<i class="o"></i>'}</span>${esc(t)}</li>`).join('')}</ol>` : ''}
  </div>`;
}
function freshHTML() {
  const {out:f,totalPending} = projectFacts();
  const starters = S.ep>1?[[`梳理第 ${S.ep} 集的叙事节奏`,'从本集草稿出发，标出转折点'],['检查本集人物关系','对照已有的人物设定']]:[
    ['把《暗号》做到能预演', totalPending?`还差 ${totalPending} 项，先核对本集素材`:'检查脚本、设定图与剪辑素材'],
    ['检查本集台词时长', 'E1S07 两句台词可能偏长'],
    ['规划第 4–6 集', '从《哑场》写到《还你一拍》'],
    ['看看角色造型有没有冲突', '跨 6 集核对洛安、闻铎']
  ];
  return `<div class="fresh">
    ${logoStatic('fresh-logo')}
    <b>想让 Agent 做什么？</b>
    <p class="faint">它能读写脚本、生成图片和视频、改时间线；能做到哪一步，由输入框里的权限决定。界面上的按钮随时可以手动用。</p>
    <div class="starters">${starters.map(([t, d]) => `<button class="starter" data-q="${t}"><b>${t}</b><em>${esc(d)}</em></button>`).join('')}</div>
  </div>`;
}
function itemHTML(it, s) {
  if (it.t === 'user') return `<div class="msg me">${it.ctx ? `<div class="m-ctx">${it.ctx.map(c => `<span class="ctx-chip sm">${ic('target', 'i-xs')}${esc(c)}</span>`).join('')}</div>` : ''}<p>${esc(it.text)}</p><button class="m-edit" data-tip="改写这条消息（之后的对话会丢弃，已产生的修改不会撤销）" aria-label="改写消息">${ic('pen', 'i-xs')}</button></div>`;
  if (it.t === 'text') return `<div class="msg ai"><p>${it.html}</p></div>`;
  if (it.t === 'plan') return planHTML(it, s);
  if (it.t === 'compact') return `<div class="compact"><span>上下文已压缩</span></div>`;
  if (it.t === 'result') return `<div class="sub-result"><span class="eyebrow">${ic('check', 'i-xs')}交回主会话的结论</span><p>${it.html}</p></div>`;
  if (it.t === 'work') {
    const open = AG.open[it.title + s.id];
    return `<div class="work ${open ? 'open' : ''}"><button class="work-h" data-open="${esc(it.title + s.id)}">${it.rows.some(r => r[3] === 'err') ? `<span class="wk-ic err">${ic('alert', 'i-xs')}</span>` : `<span class="wk-ic ok">${ic('check', 'i-xs')}</span>`}<span>${it.title}</span><span class="faint wk-sum">${it.rows.map(r => r[1]).slice(0, 2).join('、')}${it.rows.length > 2 ? ' 等' : ''}</span>${ic('chev-d', 'i-xs')}</button>
      ${open ? `<ol class="work-rows">${it.rows.map(r => `<li class="${r[3] || ''}">${ic(r[0], 'i-xs')}<span>${r[1]}</span><em>${r[2] || ''}</em></li>`).join('')}</ol>` : ''}</div>`;
  }
  if (it.t === 'sub') return '';
  if (it.t === 'rec') {
    const open = AG.open[it.id];
    return `<div class="arec ${it.undone ? 'undone' : ''}">
      <div class="rec-h">${ic(it.undone ? 'undo' : 'pen', 'i-xs')}<b>${it.undone ? '已撤销：' + it.title.replace('已', '') : it.title}</b></div>
      <div class="rec-meta"><span class="tag">${it.undone ? '已恢复到修改前的版本' : it.tag}</span></div>
      ${tgt(it.k)}
      ${!it.undone ? `<button class="rec-diff-t" data-open="${it.id}">${open ? '收起改动' : '查看改动'}${ic(open ? 'chev-u' : 'chev-d', 'i-xs')}</button>${open ? `<div class="diff"><div class="d-del">${esc(it.del)}</div><div class="d-add">${esc(it.add)}</div></div>` : ''}
      <div class="rec-act"><button class="btn btn-sm btn-soft" data-undo="${it.id}" data-tip="${it.undo}" ${needs('script-revision')}>${ic('undo', 'i-xs')}撤销</button></div>` : ''}
    </div>`;
  }
  if (it.t === 'gen') return `<div class="arec gen">
      <div class="rec-h">${ic('spark', 'i-xs')}<b>${it.title}</b><span class="mono faint">${yuan(it.cost)}</span></div>
      <div class="rec-meta"><span class="tag">${it.tag}</span></div>
      <p class="receipt42">${it.rows.map(k=>idOf(k)).join('、')}</p>
    </div>`;
  if (it.t === 'appr') {
    if (it.done) return `<div class="arec"><div class="rec-h">${ic(it.done === 'deny' ? 'x' : 'check', 'i-xs')}<b>${it.done === 'deny' ? '你拒绝了：' : '你已允许：'}${idOf(it.k)} ${it.title}</b></div><div class="rec-meta"><span class="tag">${it.doneLabel}</span></div>${it.k ? tgt(it.k) : ''}</div>`;
    return `<div class="appr" id="appr-${it.id}">
      <div class="appr-h"><span class="appr-ic">${ic('shield', 'i-sm')}</span><b>${it.k?idOf(it.k)+' · ':''}${it.title}</b><span class="faint" ${needs('approval-scope')}>${it.cat}</span></div>
      ${it.k ? tgt(it.k) : ''}
      ${it.del ? `<div class="diff"><div class="d-del">${esc(it.del)}</div><div class="d-add">${esc(it.add)}</div></div>` : ''}
      <dl class="appr-facts" ${needs('estimate-api')}><dt>影响</dt><dd>${it.impact}</dd><dt>费用</dt><dd>${it.cost}</dd></dl>
      ${AG.fb === it.id ? `<div class="appr-fb"><input class="input" id="fb-in" placeholder="告诉 Agent 为什么不行、想怎么改…"><button class="btn btn-sm btn-danger-ghost" data-deny-fb="${it.id}">发送并拒绝</button></div>` : ''}
      <div class="appr-act">
        <button class="btn btn-sm btn-primary" data-ap="allow_once" data-id="${it.id}">${it.kind==='edit'?'仅本次允许':'允许生成 '+yuan(it.amount)}</button>
        ${it.kind==='edit'?`<button class="btn btn-sm btn-soft" data-ap="allow_session" data-id="${it.id}" data-tip="本会话后续改描述无需再问。付费生成仍需审批">本会话允许改描述</button>`:''}
        <button class="btn btn-sm btn-ghost" data-ap="deny" data-id="${it.id}">拒绝</button>
        <button class="btn btn-icon btn-sm btn-ghost" data-apmore="${it.id}" aria-label="更多决策">${ic('more', 'i-sm')}</button>
      </div>
      <details class="appr-tech"><summary>技术详情</summary><div class="mono">${it.tool} · 当前审批类别 mcp_elicitation</div></details>
    </div>`;
  }
  if (it.t === 'appr-done') return `<div class="arec"><div class="rec-h">${ic('check', 'i-xs')}<b>${it.title}</b><span class="mono faint">${yuan(it.cost)}</span></div><div class="rec-meta"><span class="tag">${it.decision}</span><span class="tag">已提交生成 · 已完成</span></div></div>`;
  if (it.t === 'conf') return `<div class="conf"><div class="rec-h">${ic('alert', 'i-xs')}<b>${it.title}</b></div><p>${it.html}</p>${tgt(it.k)}<div class="rec-act"><button class="btn btn-sm btn-soft" data-card="${it.k}" data-q="基于我现在的 ${idOf(it.k)} 描述重做光线调整">让 Agent 基于你的版本重做</button><button class="btn btn-sm btn-ghost" data-diff="${it.k}" data-tip="对照你的版本与 Agent 的版本">查看两版差异</button></div></div>`;
  if (it.t === 'fail') {
    const open = AG.open.fail;
    return `<div class="fail2"><div class="rec-h">${ic('alert', 'i-xs')}<b>${it.title}</b></div><p>${it.concl}</p>
      <div class="rec-act"><button class="btn btn-sm btn-soft" id="fail-retry">${ic('refresh', 'i-xs')}重试</button><button class="btn btn-sm btn-ghost" id="fail-set">Agent 设置</button><button class="btn btn-sm btn-ghost" data-open="fail">详情${ic(open ? 'chev-u' : 'chev-d', 'i-xs')}</button></div>
      ${open ? `<div class="fail-d"><p class="faint">以下为系统实际观测信息，不等同于问题根因。</p><dl>${it.facts.map(([k, v]) => `<dt>${k}</dt><dd class="mono">${v}</dd>`).join('')}</dl><button class="btn btn-sm btn-ghost">${ic('copy', 'i-xs')}复制诊断信息</button></div>` : ''}</div>`;
  }
  if (it.t === 'ask') {
    const st = AG.qa.step;
    if (st >= QUESTIONS.length) return '';
    const q = QUESTIONS[st];
    return `<div class="qn"><div class="qn-h"><span class="faint">Agent 在等你回答</span><span class="mono faint">第 ${st + 1} / ${QUESTIONS.length} 题</span></div>
      <div class="qn-bar"><i style="width:${(st + 1) / QUESTIONS.length * 100}%"></i></div>
      <b class="qn-q">${q.q}</b>
      <div class="qn-opts">${q.opts.map(([t, d]) => `<button class="qn-o" data-qa="${t}" ${st===2?`aria-pressed="${AG.qa.choice===t}"`:''}><span class="qn-r"></span><span><b>${t}</b><em>${d}</em></span></button>`).join('')}</div>
      <input class="input qn-other" value="${esc(AG.qa.custom?.[st]||'')}" placeholder="都不合适？写下你的回答">
      <button id="answer-own" class="btn btn-sm btn-soft" ${AG.qa.custom?.[st]?.trim()||(st===2&&AG.qa.choice)?'':'disabled'}>${st===2?'开始写大纲':'用这个回答，下一题'}</button>
      <div class="qn-act">${st ? '<button class="btn btn-sm btn-ghost" data-qprev>上一题</button>' : ''}<span class="sp"></span><span class="faint">${st===2?'选一项或填写集数，再开始':'选一项即进入下一题'}</span></div></div>`;
  }
  return '';
}
function queueHTML(s) {
  return `<div class="qtray" aria-label="排队消息"><div class="qt-h">${ic('queue', 'i-xs')}<b>排队消息 · ${s.queue.length}</b><span class="faint">${s.status === 'running' ? '这一轮结束后发给 Agent' : '发送后开始新一轮'}</span></div>
    ${s.queue.map(q => q.edit!=null?`<div class="queue-edit"><b>${esc(q.ctx?.join('、')||'排队消息')}</b><textarea class="textarea" rows="2" data-edit="${q.id}">${esc(q.edit)}</textarea><div class="cfg-row"><button class="btn btn-sm btn-ghost" data-cancel-edit="${q.id}">取消</button><button class="btn btn-sm btn-primary" data-save-edit="${q.id}" ${q.edit.trim()?'':'disabled'}>保存修改</button></div></div>`:`<div class="qt-row">${q.ctx?`<b class="queue-target" title="${esc(q.ctx.join('、'))}">${esc(q.ctx[0].split(' ')[0])}</b>`:''}<span class="qt-t">${esc(q.text)}</span>
      <button class="btn btn-icon btn-sm btn-ghost" data-qnow="${q.id}" data-tip="立即发送：中断当前轮次，优先处理这条" aria-label="立即发送">${ic('send', 'i-xs')}</button>
      <button class="btn btn-icon btn-sm btn-ghost" data-qedit="${q.id}" data-tip="编辑" aria-label="编辑">${ic('pen', 'i-xs')}</button>
      <button class="btn btn-icon btn-sm btn-ghost" data-qdel="${q.id}" data-tip="删除" aria-label="删除">${ic('trash', 'i-xs')}</button></div>`).join('')}</div>`;
}

function setupHTML(s) {
  if (s.setup === 'pick') return `<div class="ag-body scroll setup">
    <div class="su-hero">${logoStatic('su-logo')}<b>选择接入方式</b><p class="faint">ArcReel 会自动准备对应的引擎，无需手动安装命令行工具。</p></div>
    <div class="su-g">${ic('user', 'i-xs')}用订阅账号登录</div>
    <button class="su-m" data-su="oauth-cc">${logo42(connBy('cc-sub'),'cfg-mark')}<span class="m-t"><b>Claude 订阅</b><em>Claude Code · Pro / Max 账号</em></span>${ic('chev-r', 'i-xs')}</button>
    <button class="su-m" data-su="oauth-cx">${logo42(connBy('cx-sub'),'cfg-mark')}<span class="m-t"><b>ChatGPT 订阅</b><em>Codex · Plus / Pro 账号</em></span>${ic('chev-r', 'i-xs')}</button>
    <div class="su-g">${ic('plug', 'i-xs')}用已配置的供应商模型</div>
    <button class="su-m" data-su="prov-cc">${logo42(connBy('cc-api'),'cfg-mark')}<span class="m-t"><b>Claude Sonnet 5.5</b><em>Anthropic · 标准 API</em></span><span class="su-eng">可直接用</span>${ic('chev-r', 'i-xs')}</button>
    <button class="su-m" data-su="prov-pi">${logo42(connBy('pi-ds'),'cfg-mark')}<span class="m-t"><b>DeepSeek Flash</b><em>DeepSeek · 标准 API</em></span><span class="su-eng">需准备引擎</span>${ic('chev-r', 'i-xs')}</button>
    <button class="btn btn-sm btn-ghost su-more" data-goconn>${ic('plus', 'i-xs')}其他接入方式（本地 ACP 命令等）</button>
  </div>`;
  const pct = AG.inst || 8;
  return `<div class="ag-body scroll setup">
    <div class="su-hero">${logoAnim('su-logo')}<b>正在准备 Agent</b><p class="faint">DeepSeek Flash 走 OpenAI 兼容协议，由 Pi 引擎承载。ArcReel 正在安装 Pi，大约 1 分钟，可以先去做别的。</p></div>
    <div class="su-prog"><div class="bar"><i id="su-bar" style="width:${pct}%"></i></div><span class="mono faint" id="su-pct">${pct}%</span></div>
    <ol class="su-steps">
      <li class="${pct > 0 ? (pct >= 55 ? 'done' : 'run') : ''}">${pct >= 55 ? ic('check', 'i-xs') : '<i class="breath"></i>'}下载官方发行包</li>
      <li class="${pct >= 55 ? (pct >= 85 ? 'done' : 'run') : ''}">${pct >= 85 ? ic('check', 'i-xs') : pct >= 55 ? '<i class="breath"></i>' : '<i class="o"></i>'}校验完整性</li>
      <li class="${pct >= 85 ? (pct >= 100 ? 'done' : 'run') : ''}">${pct >= 100 ? ic('check', 'i-xs') : pct >= 85 ? '<i class="breath"></i>' : '<i class="o"></i>'}完成配置</li>
    </ol>
    <p class="su-note faint">${ic('info', 'i-xs')}引擎装在 ArcReel 自己的目录里，之后由 ArcReel 校验更新。可以在「设置 · Agent」查看。</p>
  </div>`;
}
function bindSetup(a) {
  $$('[data-su]', a).forEach(b => b.onclick = () => {
    const k = b.dataset.su;
    if (k.startsWith('oauth')) { go({ view: 'settings', sec: 'agent', cn: k === 'oauth-cc' ? 'cc' : 'codex', cm: 'oauth', oa: 'browser', from: 'project' }); return; }
    if (k === 'prov-cc') { SESSIONS.new.conn = 'cc-api'; SESSIONS.new.model = 'Claude Sonnet 5.5'; openSession('new'); toast('Agent 已就绪 · Claude Sonnet 5.5 · 引擎 Claude Code'); return; }
    SESSIONS.setup.setup = 'install'; AG.inst = 8; renderAgent();
    const t = setInterval(() => { AG.inst = Math.min(100, AG.inst + 7); const bar = $('#su-bar'); if (!bar || S.ses !== 'setup') { clearInterval(t); return; } if ([55, 85, 100].some(x => AG.inst >= x && AG.inst - 7 < x)) renderAgent(); else { bar.style.width = AG.inst + '%'; $('#su-pct').textContent = AG.inst + '%'; }
      if (AG.inst >= 100) { clearInterval(t); setTimeout(() => { SESSIONS.setup.setup = 'pick'; SESSIONS.new.conn = 'pi-ds'; SESSIONS.new.model = 'DeepSeek Flash'; openSession('new'); toast('Agent 已就绪 · DeepSeek Flash'); }, 700); } }, 380);
  });
  const gc = $('[data-goconn]', a); if (gc) gc.onclick = () => go({ view: 'settings', sec: 'agent', cn: 'acp', cm: 'acp', from: 'project' });
}
function bindAgentHead(a) {
  $('#ag-x', a).onclick = () => toggleAgent(false);

  const bk = $('#ag-back', a); if (bk) bk.onclick = () => openSession(curSession().parent);
}
function bindAgentBody(a, s) {
  $$('[data-loc]', a).forEach(b => b.onclick = () => locateTarget(b.dataset.loc));
  $$('[data-open]', a).forEach(b => b.onclick = () => { const k = b.dataset.open; AG.open[k] = !(AG.open[k] ?? (k.startsWith('plan') && b.closest('.plan.latest'))); renderAgent(); });
  $$('[data-sub]', a).forEach(b => b.onclick = () => openSession(s.parent||s.id, null, b.dataset.sub));
  $$('[data-undo]', a).forEach(b => b.onclick = () => undoRec(s, b.dataset.undo));
  $$('[data-ap]', a).forEach(b => b.onclick = () => decide(s, b.dataset.id, b.dataset.ap));
  $$('[data-apmore]', a).forEach(b => b.onclick = e => {
    const edit=s.items.find(x=>x.id===b.dataset.apmore)?.kind==='edit';
    const p = openPop(e.currentTarget, `${edit?`<button class="mi" data-d="allow_always">${ic('check', 'i-sm')}始终允许改描述<span class="hint">不包括生成</span></button>`:''}<button class="mi danger" data-d="deny_with_feedback">${ic('pen', 'i-sm')}拒绝并说明</button>`, { align: 'right' });
    $$('[data-d]', p).forEach(m => m.onclick = () => { closePops(); if (m.dataset.d === 'deny_with_feedback') { AG.fb = b.dataset.apmore; renderAgent(); $('#fb-in')?.focus(); } else decide(s, b.dataset.apmore, m.dataset.d); });
  });
  $$('[data-deny-fb]', a).forEach(b => b.onclick = () => { const v = $('#fb-in').value.trim() || '不要改这一镜'; AG.fb = null; decide(s, b.dataset.denyFb, 'deny_with_feedback', v); });
  $$('[data-q]', a).forEach(b => b.onclick = () => send(b.dataset.q,b.dataset.card?{k:b.dataset.card,label:idOf(b.dataset.card)+' · 你的版本 14:03'}:null,true));
  $$('[data-diff]',a).forEach(b=>b.onclick=()=>{const k=b.dataset.diff;modal(`<div class="modal-head"><h3>${idOf(k)} · 描述差异</h3></div><div class="modal-body incoming"><b>你的版本 · 14:03</b><p>${esc(shotBy(k).prompt)}</p><b>Agent 建议 · 基于 14:02</b><p>门框保留金色反光，吊灯最底下一颗水晶泛着蓝光。</p></div><div class="modal-foot"><button class="btn btn-line" data-x>关闭</button></div>`,(m,close)=>$('[data-x]',m).onclick=close)});
  const own=$('.qn-other',a);
  if(own){
   const ok=$('#answer-own',a),last=AG.qa.step===2, choices=$$('[data-qa]',a);
   const value=()=>own.value.trim()||(last?AG.qa.choice:'');
   const sync=()=>{ok.disabled=!value();if(last)choices.forEach(b=>b.ariaPressed=String(b.dataset.qa===AG.qa.choice))};
   choices.forEach(b=>b.onclick=()=>{
    if(!last)return answerQ(b.dataset.qa);
    AG.qa.choice=b.dataset.qa;
    own.value='';(AG.qa.custom??={})[2]='';sync();
   });
   own.oninput=()=>{(AG.qa.custom??={})[AG.qa.step]=own.value;if(last)AG.qa.choice=null;sync()};
   ok.onclick=()=>{if(value())answerQ(value())};
   own.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();ok.click()}};
  }
  $$('[data-story]',a).forEach(b=>b.onclick=()=>{const t=b.dataset.story==='outline'?'.idea-part:last-child':'#idea';$(t)?.scrollIntoView({block:'center'});pulseEl(t)});
  const qp = $('[data-qprev]', a); if (qp) qp.onclick = () => { AG.qa.step--; AG.qa.ans.pop(); renderAgent(); };
  $$('[data-qnow]', a).forEach(b => b.onclick = () => { const q = s.queue.find(x => x.id === b.dataset.qnow); s.queue = s.queue.filter(x => x !== q); s.items.push({ t: 'user', text: q.text,ctx:q.ctx }); AG.busyText = '已中断当前轮次，先处理你的补充'; renderAgent(); toast('已立即发送：当前轮次已中断，已提交的生成任务照常执行'); });
  $$('[data-qdel]', a).forEach(b => b.onclick = () => { s.queue = s.queue.filter(x => x.id !== b.dataset.qdel); renderAgent(); });
  for(const q of s.queue||[]){
   const item=attr=>$(`[data-${attr}="${q.id}"]`,a);
   if(q.edit==null)item('qedit').onclick=()=>{q.edit=q.text;renderAgent();item('edit').focus()};
   else {
    item('edit').oninput=e=>{q.edit=e.target.value;item('save-edit').disabled=!q.edit.trim()};
    item('save-edit').onclick=()=>{if(q.edit.trim()){q.text=q.edit.trim();delete q.edit;renderAgent()}};
    item('cancel-edit').onclick=()=>{delete q.edit;renderAgent()};
   }
  }
  bindReference(s);
  const fr = $('#fail-retry', a); if (fr) fr.onclick = () => { s.status = 'running'; s.items.pop(); AG.busyText = '正在重试：写入第 2 集脚本'; renderAgent(); renderSide(); };
  const fs = $('#fail-set', a); if (fs) fs.onclick = () => go({ view: 'settings', sec: 'agent', conn: 'pi-ds', from: 'project' });
  if (s.parent) return;
  $('#cfg-perm', a).onclick = e => permMenu(e.currentTarget, s);
  $('#cfg-model', a).onclick = e => modelMenu(e.currentTarget, s);
  $('#cmp-plus', a).onclick = e => openPop(e.currentTarget, `<button class="mi">${ic('at', 'i-sm')}引用分镜、角色或片段<span class="hint">@</span></button><button class="mi">${ic('image', 'i-sm')}添加图片</button><button class="mi">${ic('book', 'i-sm')}引用原文段落</button>`, { up: true });
  const st = $('#ag-stop', a); if (st) st.onclick = () => { s.status = 'interrupted'; s.items.push({ t: 'text', html: '<span class="faint">已停止，这一轮的回复没有完成。已提交的生成任务照常执行。</span>' }); renderAgent(); renderSide(); };
  const inp = $('#ag-in', a);
  inp.value=s.draft||'';
  if(s.draft)inp.style.height=Math.min(140,inp.scrollHeight+3)+'px';
  if(s.outline)inp.placeholder='想保留什么，改哪一段？';
  inp.oninput = () => { if(!s.draft && !s.outline)s.ref=s.omit?null:selectionCtx(); s.draft=inp.value;if(s.id==='new'&&$('#sd-new-ses'))$('#sd-new-ses').hidden=!s.items.length&&!s.draft;
    if(!s.draft&&!s.outline){s.ref=null;refreshAgentContext()}
    inp.style.height = 'auto'; inp.style.height = Math.min(140, inp.scrollHeight) + 'px'; };
  inp.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(inp.value); } };
  $('#ag-send', a).onclick = () => send(inp.value);
}
function undoRec(s, id) {
  const it = s.items.find(x => x.id === id); if (!it) return;
  it.undone = true;
  const sh = shotBy(it.k); if (sh) { sh.prompt = sh.prompt.replace(it.add, it.del); if (it.k === 's3') sh.stale = false; }
  renderAgent(); refreshShotsUI(it.k); toast(`已撤销：${idOf(it.k)} 描述恢复到修改前的版本`);
}
function pendingApproval(k){return SESSIONS.approve.items.find(it=>it.t==='appr'&&!it.done&&it.k===k)}
function paidApproval(k){
 const model=MODEL_SEL.image, amount=quote([],'image').price;
 return {t:'appr',id:'a6g',k,prompt:shotBy(k).prompt,kind:'gen',cat:'ArcReel · 付费生成',tool:'arcreel.generate_storyboard',title:'生成分镜图',impact:`生成 1 张分镜图，成为 ${idOf(k)} 的第一个版本。`,model,amount,cost:`${model} · 按张计费，停止回复不会取消已提交的任务。`};
}
/* 审批决策：仅本次允许 / 本会话允许 / 始终允许 / 拒绝 / 拒绝并说明 */
function decide(s, id, d, fb) {
  const it = s.items.find(x => x.id === id); if (!it||it.done) return;
  if(!d.startsWith('deny')&&it.kind==='gen'&&it.prompt!==shotBy(it.k)?.prompt){
   it.done='deny';it.doneLabel='描述已变，未生成';s.status='idle';
   s.items.push({t:'text',html:'审批期间描述有变，已保留你的版本。请重新核对后生成。'});
   renderAgent();renderSide();refreshShotsUI(it.k);if(return43?.k===it.k)finishIssue();return;
  }
  if(!d.startsWith('deny')&&it.kind==='gen'&&(it.model!==MODEL_SEL.image||it.amount!==quote([],'image').price)){
   Object.assign(it,paidApproval(it.k));renderAgent();toast('模型或价格已变，请重新核对');return;
  }
  const L = { allow_once: '仅本次允许', allow_session: '本会话允许改描述', allow_always: '始终允许改描述', deny: '已拒绝', deny_with_feedback: '已拒绝并说明' };
  it.done = d.startsWith('deny') ? 'deny' : 'allow'; it.doneLabel = L[d];
  if (fb) s.items.push({ t: 'user', text: fb });
  AG.fb=null;
  if (it.done === 'deny') {
    s.status='idle';s.items.push({t:'text',html:it.kind==='gen'?'已保留新描述，没有提交生成。':'已保留原描述，没有提交生成。'});
  } else if (it.kind === 'edit') {
    const sh=shotBy(it.k);
    if(sh.prompt.includes(it.del)){
      if(d==='allow_session'||d==='allow_always')s.descriptionGrant=d;
      sh.prompt=sh.prompt.replace(it.del,it.add);sh.st='todo';sh.fail=null;
      s.items.push({t:'text',html:`已写入 ${idOf(it.k)} 的新描述。还没有提交生成。`});
      s.items.push(paidApproval(it.k));s.status='waiting';
    }else{
      s.status='idle';it.doneLabel='描述已变，未执行';s.items.push({t:'text',html:'已保留你刚改的描述。请重新核对后再生成。'});
    }
  } else if (it.kind === 'gen') {
    s.status = 'running'; s.items.push({ t: 'gen', id: 'g6', title: `已提交 ${idOf(it.k)} 分镜图生成`, cost: it.amount, tag: L[d], rows: [it.k] });
    runGen(it.k, () => { s.status = 'done'; s.items.push({ t: 'text', html: `${idOf(it.k)} 分镜图生成好了，这次审核通过了。` }); renderAgent(); renderSide(); refreshTop(); });
  }
  renderAgent(); renderSide(); refreshTop(); refreshShotsUI(it.k);
  if(return43?.k===it.k&&!pendingApproval(it.k))finishIssue();
}
function answerQ(v) {
  AG.qa.ans.push(v); AG.qa.step++;
  const s = SESSIONS.idea;
  if (AG.qa.step >= QUESTIONS.length) {
    s.status = 'running'; s.todo[0][1] = 'done'; s.todo[1][1] = 'run'; s.todoDone = '1/4';
    s.items.push({ t: 'text', html: `收到。我先写故事设定和人物。<button class="link" data-story="draft">查看故事稿</button>` });
    s.items.push({ t: 'plan', id: 'pi1', live: 'idea' });
    renderAgent(); renderSide(); refreshTop(); startIdeaStream();
    return;
  }
  renderAgent();
}
function draftContext(s){return s.omit?null:s.draft||s.outline?s.ref:selectionCtx()}
function send(text,target,explicit=false) {
  text = (text || '').trim(); if (!text) return;
  let s = curSession();
  if (s.setup || s.parent) return;
  const ctx=explicit?target:draftContext(s),msg={text,ctx:ctx?[ctx.label]:null};
  if(!explicit){s.draft='';s.ref=null;s.omit=false;s.outline=false}
  if (s.status === 'running') { s.queue = s.queue || []; s.queue.push({id:'q'+Date.now(),...msg}); renderAgent();toast('已加入排队，这一轮结束后发给 Agent');return;}
  s.items.push({t:'user',...msg});
  if (s.fresh) { s.fresh = false; s.title = text.slice(0, 14); }
  s.status = 'running'; AG.busyText = '正在思考'; renderAgent(); renderSide();
  setTimeout(() => {
    s.status = 'done'; AG.busyText = null;
    const f = projectFacts();
    const reply = S.ep>1?'收到，我会从指定分集的草稿和已建镜头开始。':/台词|时长/.test(text) ? `${idOf('s7')} 两句台词约 ${speakSec(shotBy('s7')).toFixed(1)} 秒，超出 ${shotBy('s7').dur} 秒分镜，可能语速过快。可以延长到 8 秒，或拆成正反打两镜。要我拆吗？`
      : /推进|预演|补齐/.test(text) ? `好。第 1 集要能看预演，还差：${f.out.map(x => x.txt).join('、') || '没有了'}。视频不是必需的，没有视频的分镜在预演里用分镜图加运动。当前权限是「${PERM[s.perm].t}」，${s.perm === 'approval-required' ? '每一步我都会先问你' : '常规修改和生成我会直接做，费用记在这里'}。`
      : '好，我先看一下相关的分镜和资产，再给你方案。';
    s.items.push({ t: 'text', html: reply });
    renderAgent(); renderSide();
  }, 1100);
}
function permMenu(anchor, s) {
  const p = openPop(anchor, `<div class="vp-head"><b>这个会话的权限</b><span class="faint">只对当前会话生效；新会话默认「${PERM[defaultPermission].t}」，在设置里改</span></div>
    ${Object.entries(PERM).map(([k, v]) => `<button class="mi perm-mi ${s.perm === k ? 'on' : ''}" data-pm="${k}">${ic('shield', 'i-sm')}<span class="ep-t"><b>${v.t}</b><em>${v.d}</em></span>${s.perm === k ? ic('check', 'i-sm') : ''}</button>`).join('')}
    <div class="goal-note faint" ${needs('approval-scope')}>引擎不支持所选权限时，将采用更严格的权限。</div>`, { up: true, cls: 'perm-pop' });
  $$('[data-pm]', p).forEach(b => b.onclick = () => { closePops(); s.perm = b.dataset.pm; renderAgent(); toast(`权限改为「${PERM[s.perm].t}」，从下一个操作开始生效`); });
}
function modelMenu(anchor,s) {
 if($('.picker42'))return closePops();
 const list=[...sources42(false),...sources42(true)],lock=s.items.length>0&&connBy(s.conn)?.eng;
 let source=s.conn||'fav';
 const p=openPop(anchor,`<nav class="scroll sources42" aria-label="模型来源"></nav>
 <section class="models42"><label>${ic('search','i-sm')}<input type="search" id="find-model" placeholder="搜索模型" aria-label="搜索模型"></label><div class="scroll result42"></div></section>
 <section class="strength42 scroll"></section>`,{up:true,cls:'picker42'});
 const find=$('#find-model',p);
 function draw(){
  const selected=connBy(s.conn),query=find.value.trim().toLowerCase(),favorites=source==='fav';
  const tab=(id,label,icon)=>`<button data-pick-source="${id}" aria-label="${esc(label)}" data-tip="${esc(label)}" data-tip-side="right" aria-pressed="${id===source&&(!query||favorites)}">${icon}</button>`;
  $('.sources42',p).innerHTML=tab('fav','收藏',star42(favorites))+[false,true].map(api=>`<div class="src-group" role="group" aria-label="${api?'供应商模型':'订阅与本地'}">${sources42(api).map(c=>tab(c.id,connLabel(c),logo42(c))).join('')}</div>`).join('');
  const groups=list.filter(c=>favorites || source===c.id || query).map(c=>{
   const rows=c.models.filter(m=>(!favorites||fav42.has(c.id+'|'+m))&&(!query||(m+' '+connLabel(c)).toLowerCase().includes(query)));
   if(!rows.length)return '';
   const reason=c.st!=='ok'?'登录失效':lock&&c.eng!==lock?'需新建会话':'';
   return `<h4>${esc(c.meth==='provider'?c.name:ENGINES[c.eng].n+' · '+c.name)}<span>${reason}</span></h4>${rows.map(m=>{
    const value=c.id+'|'+m,active=c===selected&&s.model===m,fav=fav42.has(value);
    return `<div class="model-row42 ${active?'active':''}"><button data-model="${esc(value)}" ${reason?'disabled':''} aria-pressed="${active}">${logo42(c)}<span>${esc(m)}</span>${active?ic('check','i-sm'):''}</button><button data-fav="${esc(value)}" aria-label="${fav?'取消收藏':'收藏'} ${esc(m)}" aria-pressed="${fav}">${star42(fav)}</button></div>`;
   }).join('')}`
  }).join('');
  $('.result42',p).innerHTML=groups||`<p>${query?'没有匹配的模型':'在模型旁点星号收藏'}</p>`;
  $('.strength42',p).innerHTML=`<h4>推理强度</h4><b>${esc(s.model||'选择模型')}</b>${!selected||selected.effort==='—'?'<p>由引擎决定</p>':['低','中','高'].map((v,i)=>{
   const fallback=selected.effort||'中', on=(s.effort&&s.effort!=='默认'?s.effort:fallback)===v;
   return `<button data-effort="${v}" aria-pressed="${on}"><i class="meter42">${[1,2,3].map(x=>`<i style="height:${3+4*x}px;opacity:${x<=i+1?1:.22}"></i>`).join('')}</i>${v}${v===fallback?'<small>默认</small>':''}${on?ic('check','i-xs'):''}</button>`
  }).join('')}`;
  find.placeholder=favorites?'搜索收藏':'搜索所有来源';
 }
 p.onclick=e=>{
  const b=e.target.closest('button');if(!b)return;
  const d=b.dataset;
  if(d.pickSource){source=d.pickSource;find.value='';$('.result42',p).scrollTop=0}
  if(d.fav){if(fav42.has(d.fav))fav42.delete(d.fav);else fav42.add(d.fav)}
  if(d.model){const [conn,m]=d.model.split('|');if(conn!==s.conn)s.effort='默认';s.conn=conn;s.model=m;if(source!=='fav'){source=conn;find.value='';$('.result42',p).scrollTop=0}}
  if(d.effort)s.effort=d.effort===connBy(s.conn)?.effort?'默认':d.effort;
  if(d.model){const t=document.createElement('template');t.innerHTML=modelChipHTML(s);anchor.innerHTML=t.content.firstChild.innerHTML;anchor.dataset.tip=connLabel(connBy(s.conn))+' · '+s.model}
  draw();
 };
 find.oninput=draw;draw();find.focus();
}
function openSession(id, prefill, sub, create=false) {
  if(MORPH.busy) return;
  if (id === 'new' && (create||prefill) && (SESSIONS.new.items.length||SESSIONS.new.draft)) {
    const previous=SESSIONS.new;
    previous.id='local'+SES_ORDER.length;
    if(previous.fresh&&previous.draft)previous.title='草稿 · '+previous.draft.slice(0,12);
    SESSIONS[previous.id]=previous;SES_ORDER.unshift(previous.id);
    SESSIONS.new = { id: 'new', title: '新会话', status: 'idle', when: '刚刚', perm: 'auto', conn: 'cc-sub', model: 'Claude Sonnet 5.5', ctx: 0, cost: 0, items: [], fresh: true }; }
  if(id==='new' && !SESSIONS.new.items.length && !SESSIONS.new.draft){const c=CONNS.find(c=>c.isDefault&&c.st==='ok')||CONNS.find(c=>c.st==='ok');if(c)Object.assign(SESSIONS.new,{perm:defaultPermission,conn:c.id,model:c.def});}
  if (!inProject()) { S.ses = id; S.sub = sub || null; go({ view: 'wb', agent: true }); return; }
  const changed = (S.sub || S.ses)!==(sub||id);
  S.ses = id; S.sub = sub || null; AG.ctxOff = false; writeHash();
  if (!S.agent) { morphAgent(true); }
  else { renderAgent(); renderSide(); if(changed && !reduceMotion()) revealSession(); }
  refreshCanvasMarks();
  if(prefill){const session=curSession();session.draft=prefill;session.ref=selectionCtx();session.omit=false;renderAgent();$('#ag-in')?.focus();}
}
const openAgent = (prefill) => { toggleAgent(true); if (typeof prefill === 'string') setTimeout(() => { const i = $('#ag-in'); if (i) { i.value = prefill; i.focus(); } }, MORPH.dur + 40); };
function referenceHTML(s,ctx=draftContext(s)){
 if(!ctx)return '';
 const target=selectionCtx(), changed=s.draft&&ctx.k&&target?.k&&target.k!==ctx.k;
 const number=k=>shotBy(ctx.k)?.ep===shotBy(target?.k)?.ep?idOf(k).split('S').pop():idOf(k);
 const label=changed?`仍发给 ${number(ctx.k)}`:ctx.label;
 return `<div class="cmp-ctx ${changed?'mismatch43':''}"><span class="ctx-chip" data-tip="${esc(ctx.label)} · ${s.draft?'已固定引用':'开始输入后固定引用'}">${ic('target','i-xs')}<span class="faint">${ctx.kind}</span><span class="ctx-text43">${esc(label)}</span><button id="ctx-x" aria-label="移除上下文">${ic('x','i-xs')}</button></span>${changed?`<button id="switch-ref" class="link">改为当前 ${number(target.k)}</button>`:''}</div>`;
}
function bindReference(s){
 const cx=$('#ctx-x');if(cx)cx.onclick=()=>{s.omit=true;s.ref=null;refreshAgentContext()};
 const move=$('#switch-ref');if(move)move.onclick=()=>{s.ref=selectionCtx();refreshAgentContext();$('#ag-in')?.focus({preventScroll:true})};
}
function refreshAgentContext() {
 const inp=$('#ag-in');if(!S.agent||!inp)return;
 const s=curSession();
 $('.cmp-ctx')?.remove();inp.insertAdjacentHTML('beforebegin',referenceHTML(s));bindReference(s);
 if(S.pick&&S.grid)syncScope();
}
function refreshCanvasMarks() { if (S.view !== 'wb') return; if (S.stage === 'shots') renderShotList(); }
function flash(sel) { const el = $(sel); if (!el) return; el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash'); }
