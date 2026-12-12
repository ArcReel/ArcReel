/* =====================================================================
   项目大厅 · 全局设置 · 项目设置
   方案 B 下大厅和全局设置没有侧栏，用一条全局顶栏；方案 A 下由侧栏全局层导航。
   ===================================================================== */
function coverHTML(p) {
  if (p.cover) return `<img src="${p.cover}" alt="">`;
  return `<div class="art" style="background:${p.art.bg};color:${p.art.fg}"><b>${p.t}</b><span>${p.art.sub}</span></div>`;
}
/* 方案 B 的全局顶栏：大厅与全局设置共用。Agent 活动在这里常显（运行中 / 等你确认），一次点击直达会话 */
function globalTopHTML() {
  const act = [SESSIONS.run, SESSIONS.approve, SESSIONS.fail].filter(x => ACTIVE.has(x.status));
  const a = agentAgg(act);
  const runningTasks = TASKS.filter(t => t.st === 'run' || t.st === 'queued').length;
  return `<header class="g-top glass">
    <div class="g-brand">${S.wl ? `<span class="lg wl-mark" style="width:28px;height:28px"></span><b>示例影业</b>` : `${logoStatic()}<b>ArcReel</b>`}</div>
    <nav class="g-nav" aria-label="全局导航">
      <button class="g-n ${S.view === 'lobby' ? 'on' : ''}" data-gnav="lobby" ${S.view==='lobby'?'disabled aria-current="page"':''}>${ic('home', 'i-sm')}项目</button>
      <button class="g-n" data-gnav="lib">${ic('layers', 'i-sm')}全局资产库</button>
    </nav>
    <span class="sp"></span>
    ${act.length ? `<button class="g-agent st-${a.top}" id="g-agent" aria-haspopup="dialog" data-tip="各项目里活跃的 Agent 会话" data-tip-side="bottom"><span class="orb sm ${a.run ? 'busy' : ''}">${ic('spark')}</span><span>Agent</span>${a.run ? `<span class="ses-st running">运行中 ${a.run}</span>` : ''}${a.wait ? `<span class="ses-st waiting">等你确认 ${a.wait}</span>` : ''}${a.err?`<span class="ses-st error">出错 ${a.err}</span>`:''}</button>` : ''}
    <button class="btn btn-icon btn-ghost g-ic ${S.tc ? 'on-t' : ''}" id="g-tasks" ${S.tc?'disabled':''} data-tip="任务 · ${runningTasks} 个进行或排队" data-tip-side="bottom" aria-label="任务">${ic('clock', 'i-sm')}${!S.tc&&runningTasks ? `<span class="badge-n">${runningTasks}</span>` : ''}</button>
    ${S.view==='lobby'?`<button class="btn btn-icon btn-ghost g-ic ${S.view === 'settings' ? 'on-t' : ''}" data-gnav="settings" data-tip="全局设置" data-tip-side="bottom" aria-label="全局设置">${ic('settings', 'i-sm')}</button>`:''}
    <button class="g-user" id="g-user" aria-label="账号"><span class="avatar">创</span></button>
    <div id="review-cap" class="g-review"></div>
  </header>`;
}
function bindGlobalTop(root) {
  $$('[data-gnav]', root).forEach(b => b.onclick = () => {
    const v = b.dataset.gnav;
    if (v === 'lib') { toast('全局资产库：跨项目复用的角色、场景、道具（原型未展开）'); return; }
    if (v === 'usage') { go({ view: 'settings', sec: 'usage', from: null }); return; }
    if (v === 'settings') { go({ view: 'settings', sec: 'appearance', from: null }); return; }
    go({ view: 'lobby', proj: 'main', from: null });
  });
  const ga = $('#g-agent', root); if (ga) ga.onclick = e => {
    const p = openPop(e.currentTarget, `<div class="pm-pop"><div class="pm-h">活跃的 Agent 会话</div>${[SESSIONS.run, SESSIONS.approve, SESSIONS.fail].filter(x=>ACTIVE.has(x.status)).map(x => `<button class="mi" data-gs="${x.id}">${sesStatusIcon(x.status)}<span class="ep-t"><b>${esc(x.title)}</b><em>掌声寄存处 · <span class="ses-st ${x.status}">${SES_T[x.status]}</span></em></span>${ic('arrow-r', 'i-xs')}</button>`).join('')}</div>`, { align: 'right', cls: 'ep-menu' });
    $$('[data-gs]', p).forEach(b => b.onclick = () => { closePops(); S.ses = b.dataset.gs; S.sub = null; go({ view: 'wb', proj: 'main', agent: true }); });
  };
  $('#g-tasks', root).onclick = () => { S.tc = !S.tc; writeHash(); renderMain(false); renderTaskCenter();focusTask42(); };
  $('#g-user', root).onclick = e => userMenu(e.currentTarget);
}
function lobbyHTML() {
  const resume=S.lobby==='all';
  const list=PROJECTS.filter((p,i)=>resume?i!==0:p.st===S.lobby);
  const n = k => PROJECTS.filter(p => p.st === k).length;
  const ST = { active: ['进行中', 'run'], done: ['已导出', 'ok'], draft: ['草稿', 'idle'] };
  return `<div class="page ${S.sb === 'b' ? 'with-top' : ''}">${S.sb === 'b' ? globalTopHTML() : ''}<div class="lobby scroll" id="lobby"><div class="lb-inner">
    <header class="lb-head">
      <div><h1>晚上好</h1></div>
      <div class="lb-tools"><label class="search">${ic('search', 'i-sm')}<input placeholder="搜索项目、角色或分镜" aria-label="搜索"><span class="kbd">⌘K</span></label><button class="btn btn-primary btn-lg" id="new-proj">${ic('plus', 'i-sm')}新建项目</button></div>
    </header>
    ${resume?`<section class="resume island">
      <div class="rs-media"><img src="${IMG.cover}" alt=""><span class="badge glass-media tl">${ic('clock', 'i-xs')}12 分钟前</span></div>
      <div class="rs-body">
        <span class="eyebrow">回到创作</span>
        <h2>掌声寄存处</h2>
        <p class="muted">琥珀宫散场后，夜巡员洛安从吊灯里听见失踪妹妹的暗号。取声券上有他的签名，日期却是明天。</p>
        <div class="rs-where">
          <div class="rs-step"><span class="faint">停在</span><b>③ 分镜 · ${idOf('s1')} ${esc(shotBy('s1').title)}</b></div>
          <div class="rs-pipe">${STAGES.map(x => { const m = stageMeta(x.id); return `<span class="${m.done ? 'done' : x.id === 'shots' ? 'on' : ''}"><i></i>${x.t}<em>${m.meta}</em></span>`; }).join('')}</div>
          <div class="rs-next">${ic('arrow-r', 'i-xs')}<span>下一步：${esc(nextStep().txt)}</span></div>
        </div>
        <div class="rs-act"><button class="btn btn-primary btn-lg" id="resume">继续创作${ic('arrow-r', 'i-sm')}</button></div>
      </div>
    </section>`:''}
    <div class="lb-bar">
      <h3>${resume?'其他项目':'筛选结果'}</h3>
      <div class="seg" id="lb-seg">${[['all', '全部', PROJECTS.length], ['active', '进行中', n('active')], ['done', '已导出', n('done')], ['draft', '草稿', n('draft')]].map(([k, t, c]) => `<button class="seg-btn ${S.lobby === k ? 'on' : ''}" data-lf="${k}">${t}<span class="ct">${c}</span></button>`).join('')}</div>
      <span class="sp"></span>
      <button class="btn btn-sm btn-ghost">${ic('sort', 'i-sm')}最近编辑</button>
    </div>
    <div class="pgrid">${list.map(p => `<article class="pcard" data-i="${PROJECTS.indexOf(p)}" tabindex="0">
      <div class="pc-cover">${coverHTML(p)}<span class="badge glass-media tl"><span class="st ${ST[p.st][1]}" style="color:inherit">${ST[p.st][0]}</span></span><span class="badge glass-media tr mono">${p.ratio}</span></div>
      <div class="pc-body"><div class="pc-t"><b>${p.t}</b><button class="btn btn-icon btn-sm btn-ghost pc-more" aria-label="更多">${ic('more', 'i-sm')}</button></div>
        <span class="pc-m">${p.g} · ${p.ep}${p.shots ? ` · ${p.shots} 分镜` : ''}</span>
        <div class="pc-p"><div class="bar"><i style="width:${p.p}%;${p.st === 'done' ? 'background:var(--ok)' : ''}"></i></div><span class="mono faint">${p.p}%</span></div>
        <div class="pc-f"><span class="${p.warn ? 'pc-warn' : 'faint'}">${p.warn ? ic('alert', 'i-xs') : ''}${p.next}</span><span class="faint">${p.up}</span></div>
      </div></article>`).join('')}
    </div>
  </div></div></div>`;
}
function mountLobby() {
  if (S.sb === 'b') bindGlobalTop($('#main'));
  if($('#resume'))$('#resume').onclick = () => { S.shot = 's1'; go({ view: 'wb', stage: 'shots' }); };
  $$('[data-lf]').forEach(b => b.onclick = () => { S.lobby = b.dataset.lf; writeHash(); renderMain(false); });
  $$('.pcard[data-i]').forEach(c => c.onclick = e => { if (e.target.closest('.pc-more')) { openPop(e.target.closest('.pc-more'), `<button class="mi">${ic('pen', 'i-sm')}重命名</button><button class="mi">${ic('copy', 'i-sm')}复制项目</button><button class="mi">${ic('download', 'i-sm')}导出备份</button><div class="sep"></div><button class="mi danger">${ic('trash', 'i-sm')}删除项目…</button>`, { align: 'right' }); return; } if (c.dataset.i === '0') go({ view: 'wb', proj: 'main' }); else toast('原型只展开《掌声寄存处》'); });
  const np = () => { S.np = 'novel'; writeHash(); newProjectModal(); }; $('#new-proj').onclick = np;
  if (S.np) newProjectModal();
}
/* 新建项目：先选起点，再按效果说明选项；没有「项目目标」；生成方式仍在创建时选定 */
const STARTS = {
  novel: { t: '导入小说', d: '上传 txt / docx / epub，Agent 按章节拆成分集', ic: 'book', btn: '创建并导入小说' },
  script: { t: '已有剧本', d: '导入写好的剧本，按场次直接拆成分镜', ic: 'script', btn: '创建并导入剧本' },
  idea: { t: '一句灵感', d: '只有一个想法？Agent 先问你几个问题，再写故事', ic: 'bulb', btn: '体验示例项目' },
  blank: { t: '空白项目', d: '从空白开始，自己写或之后再导入', ic: 'blank', btn: '创建空白项目' }
};
const NP = { title:'',idea:'', uploads:{},type: 0, ratio: 0, mode: 'storyboard' };
function newProjectModal() {
  const st = STARTS[S.np] ? S.np : 'novel';
  const close0 = () => { S.np = null; writeHash(); };
  const field = st === 'novel' ? `<div class="drop">${ic('upload', 'i-lg')}<b>拖入小说文件，或点击选择</b><span class="faint">TXT · MD · DOCX · EPUB · PDF</span></div>`
    : st === 'script' ? `<div class="drop">${ic('upload', 'i-lg')}<b>拖入剧本文件，或点击选择</b><span class="faint">TXT · MD · DOCX · EPUB · PDF</span></div>`
    : st === 'idea' ? `<label><span class="field-label">你的灵感<span class="aside">一句话就够</span></span><textarea class="textarea" rows="2" placeholder="例如：一个送信到未来的快递员" id="np-idea">${esc(NP.idea)}</textarea></label><p class="np-hint">${ic('spark', 'i-xs')}体验示例项目 · 保留你的选项，故事内容演示「送信到未来的快递员」。</p>`
    : `<p class="np-hint">${ic('info', 'i-xs')}空白项目没有原文。之后可以手写脚本，或随时导入小说、剧本。</p>`;
  const sc = modal(`<div class="np2">
    <aside class="np-starts"><b class="np-h">从哪里开始</b>${Object.entries(STARTS).map(([k, v]) => `<button class="np-s ${k === st ? 'on' : ''}" data-st="${k}">${ic(v.ic, 'i-sm')}<span><b>${v.t}</b><em>${v.d}</em></span></button>`).join('')}</aside>
    <div class="np-main">
      <div class="modal-head"><div><h3>新建项目</h3><p class="muted">先开始创作。生成图片或视频前，会引导你连接所需模型。</p></div></div>
      <div class="modal-body np">
        <label><span class="field-label">项目名称</span><input class="input" id="np-title" placeholder="例如：掌声寄存处" value="${esc(NP.title)}"></label>
        ${field}
        <div><span class="field-label">创作类型</span><div class="np-opts">${[['剧情演绎', '由角色行动与对白推进'], ['旁白/解说', '连续旁白配合画面'], ['广告/短片', '围绕单条成片与传播']].map(([t, d], i) => `<button class="np-o ${NP.type === i ? 'on' : ''}" data-ty="${i}"><b>${t}</b><span>${d}</span></button>`).join('')}</div></div>
        <div class="np-row">
          <div><span class="field-label">画面比例</span><div class="seg seg-square">${['9:16', '16:9', '1:1'].map((r, i) => `<button class="seg-btn ${NP.ratio === i ? 'on' : ''}" data-ra="${i}">${r}</button>`).join('')}</div></div>
          <div class="np-mode"><span class="field-label">生成方式<span class="aside warn-t">${ic('lock', 'i-xs')}项目创建后不能切换视频生成方式</span></span>
            <div class="np-opts two">${[['storyboard', '分镜图生视频', '先出每个分镜的分镜图，满意了再生成视频。每一步都能单独改，返工便宜。只出分镜图也能完整用。', true], ['reference', '参考生视频', '用角色和场景图直接生成视频。出片快，单镜难精修。需要视频模型。']].map(([k, t, d, rec]) => `<button class="np-o ${NP.mode === k ? 'on' : ''}" data-md="${k}"><b>${t}</b><span>${d}</span></button>`).join('')}</div>
          </div>
        </div>
      </div>
      <div class="modal-foot"><span class="faint" style="margin-right:auto">${st === 'idea' ? '构思阶段只用文本模型，费用很低' : ''}</span><button class="btn btn-ghost" data-x>取消</button><button class="btn btn-primary" data-ok>${STARTS[st].btn}</button></div>
    </div></div>`,
  (m, close) => {
    const done = () => { close(); close0(); };
    $('#np-title').oninput=e=>NP.title=e.target.value;
    if($('#np-idea'))$('#np-idea').oninput=e=>NP.idea=e.target.value;
    const drop=$('.drop',m);if(drop){
     const up=document.createElement('input');up.type='file';up.accept='.txt,.md,.docx,.epub,.pdf';
     const choose=file=>{if(file){NP.uploads[st]=file;$('b',drop).textContent=file.name}};
     choose(NP.uploads[st]);up.onchange=()=>choose(up.files[0]);drop.onclick=()=>up.click();drop.ondrop=e=>{e.preventDefault();choose(e.dataTransfer.files[0])};drop.ondragover=e=>e.preventDefault();
    }
    $$('[data-x]', m).forEach(b => b.onclick = done);
    $$('[data-st]', m).forEach(b => b.onclick = () => { S.np = b.dataset.st; writeHash(); close(); newProjectModal(); });
    $$('[data-ty]', m).forEach(b => b.onclick = () => { NP.type = +b.dataset.ty; $$('[data-ty]', m).forEach(y => y.classList.toggle('on', y === b)); });
    $$('[data-md]', m).forEach(b => b.onclick = () => { NP.mode = b.dataset.md; $$('[data-md]', m).forEach(y => y.classList.toggle('on', y === b)); });
    $$('[data-ra]', m).forEach(b => b.onclick = () => { NP.ratio = +b.dataset.ra; $$('[data-ra]', m).forEach(y => y.classList.toggle('on', y === b)); syncSegs(m); });
    $('[data-ok]', m).onclick = () => { done(); if (st === 'idea') { resetStory41(); S.ses = 'idea'; S.sub = null; go({ view: 'wb', proj: 'idea', stage: 'script', agent: true }); } else toast(`原型演示：${STARTS[st].btn}`); };
    requestAnimationFrame(() => syncSegs(m));
  });
  sc.classList.add('np-scrim');
  sc.addEventListener('pointerdown', e => { if (e.target === sc) close0(); });
}

/* ---------- 全局设置 ---------- */
const SECS = [['general', 'sliders', '通用'], ['appearance', 'swatch', '外观'], ['providers', 'plug', '供应商'], ['agent', 'spark', 'Agent'], ['usage', 'chart', '用量与费用'], ['about', 'info', '关于']];
function settingsHTML() {
  const back = S.from === 'project' ? `<button class="btn btn-sm btn-soft set-back" id="set-back">${ic('back', 'i-xs')}回到《掌声寄存处》</button>` : '';
  return `<div class="page ${S.sb === 'b' ? 'with-top' : ''}">${S.sb === 'b' ? globalTopHTML() : ''}<div class="settings">
    <nav class="island set-nav"><div class="sn-h"><h2>设置</h2><span class="faint">全局 · 对所有项目生效</span></div>
      ${back}
      ${SECS.map(([k, i, t]) => `<button class="sn-i ${S.sec === k ? 'on' : ''}" data-sec="${k}" ${S.sec===k?'disabled aria-current="page"':''}>${ic(i, 'i-sm')}${t}${k===S.sec?'':k === 'providers' ? `<span class="sn-b">${configuredVendors()} 已配置</span>` : k === 'agent' ? `<span class="sn-b ${CONNS.some(c => c.st === 'expired') ? 'warn' : ''}">${CONNS.some(c => c.st === 'expired') ? '1 个登录失效' : CONNS.length}</span>` : ''}</button>`).join('')}
    </nav>
    <section class="set-main scroll"><div class="set-inner ${['providers','agent'].includes(S.sec)?'config-inner':''}">${setSection()}</div></section>
  </div></div>`;
}
function setSection() {
  if (S.sec === 'appearance') return `
    <header class="set-h"><h1>外观</h1><p class="muted">主题和动效会应用到整个工作台。</p></header>
    <section class="island set-card"><div class="sc-h"><b>主题</b></div>
      <div class="theme-opts">${[['light', '浅色', '雾灰底布 · 纯白浮岛'], ['dark', '深色', '曜黑底布 · 石墨浮岛'], ['system', '跟随系统', '随 macOS 自动切换']].map(([k, t, d]) => `<button class="to ${S.theme === k ? 'on' : ''}" data-th="${k}"><span class="to-prev ${k}"><i class="tp-rail"></i><i class="tp-isl"></i><i class="tp-isl b"></i><i class="tp-glass"></i></span><b>${t}</b><span class="faint">${d}</span></button>`).join('')}</div></section>
    <section class="island set-card"><div class="sc-h"><b>材质与动效</b></div>
      <div class="rows">
        <div class="row"><span><b>减少透明度</b><em>液态玻璃改为实色，适合低性能设备或对透明背景敏感的用户</em></span><button class="switch ${S.glass === 'reduced' ? 'on' : ''}" id="set-glass" aria-label="减少透明度"></button></div>
        <div class="row"><span><b>减弱动态效果</b><em>关闭会话形变等过渡，直接切换。系统已开启「减少动态效果」时自动生效</em></span><button class="switch ${reduceMotion() ? 'on' : ''}" id="set-rm" aria-label="减弱动态效果"></button></div>
      </div></section>`;
  if(S.sec==='providers')return providersSection();
  if(S.sec==='usage')return `<header class="set-h"><h1>用量与费用</h1><p class="muted">今天 · 所有项目 · 以供应商账单为准</p></header>
   <section class="island set-card"><div class="sc-h"><b>按量调用</b><span>现金参考费用</span></div><div class="rows"><div class="row"><span><b>火山方舟 · 标准 API</b><em>分镜图与设定图</em></span><b>¥1.20</b></div></div></section>
   <section class="island set-card"><div class="sc-h"><b>套餐包含</b><span>不计入现金参考费用</span></div><div class="row"><span><b>火山方舟 · Agent Plan</b><em>按目录价估算等价用量</em></span><b>约 ¥0.36</b></div></section>`;
  if (S.sec === 'agent') return agentConnSection();
  if(S.sec==='about')return `<header class="set-h"><h1>关于</h1></header><section class="island set-card"><div class="sc-h"><b>ArcReel Studio Glass</b><span class="faint">1.0.0 · 设计预览</span></div><p class="muted">和 Agent 一起编写脚本、准备资产、制作分镜与剪辑成片。</p></section>`;
  return `<header class="set-h"><h1>通用</h1></header>
    <section class="island set-card"><div class="form"><label><span class="field-label">实例名称</span><input class="input" value="ArcReel 工作室"></label><label><span class="field-label">界面语言</span><button class="select">简体中文</button></label><div class="row"><span><b>生成完成时通知</b><em>浏览器在后台时发送系统通知</em></span><button class="switch on" aria-label="生成完成时通知"></button></div></div></section>`;
}
/* ---------- Agent：以「连接」为中心（引擎 + 接入方式 + 默认选项） ---------- */
const CONN_ST = { ok: ['可用', 'ok'], expired: ['登录失效', 'err'], none: ['未登录', 'idle'] };
function connStatus(c) {
  if (c.meth === 'oauth') return c.st === 'ok' ? ['已登录', 'ok'] : CONN_ST[c.st];
  return CONN_ST[c.st];
}
function oauthFlowHTML(eng) {
  const e = ENGINES[eng], oa = S.oa || 'browser';
  const remoteNote = `<div class="oa-env ${S.remote ? 'remote' : ''}">${ic(S.remote ? 'cloud' : 'cpu', 'i-xs')}<span>${S.remote ? 'ArcReel 运行在远端服务器上：浏览器登录后回调到不了这台机器，改用设备码或粘贴回调地址' : 'ArcReel 运行在这台电脑上：直接在浏览器里授权'}</span><span class="faint">自动检测</span></div>`;
  if (oa === 'ok') return `<div class="oa ok">${ic('check', 'i-sm')}<span><b>已登录 · 个人账号 · ${eng === 'codex' ? 'Plus' : 'Max'}</b><em>已完成授权，可在下方保存。</em></span></div>`;
  if (oa === 'expired') return `<div class="oa err">${ic('alert', 'i-sm')}<span><b>登录失效</b><em>账号凭证过期或在别处退出了。重新登录不会影响已有会话的记录。</em></span><button class="btn btn-sm btn-primary" data-oa="browser">重新登录</button></div>`;
  if (!S.remote) {
    if (oa === 'wait') return `${remoteNote}<div class="oa wait"><i class="breath"></i><span><b>已在浏览器打开 ${e.n} 登录页</b><em>在浏览器里完成授权后，这里会自动更新。没有自动打开？</em></span><button class="btn btn-sm btn-ghost">${ic('copy', 'i-xs')}复制登录链接</button><button class="btn btn-sm btn-ghost" data-oa="browser">取消</button></div>`;
    return `${remoteNote}<div class="oa"><span><b>用 ${e.meth.oauth} 登录</b><em>会打开 ${e.n} 的官方登录页；ArcReel 不保存你的密码</em></span><button class="btn btn-primary" data-oa="wait">${ic('export', 'i-xs')}在浏览器中登录</button></div>`;
  }
  const tab = oa === 'paste' ? 'paste' : 'device';
  return `${remoteNote}
    <div class="seg seg-square oa-tabs"><button class="seg-btn ${tab === 'device' ? 'on' : ''}" data-oa="device">设备码</button><button class="seg-btn ${tab === 'paste' ? 'on' : ''}" data-oa="paste">粘贴回调地址</button></div>
    ${tab === 'device' ? `<div class="oa device"><span class="oa-code mono">WDJB-MJHT</span><span><b>在任意已登录浏览器的设备上打开登录页，输入这个设备码</b><em>确认后这里会自动更新 · 设备码 15 分钟内有效</em></span><div class="oa-act"><button class="btn btn-sm btn-soft">${ic('copy', 'i-xs')}复制登录链接</button><span class="faint"><i class="breath"></i>等待确认…</span></div></div>`
      : `<ol class="oa paste"><li><b>打开登录链接</b>，用你的 ${e.meth.oauth.replace(/（.*）/, '')} 账号登录 <button class="btn btn-sm btn-soft">${ic('copy', 'i-xs')}复制登录链接</button></li><li><b>登录后浏览器会跳到一个打不开的地址</b>，这是正常的。复制地址栏里的完整地址</li><li><b>粘贴到这里</b><div class="oa-in"><input class="input mono" placeholder="http://localhost:…/callback?code=…"><button class="btn btn-sm btn-primary" data-oa="ok">完成登录</button></div></li></ol>`}
    <p class="faint oa-note">${ic('info', 'i-xs')}可用哪一种由 ${e.n} 官方登录流程决定；ArcReel 只转交，不代持你的登录凭证</p>`;
}
function mountSettings() {
  if (S.sb === 'b') bindGlobalTop($('#main'));
  const bk = $('#set-back'); if (bk) bk.onclick = () => go({ view: S.returnTo || 'wb', from: null, oa: null,cn:null,cm:null, agent:!!S.wasAgent });
  $$('[data-sec]').forEach(b => b.onclick = () => go({ sec: b.dataset.sec, oa:null,cn:null,cm:null }));
  $$('[data-th]').forEach(b => b.onclick = () => { setTheme(b.dataset.th === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : b.dataset.th); renderMain(false); });
  const sg = $('#set-glass'); if (sg) sg.onclick = () => { S.glass = S.glass === 'reduced' ? 'std' : 'reduced'; applyTheme(); writeHash(); renderMain(false); renderReview(); };
  const rm = $('#set-rm'); if (rm) rm.onclick = () => { S.rm = !S.rm; applyTheme(); writeHash(); renderMain(false); renderReview(); };
  if(S.sec==='agent')mountAgents();
  if(S.sec==='providers')mountProviders();
  $$('.switch:not(#set-glass):not(#set-rm)').forEach(s => s.addEventListener('click', () => s.classList.toggle('on')));
  $$('.seg').forEach(sg => $$('.seg-btn', sg).forEach(x => { if (!x.onclick && !x.dataset.oa) x.onclick = () => { $$('.seg-btn', sg).forEach(y => y.classList.toggle('on', y === x)); syncSegs(sg.parentElement); }; }));
  $$('.np-o, .perm-o').forEach(x => x.onclick = () => { $$('.np-o, .perm-o', x.parentElement).forEach(y => y.classList.toggle('on', y === x)); });

}

/* ---------- 项目设置（项目内侧栏「项目设置」打开这里，不是全局设置） ----------
   分区与字段取自现有 ProjectSettingsPage：基础（画面比例、生成方式、时长与语速）· 风格 · 模型 · 配音 · 项目记忆 */
const PSECS = [['basics', 'sliders', '基础'], ['style', 'swatch', '风格'], ['models', 'cpu', '模型'], ['voice', 'mic', '配音'], ['memory', 'book', '项目记忆']];
function psettingsHTML() {
  return `<div class="psettings">
    <nav class="island set-nav"><div class="sn-h"><h2>项目设置</h2><span class="faint">仅应用于当前项目</span></div>
      ${PSECS.map(([k, i, t]) => `<button class="sn-i ${S.psec === k ? 'on' : ''}" data-psec="${k}" ${S.psec===k?'disabled aria-current="page"':''}>${ic(i, 'i-sm')}${t}</button>`).join('')}
    </nav>
    <section class="set-main scroll"><div class="set-inner">${psSection()}</div></section>
  </div>`;
}
function psSection() {
  if (S.psec === 'basics') return `<header class="set-h"><h1>基础</h1><p class="muted">项目名称、画面比例和节奏。</p></header>
    <section class="island set-card"><div class="form">
      <label><span class="field-label">项目名称</span><input class="input" value="掌声寄存处"></label>
      <div><span class="field-label">画面比例</span><div class="seg seg-square">${['9:16', '16:9', '1:1'].map((r, i) => `<button class="seg-btn ${i === 0 ? 'on' : ''}">${r}</button>`).join('')}</div><p class="faint sc-note">${ic('info', 'i-xs')}已生成的分镜图/视频仍为原比例，建议重新生成</p></div>
      <div class="row"><span><b>生成方式</b><em>创建项目时选定，整个项目按同一生成方式生成</em></span><span class="chip plain">${ic('lock', 'i-xs')}分镜图生视频</span></div>
    </div></section>
    <section class="island set-card"><div class="sc-h"><b>时长与语速</b></div><div class="rows">
      <div class="row"><span><b>默认分镜时长</b><em>新拆出的分镜用这个时长；具体档位由视频模型决定</em></span><div class="seg seg-square">${[4, 5, 6].map(d => `<button class="seg-btn ${d === 5 ? 'on' : ''}">${d}s</button>`).join('')}</div></div>
      <div class="row"><span><b>台词语速</b><em>用来提示「台词说不完」</em></span><div class="seg seg-square">${['偏慢', '正常', '偏快'].map(d => `<button class="seg-btn ${d === '正常' ? 'on' : ''}">${d}</button>`).join('')}</div></div>
    </div></section>`;
  if (S.psec === 'style') return `<header class="set-h"><h1>风格</h1><p class="muted">为项目选择一个风格模板，或上传一张风格参考图，两者只能选其一。</p></header>
    <section class="island set-card"><div class="style-pick">${[['电影写实', '35mm 胶片颗粒 · 暖调', true], ['国风水墨', '留白 · 淡彩'], ['日系动画', '赛璐璐 · 高饱和'], ['上传参考图', '用一张图定调']].map(([t, d, on]) => `<button class="np-o ${on ? 'on' : ''}"><b>${t}</b><span>${d}</span></button>`).join('')}</div></section>`;
  if (S.psec === 'models') return `<header class="set-h"><h1>模型</h1><p class="muted">本项目用哪些模型。没有单独设置的，跟随全局默认。</p></header>
    <section class="island set-card"><div class="rows">
      ${[['文本 · 写脚本与拆分镜', 'Gemini 2.5 Pro', '跟随全局'], ['图像 · 分镜图与设定图', 'Seedream 4.0', '本项目'], ['视频', S.vm ? 'Seedance 1.0 Pro' : null, '跟随全局'], ['配音', 'MiniMax Speech', '跟随全局']].map(([k, v, src]) => `<div class="row"><span><b>${k}</b><em>${v ? src : '还没有接入视频模型 · 不影响规划、分镜图和导出预演'}</em></span>${v ? `<button class="select">${v}</button>` : `<button class="btn btn-sm btn-soft" id="ps-novm">${ic('plug', 'i-xs')}去配置</button>`}</div>`).join('')}
    </div></section>`;
  if (S.psec === 'voice') return `<header class="set-h"><h1>配音</h1><p class="muted">旁白和角色台词的配音方式。</p></header>
    <section class="island set-card"><div class="rows">
      <div class="row"><span><b>旁白交付方式</b><em>旁白随视频一起生成，或单独合成配音</em></span><div class="seg seg-square"><button class="seg-btn on">单独配音</button><button class="seg-btn">随视频生成</button></div></div>
      <div class="row"><span><b>角色声音绑定方式</b><em>角色的声音跟着资产走，跨集一致</em></span><div class="seg seg-square"><button class="seg-btn on">按角色资产</button><button class="seg-btn">按分集</button></div></div>
    </div></section>`;
  return `<header class="set-h"><h1>项目记忆</h1><p class="muted">仅在本项目生效的 LLM Wiki 记忆，以纯 Markdown 随项目目录保存，删除后进入项目回收站。</p></header>
    <section class="island set-card"><div class="rows">${[['人物设定.md', 'Agent 写入 · 昨天'], ['画风与镜头偏好.md', '你写入 · 11 月 30 日'], ['分集节奏.md', 'Agent 写入 · 11 月 28 日']].map(([n, d]) => `<div class="row"><span><b class="mono">${n}</b><em>${d}</em></span><button class="btn btn-sm btn-ghost">打开</button></div>`).join('')}</div></section>
    <section class="island set-card"><div class="sc-h"><b>项目指令</b><span class="faint">以下文件经过手工修改，内置配置升级时会保留这些修改。</span></div><div class="rows"><div class="row"><span><b class="mono">.arcreel/agent/AGENTS.md</b><em>已自定义</em></span><button class="btn btn-sm btn-ghost">恢复内置</button></div></div></section>`;
}
function mountPSettings() {
  $$('[data-psec]').forEach(b => b.onclick = () => go({ psec: b.dataset.psec }));
  const nv = $('#ps-novm'); if (nv) nv.onclick = () => go({ view: 'settings', sec: 'providers', from: 'project' });
  $$('.psettings .seg').forEach(sg => $$('.seg-btn', sg).forEach(x => x.onclick = () => { $$('.seg-btn', sg).forEach(y => y.classList.toggle('on', y === x)); syncSegs(sg.parentElement); }));
  $$('.psettings .np-o').forEach(x => x.onclick = () => $$('.np-o', x.parentElement).forEach(y => y.classList.toggle('on', y === x)));
  requestAnimationFrame(() => syncSegs($('#main')));
}
