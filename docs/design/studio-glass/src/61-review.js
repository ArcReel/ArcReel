
const VIEWS = [
  ['大厅', { view: 'lobby', proj: 'main' }], ['① 脚本', { view: 'wb', proj: 'main', stage: 'script' }], ['② 资产', { view: 'wb', proj: 'main', stage: 'assets' }],
  ['③ 分镜', { view: 'wb', proj: 'main', stage: 'shots' }], ['③ 多选批量', { view: 'wb', proj: 'main', stage: 'shots', grid:true, pick: true, picked: 's3,s4,s6' }],
  ['④ 剪辑', { view: 'wb', proj: 'main', stage: 'edit' }], ['一句灵感', { view: 'wb', proj: 'idea', stage: 'script', agent: true, ses: 'idea' }],
  ['48 集定位', {view:'wb',proj:'main',stage:'script',ep:27,demo:'episodes',agent:true,reader:false}], ['项目设置', { view: 'psettings', proj: 'main' }], ['设置 · Agent', { view: 'settings', sec: 'agent' }], ['设置 · 供应商', { view: 'settings', sec: 'providers' }], ['设置 · 外观', { view: 'settings', sec: 'appearance' }]
];
const SES_DEMO = [['run', '运行中'], ['approve', '等你确认'], ['sub1', '子会话（审阅）'], ['done', '自动写入 + 冲突'], ['fail', '失败'], ['idle', '空闲'], ['new', '新会话'], ['setup', '首次使用']];
const OA_DEMO = [['browser', '本机 · 浏览器授权'], ['wait', '本机 · 等待授权'], ['device', '远端 · 设备码'], ['paste', '远端 · 粘贴回调'], ['ok', '已登录'], ['expired', '登录失效']];
function viewKey() { if(S.demo==='episodes'&&S.ep>1&&S.view==='wb')return 'episodes'; return S.view === 'settings' ? 'settings-' + S.sec : S.view !== 'wb' ? S.view : S.proj === 'idea' ? 'idea' : S.stage + (S.pick ? '-pick' : ''); }
const keyOf = pt => pt.demo==='episodes'?'episodes':pt.view === 'settings' ? 'settings-' + pt.sec : pt.view !== 'wb' ? pt.view : pt.proj === 'idea' ? 'idea' : pt.stage + (pt.pick ? '-pick' : '');
function renderReview() {
  const cap = $('#review-cap'); if (!cap) return;
  if (!S.chrome) { cap.innerHTML = ''; $('#review-panel')?.remove(); return; }
  const tip = S.sb === 'b' && !inProject() ? 'bottom' : 'right';
  cap.innerHTML = `<div class="review">
    <button class="rbtn rv-only ${S.review?'on':''}" id="rv-open" data-tip="打开原型评审工具" data-tip-side="${tip}" aria-label="原型评审工具">${ic('panel','i-xs')}<span>评审</span><small>V7</small></button></div>`;
  $('#rv-open').onclick = () => { S.review = !S.review; writeHash(); renderReview(); };
  renderReviewPanel();
}
function lightLogoReport(d) {
  const hex = shiftL(LOGO_LIGHT_BASE, d);
  const r = (bg) => contrast(hex, bg).toFixed(2);
  return { hex, ink: r('#111827'), white: r('#FFFFFF'), canvas: r('#ECEEF1') };
}
function renderReviewPanel() {
  let p = $('#review-panel');
  if (!S.review || !S.chrome) { p?.remove(); return; }
  if (!p) { p = document.createElement('aside'); p.id = 'review-panel'; p.className = 'rv-panel glass scroll'; document.body.appendChild(p); }
  const vk = viewKey();
  const lg = lightLogoReport(S.lgl);
  const ses = S.sub || S.ses;
  p.innerHTML = `
    <div class="rv-head"><div><b>原型评审</b><span>Studio Glass · V7</span></div><button class="btn btn-icon btn-sm btn-ghost" id="rv-close" aria-label="关闭">${ic('x', 'i-sm')}</button></div>
    <p class="faint rv-note">金额、模型名与目录数据均为演示值。</p>
    <div class="rv-sec"><div class="rv-lbl">视图</div><div class="rv-views">${VIEWS.map(([t, pt], i) => `<button class="rv-v ${keyOf(pt) === vk ? 'on' : ''}" data-i="${i}">${t}</button>`).join('')}</div></div>
    <div class="rv-sec"><div class="rv-lbl">Agent</div>
      <div class="rv-views">${SES_DEMO.map(([k, t]) => `<button class="rv-v ${ses === k && S.agent ? 'on' : ''}" data-ses="${k}">${t}</button>`).join('')}</div>
      <div class="rv-views" style="margin-top:6px"><button class="rv-v ${!S.agent ? 'on' : ''}" data-agent="0">收回会话行</button><button class="rv-v" data-mt="0.4">形变中间帧 40%</button></div></div>
    <div class="rv-sec"><div class="rv-lbl">镜头序列 <span class="faint">胶片条与网格</span></div>
      <div class="rv-views"><button class="rv-v ${!S.n ? 'on' : ''}" data-n="0">9 个镜头</button><button class="rv-v ${S.n ? 'on' : ''}" data-n="32">32 个镜头</button>
        <button class="rv-v ${S.ar !== '16' ? 'on' : ''}" data-ar="9">9:16</button><button class="rv-v ${S.ar === '16' ? 'on' : ''}" data-ar="16">16:9</button>
        <button class="rv-v ${S.grid ? 'on' : ''}" data-grid>网格浮层</button></div></div>
    <div class="rv-sec"><div class="rv-lbl">视频模型 <span class="faint">预演与导出</span></div>
      <div class="seg" id="rv-vm"><button class="seg-btn ${S.vm ? 'on' : ''}" data-vm="1">已配置</button><button class="seg-btn ${!S.vm ? 'on' : ''}" data-vm="0">未配置</button></div>
      <div class="rv-lbl" style="margin-top:8px">脚本生成</div>
      <div class="rv-views">${[['full', '完整'], ['stream', '生成中'], ['cut', '中断']].map(([k, t]) => `<button class="rv-v ${S.sst === k && S.stage === 'script' ? 'on' : ''}" data-sst="${k}">${t}</button>`).join('')}</div></div>
    <div class="rv-sec"><div class="rv-lbl">Agent · OAuth 状态</div>
      <div class="rv-views">${OA_DEMO.map(([k, t]) => `<button class="rv-v ${S.oa === k && S.cn ? 'on' : ''}" data-oa="${k}">${t}</button>`).join('')}</div></div>
    <div class="rv-sec"><div class="rv-lbl">主题与系统设置</div>
      <div class="seg" id="rv-seg"><button class="seg-btn ${S.theme === 'light' ? 'on' : ''}" data-t="light">${ic('sun', 'i-xs')}浅色</button><button class="seg-btn ${S.theme === 'dark' ? 'on' : ''}" data-t="dark">${ic('moon', 'i-xs')}深色</button></div>
      <label class="rv-tg"><span>减少透明度</span><button class="switch ${S.glass === 'reduced' ? 'on' : ''}" id="rv-glass" aria-label="减少透明度"></button></label>
      <label class="rv-tg"><span>减少动态效果${matchMedia('(prefers-reduced-motion: reduce)').matches ? '（系统已开启）' : ''}</span><button class="switch ${reduceMotion() ? 'on' : ''}" id="rv-rm" aria-label="减少动态效果"></button></label>
      <label class="rv-tg"><span>白标演示（品牌色与 logo 一起覆盖）</span><button class="switch ${S.wl ? 'on' : ''}" id="rv-wl" aria-label="白标演示"></button></label>
      <label class="rv-tg"><span><b>标出依赖新增后端的元素</b></span><button class="switch ${S.ann ? 'on' : ''}" id="rv-ann" aria-label="标出依赖新增后端的元素"></button></label>
      ${S.ann ? `<p class="faint rv-note" id="rv-ann-n">当前页面有 <b>${$$('[data-needs]').length}</b> 处虚线框；悬停看依赖说明</p>` : ''}
    </div>
    <div class="rv-sec"><div class="rv-lbl">浅色 logo 胶片条 <span class="faint">基于 #0E8F9C 提亮 · 深色已定 #2EA8B5</span></div>
      <label class="rv-tg"><span style="white-space:nowrap">明度 <b class="mono" id="lgl-v">${S.lgl >= 0 ? '+' : ''}${S.lgl}</b></span><input type="range" class="range" id="lgl" min="0" max="10" step="1" value="${S.lgl}" aria-label="浅色 logo 明度"></label>
      <div class="lgl-ticks">${Array.from({ length: 11 }, (_, i) => `<span class="${i === LOGO_LIGHT_REC ? 'rec' : ''}">${i === LOGO_LIGHT_REC ? '推荐' : ''}</span>`).join('')}</div>
      <div class="lgd-prev lgl-prev" data-theme="light">${[16, 22, 32].map(n => `<span class="lgd-sz" style="--s:${n}px">${logoStatic('')}<em>${n}</em></span>`).join('')}<span class="lgl-on-canvas">${logoStatic('')}<em>底布</em></span></div>
      <dl class="lgl-cr"><dt>色值</dt><dd class="mono" id="lgl-hex">${lg.hex}</dd><dt>对「A」墨色</dt><dd class="mono" id="lgl-ink">${lg.ink}:1</dd><dt>对白色浮岛</dt><dd class="mono" id="lgl-w">${lg.white}:1</dd><dt>对底布</dt><dd class="mono" id="lgl-c">${lg.canvas}:1</dd></dl>
      <p class="faint rv-note">推荐 <b class="mono">+${LOGO_LIGHT_REC} · ${shiftL(LOGO_LIGHT_BASE, LOGO_LIGHT_REC)}</b>：胶片条与「A」拉开到 5.6:1，小尺寸不粘连；对白色浮岛仍有 3.15:1（图形 ≥3:1）。再亮对白就跌破 3:1。浅色顶栏上还要核对字标与底布的对比度。</p>
    </div>
    <div class="rv-sec rv-foot">
      <span class="mono faint" id="rv-vp"></span>
      <button class="btn btn-sm btn-soft" id="rv-copy">${ic('link', 'i-xs')}复制定位链接</button>
    </div>`;
  updateVP();
  $('#rv-close', p).onclick = () => { S.review = false; writeHash(); renderReview(); };
  $$('[data-i]', p).forEach(v => v.onclick = () => { const pt = { ...VIEWS[+v.dataset.i][1] }; if (!('pick' in pt)) pt.pick = false; if(S.demo==='episodes'&&!pt.ep){pt.ep=1;pt.demo=null;} if (pt.proj === 'main' && S.ses === 'idea') pt.ses = 'run'; go(pt); });
  $$('[data-n]', p).forEach(v => v.onclick = () => { S.ep=1; S.n = +v.dataset.n || null; S.view = 'wb'; S.stage = 'shots'; S.shot = 's1'; writeHash(); location.reload(); });
  $$('[data-ar]', p).forEach(v => v.onclick = () => { S.ar = v.dataset.ar; applyTheme(); writeHash(); if (S.view === 'wb' && S.stage === 'shots') { renderStage(); if (S.grid) renderGrid(); } else go({ view: 'wb', proj: 'main', stage: 'shots' }); renderReview(); });
  $$('[data-grid]', p).forEach(v => v.onclick = () => { if (!(S.view === 'wb' && S.stage === 'shots')) go({ view: 'wb', proj: 'main', stage: 'shots' }); S.grid ? closeGrid() : openGrid(); renderReview(); });
  $$('[data-ses]', p).forEach(v => v.onclick = () => {
    const k = v.dataset.ses, sub = k === 'sub1';
    if (S.proj === 'idea' || !inProject()) { S.ses = sub ? 'run' : k; S.sub = sub ? 'sub1' : null; go({ view: 'wb', proj: 'main', stage: S.proj === 'idea' ? 'shots' : S.stage, agent: true }); }
    else if (sub) openSession('run', null, 'sub1'); else openSession(k);
    renderReview();
  });
  $$('[data-agent]', p).forEach(v => v.onclick = () => { if (inProject()) toggleAgent(false); });
  $$('[data-mt]', p).forEach(v => v.onclick = () => { if (!inProject()) return; S.agent = false; applyPlan(planLayout({ agent: false })); renderAgentCol(); renderSide(); morphAgent(true, { pauseAt: +v.dataset.mt }); });
  $$('#rv-vm .seg-btn', p).forEach(v => v.onclick = () => { S.vm = v.dataset.vm === '1'; writeHash(); renderSide(); renderMain(false); renderReview(); });
  $$('[data-sst]', p).forEach(v => v.onclick = () => go({ view: 'wb', proj: 'main', stage: 'script', sst: v.dataset.sst }));
  $$('[data-oa]', p).forEach(v => v.onclick = () => {
    const k = v.dataset.oa;
    S.remote = k === 'device' || k === 'paste';
    S.cn = S.cn || 'cc'; S.cm = 'oauth'; S.oa = k;
    if (S.view !== 'settings' || S.sec !== 'agent') go({ view: 'settings', sec: 'agent' }); else { writeHash(); $$('.cn-scrim').forEach(x => x.remove()); renderMain(false); }
    renderReview();
  });
  $$('#rv-seg .seg-btn', p).forEach(v => v.onclick = () => setTheme(v.dataset.t));
  $('#rv-glass', p).onclick = () => { S.glass = S.glass === 'reduced' ? 'std' : 'reduced'; applyTheme(); writeHash(); renderReview(); };
  $('#rv-rm', p).onclick = () => { S.rm = !S.rm; applyTheme(); writeHash(); renderReview(); };
  $('#rv-wl', p).onclick = () => { S.wl = !S.wl; applyTheme(); writeHash(); renderSide(); renderMain(false); renderReview(); renderTokens(); };
  $('#rv-ann', p).onclick = () => { S.ann = !S.ann; applyTheme(); writeHash(); renderReview(); };
  const sl = $('#lgl', p);
  sl.style.setProperty('--p', S.lgl * 10 + '%');
  sl.oninput = e => {
    S.lgl = +e.target.value; sl.style.setProperty('--p', S.lgl * 10 + '%');
    applyTheme(); writeHash();
    const r = lightLogoReport(S.lgl);
    $('#lgl-v', p).textContent = '+' + S.lgl; $('#lgl-hex', p).textContent = r.hex; $('#lgl-ink', p).textContent = r.ink + ':1'; $('#lgl-w', p).textContent = r.white + ':1'; $('#lgl-c', p).textContent = r.canvas + ':1';
    $('#lgl-w', p).classList.toggle('bad', +r.white < 3);
    renderTokens();
  };
  $('#lgl-w', p).classList.toggle('bad', +lg.white < 3);
  $('#rv-copy', p).onclick = () => { navigator.clipboard?.writeText(location.href); toast('已复制当前状态链接'); };
  requestAnimationFrame(() => syncSegs(p));
}
function updateVP() {
  const v = $('#rv-vp'); if (!v) return;
  const L = LAYOUT;
  const parts = [`${innerWidth}×${innerHeight}`];
  if (inProject()) parts.push(`侧栏 ${Math.round(L.sidePx)} · Agent ${Math.round(L.agPx)} · 清单 ${Math.round(L.listPx)} · 舞台 ${Math.round(L.center)} · 检查器 ${Math.round(L.inspPx)}`);
  if (L.steps?.length) parts.push('让位：' + L.steps.join(' → '));
  v.innerHTML = parts.join('<br>');
}
addEventListener('resize', () => requestAnimationFrame(updateVP));

/* ---------- Token 面板 ---------- */
function renderTokens() {
  let p = $('#tokens-panel');
  if (!S.tokens) { p?.remove(); return; }
  if (!p) { p = document.createElement('aside'); p.id = 'tokens-panel'; p.className = 'tk-panel island scroll'; document.body.appendChild(p); }
  const cs = getComputedStyle(document.documentElement);
  const v = n => cs.getPropertyValue(n).trim();
  const sw = (n, label) => `<div class="tk-sw"><i style="background:var(${n})"></i><div><b>${label}</b><code>${n}</code></div><span class="mono">${v(n).replace(/\s+/g, ' ').slice(0, 26)}</span></div>`;
  p.innerHTML = `
    <div class="tk-head"><div><b>Design Tokens</b><span>${S.theme === 'light' ? '浅色' : '深色'} · ${S.wl ? '白标演示' : '弧光青'}</span></div><button class="btn btn-icon btn-sm btn-ghost" id="tk-close" aria-label="关闭">${ic('x', 'i-sm')}</button></div>
    <div class="tk-sec"><div class="tk-lbl">材质三层</div>
      <div class="tk-mat">
        <div class="tk-layer z1"><span>Z1 底布</span><em>canvas</em></div>
        <div class="tk-layer z2 island"><span>Z2 实体浮岛</span><em>island · 不透明，承载阅读与编辑；Agent 面板、检查器都在这一层</em></div>
        <div class="tk-layer z3 glass"><span>Z3 液态玻璃</span><em>glass · 顶栏、工具坞、弹层、画面角标，以及收起的 Agent 泡泡</em></div>
      </div>
    </div>
    <div class="tk-sec"><div class="tk-lbl">品牌（浅 / 深一对，白标整体覆盖）</div>${sw('--brand', '品牌主色')}${sw('--brand-ink', '品牌上文字')}${sw('--brand-text', '品牌文字色')}${sw('--brand-soft', '品牌浅底')}${sw('--logo-mark', 'logo 胶片条')}${sw('--logo-ink', 'logo「A」')}</div>
    <div class="tk-sec"><div class="tk-lbl">中性</div>${sw('--canvas', '底布')}${sw('--island', '浮岛')}${sw('--well', '输入井')}${sw('--line', '分隔线')}${sw('--ink', '主文字')}${sw('--ink-2', '次文字')}${sw('--ink-3', '辅助文字')}</div>
    <div class="tk-sec"><div class="tk-lbl">状态（固定，不随品牌）</div>${sw('--ok', '就绪')}${sw('--brand-text', '生成中 / 运行中（品牌色）')}${sw('--warn', '描述已改 / 等你确认')}${sw('--err', '失败')}</div>
    <div class="tk-sec"><div class="tk-lbl">列宽预算</div><div class="tk-motion"><code>下限</code><span>侧栏 240 / 图标栏 56 · Agent 340–380 · 清单 220（窄 96）· 舞台 ≥400 · 检查器 320 · 间距 8</span><code>让位顺序</code><span>侧栏→图标栏 → 清单到下限 → 检查器到下限 → Agent 到下限 → 清单窄态 → 侧栏强制图标栏</span><code>Agent</code><span>永远是网格里的一列，不浮层覆盖舞台</span></div></div>`;
  $('#tk-close', p).onclick = () => { S.tokens = false; writeHash(); renderReview(); renderTokens(); };
}

document.addEventListener('keydown', e => {
  if (e.target.closest('input, textarea, [contenteditable]')) return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === 't' || e.key === 'T') setTheme(S.theme === 'light' ? 'dark' : 'light');
  if (e.key === 'k' || e.key === 'K') { S.tokens = !S.tokens; writeHash(); renderReview(); renderTokens(); }
});
