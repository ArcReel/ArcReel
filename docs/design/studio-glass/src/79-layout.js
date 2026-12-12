
const W = { side: 240, rail: 56, agent: 380, agentMin: 340, list: 240, listMin: 220, listN: 96, insp: 340, inspMin: 320, outline: 290, outlineMin: 260, gap: 8 };
const STAGE_MIN = { shots: 400, script: 440, assets: 420, edit: 400, idea: 440, psettings: 660 };
/* 剪辑页：素材库在中区里，同样有窄态；舞台下限指播放器 */
const BIN = { full: 220, narrow: 64 };
const LAYOUT = { side: 'full', sidePx: 240, agPx: 0, list: 'full', listPx: 0, insp: 'full', inspPx: 0, center: 0, steps: [], plan: null };
const remPx = () => parseFloat(getComputedStyle(document.documentElement).fontSize);
function stageKey() { if (S.view === 'psettings') return 'psettings'; if (S.proj === 'idea') return 'idea'; return S.stage; }
function hasInspector() {
  if (S.view !== 'wb'||(S.ep>1&&S.stage==='script')) return false;
  const k = stageKey();
  if (k === 'shots' || k === 'edit' || k === 'script') return true;
  if (k === 'assets') return !!S.asset;
  return false;
}
/* 只有剪辑页还有一个列：中区里的素材库。分镜页的镜头序列在舞台工具坞里 */
function hasList() { return S.view === 'wb' && stageKey() === 'edit'; }
function sideScheme() { return inProject() ? 'project' : 'none'; }

/* 计算一个布局方案（所有宽度为实际像素） */
function planLayout(opt = {}) {
  const f = remPx() / 14, vw = opt.vw ?? innerWidth;
  const px = v => v * f;
  const scheme = sideScheme();
  const agentOn = opt.agent ?? (inProject() && S.agent);
  const insp = hasInspector(), list = hasList();
  const k = stageKey();
  const inEdit = k === 'edit';
  const P = {
    side: scheme === 'none' ? 'none' : S.side === 'col' ? 'rail' : 'full',
    agent: agentOn ? 'pref' : 'off',
    list: list ? 'pref' : 'off',
    insp: insp ? 'pref' : 'off',
    steps: []
  };
  const pinnedFull = S.side === 'exp';
  const wSide = () => P.side === 'none' ? 0 : px(P.side === 'rail' ? W.rail : W.side);
  const prefA = S.aw != null ? S.aw * remPx() : px(W.agent), prefI = S.iw != null ? S.iw * remPx() : px(k === 'script' ? W.outline : W.insp), prefL = S.lw != null ? S.lw * remPx() : px(W.list);
  const minI = px(k === 'script' ? W.outlineMin : W.inspMin);
  const wAgent = () => P.agent === 'off' ? 0 : P.agent === 'min' ? Math.min(prefA, px(W.agentMin)) : Math.max(prefA, px(W.agentMin));
  const wList = () => {
    if (P.list === 'off') return 0;
    if (inEdit) return 0; // 剪辑素材库在中区里
    return P.list === 'narrow' ? px(W.listN) : P.list === 'min' ? Math.min(prefL, px(W.listMin)) : Math.max(prefL, px(W.listMin));
  };
  const wInsp = () => P.insp === 'off' || P.insp === 'drawer' ? 0 : P.insp === 'docked' ? minI : P.insp === 'min' ? Math.min(prefI, minI) : Math.max(prefI, minI);
  const wBin = () => !inEdit || P.list==='hidden' ? 0 : P.list === 'narrow' ? px(BIN.narrow) : px(BIN.full);
  const g = px(W.gap);
  const center = () => {
    const cols = [wSide(), wAgent()].filter(Boolean).length;          // 外层：侧栏、Agent 各带一个右间距
    const inner = [wList(), wInsp()].filter(Boolean).length;          // 工作台内部栏间距
    const binGap = inEdit && P.list !== 'off' && P.list!=='hidden' ? g : 0;
    return vw - 2 * g - wSide() - wAgent() - cols * g - wList() - wInsp() - inner * g - wBin() - binGap;
  };
  // 硬下限 hard 不可突破；16:9 项目的画面受宽度限制，分镜页再给一个期望宽度 560 来驱动让位
  // （1440 下先收侧栏：画面 440×248 → 624×351；1280 下让到 524 为止，不为它把检查器收成抽屉）
  const hard = px(STAGE_MIN[k] || 420);
  const min = k === 'shots' && !pinnedFull && S.ar === '16' ? Math.max(hard, px(560)) : hard;
  const steps = [
    { id: 'side', ok: () => P.side === 'full' && !pinnedFull, on: () => { P.side = 'rail'; } },
    { id: 'insp-min', ok: () => P.insp === 'pref', on: () => { P.insp = 'min'; } },
    { id: 'agent-min', ok: () => P.agent === 'pref', on: () => { P.agent = 'min'; } },
    { id: 'bin-narrow', ok: () => inEdit && P.list === 'pref', on: () => { P.list = 'narrow'; } },
    { id: 'side-forced', ok: () => P.side === 'full' && pinnedFull, on: () => { P.side = 'rail'; } },
    { id: 'insp-drawer', ok: () => (P.insp === 'min' || P.insp === 'pref') && (vw < 1280 || inEdit) && center() < hard, on: () => { P.insp = 'drawer'; } }
  ];
  const KEYS = ['side', 'agent', 'list', 'insp'];
  const snap = () => KEYS.map(k => P[k]);
  const restore = v => KEYS.forEach((k, i) => { P[k] = v[i]; });
  if (scheme !== 'none' && !(S.view === 'lobby' || S.view === 'settings')) {
    const base = snap();
    let done = [];
    for (const st of steps) { if (center() >= min) break; if (st.ok()) { st.on(); done.push(st); } }
    // 余量回收：从倒数第二步往前，试着去掉一步（从初始状态重放其余步骤）；舞台仍够就采用，否则整体还原
    for (let i = done.length - 2; i >= 0; i--) {
      const keep = snap(), trial = done.filter((_, j) => j !== i);
      restore(base); trial.forEach(st => st.on());
      if (center() >= min) done = trial; else restore(keep);
    }
    P.steps = done.map(s => s.id);
  } else if (scheme === 'global' && vw < 1180 && !pinnedFull) { P.side = 'rail'; }
  if (P.insp==='drawer' && S.drawer) {
    P.insp='docked'; P.side='rail'; P.agent=agentOn?'min':'off';
    if(inEdit) P.list='hidden';
    P.steps.push('details-open');
  }
  // 剪辑页：素材库只有在确实被让位时才窄态（list-narrow 步）
  return { ...P, sidePx: Math.round(wSide()), agPx: Math.round(wAgent()), listPx: Math.round(wList()), inspPx: Math.round(wInsp()), binPx: Math.round(wBin()), center: Math.round(center()), min: Math.round(hard), want: Math.round(min), gap: g };
}
function applyPlan(L) {
  Object.assign(LAYOUT, { side: L.side, sidePx: L.sidePx, agPx: L.agPx, list: L.list, listPx: L.listPx, insp: L.insp, inspPx: L.inspPx, center: L.center, steps: L.steps, plan: L });
  const app = $('#app'), g = L.gap;
  app.style.setProperty('--side-col', L.side === 'none' ? '0px' : (L.sidePx + g) + 'px');
  app.style.setProperty('--side-now', L.sidePx + 'px');
  app.style.setProperty('--ag-col', L.agPx ? (L.agPx + g) + 'px' : '0px');
  app.style.setProperty('--ag-now', (L.agPx || LAYOUT.lastAg || 0) + 'px');
  if (L.agPx) LAYOUT.lastAg = L.agPx;
  app.dataset.side = L.side; app.dataset.agent = L.agPx ? '1' : '0';
  $('#side')?.classList.toggle('col', L.side === 'rail');
  // 侧栏先于布局渲染：形态变了（展开 ↔ 图标栏）就按新形态重渲，图标栏才有带文字的会话状态
  if ($('#side') && !$('#side').hidden && LAYOUT.sideCol !== undefined && LAYOUT.sideCol !== (L.side === 'rail')) renderSide();
  const body = $('#wb-body'); if (!body) return;
  body.dataset.list = L.list; body.dataset.insp = L.insp;
  const cols = [];
  if (L.listPx) cols.push(L.listPx + 'px');
  cols.push('minmax(0, 1fr)');
  if (L.inspPx) cols.push(L.inspPx + 'px');
  body.style.setProperty('--cols', cols.join(' '));
  body.style.setProperty('--bin-plan', L.binPx + 'px');
  const pi = $('#pane-insp'); if (pi) { pi.hidden = !(L.inspPx || (L.insp === 'drawer' && S.drawer)); pi.classList.toggle('as-drawer', L.insp === 'drawer'); }
  const bn = $('#bin'); if (bn) bn.classList.toggle('narrow', L.list === 'narrow');
  const dt = $('#drawer-tog'); if (dt) {dt.hidden=L.insp!=='drawer';dt.setAttribute('aria-expanded',L.insp==='docked');}
  const dx=$('#drawer-close'); if(dx){dx.hidden=L.insp!=='docked';dx.onclick=()=>setDrawer(false);}
}
function layout() {
  const L = planLayout();
  applyPlan(L);
  return L;
}
let _lt = 0;
addEventListener('resize', () => { cancelAnimationFrame(_lt); _lt = requestAnimationFrame(() => { layout(); syncSegs(); if (S.view === 'wb' && S.stage === 'shots') renderStrip(); if (S.view === 'wb' && S.stage === 'edit') { renderTimeline(); renderPlayer(true); renderBin(); } renderSide(); }); });

/* ---------- 拖动栏宽（写回 rem，存入 hash；不能拖到下限以下） ---------- */
function bindResizers(root = document) {
  $$('.rz', root).forEach(h => {
    h.onpointerdown = e => {
      e.preventDefault(); h.setPointerCapture(e.pointerId); h.classList.add('drag'); document.body.classList.add('resizing');
      const key = h.dataset.rz, r = remPx(), f = r / 14, x0 = e.clientX;
      const start = (key === 'aw' ? LAYOUT.agPx : key === 'iw' ? LAYOUT.inspPx : LAYOUT.listPx) / r;
      const dir = key === 'iw' ? -1 : 1;
      const lim = { aw: [W.agentMin, 520], iw: [W.inspMin, 480], lw: [W.listMin, 360] }[key].map(v => v * f / r);
      h.onpointermove = ev => {
        S[key] = clamp(start + dir * (ev.clientX - x0) / r, lim[0], lim[1]);
        layout();
        if (S.stage === 'edit') { renderTimeline(); renderPlayer(true); }
      };
      h.onpointerup = () => { h.classList.remove('drag'); document.body.classList.remove('resizing'); h.onpointermove = null; writeHash(); syncSegs(); };
    };
    h.ondblclick = () => { S[h.dataset.rz] = null; writeHash(); layout(); };
  });
}

/* =====================================================================
   泡泡 ↔ 面板形变：一个进度 p 同时驱动「Agent 列宽」和「玻璃幽灵」的位置与圆角。
   展开：泡泡放大成面板（列同步变宽，其余栏重排，不覆盖舞台）；收起：面板缩回泡泡。
   减少动态效果时直接切换，只保留 120ms 淡入。
   demo=morph&mt=0.4 会停在 40% 处，供截图看中间帧。
   ===================================================================== */
const MORPH = { busy: false, dur: 420 };
const easeIO = t => t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
function bubbleRect() {
  if(!SIDE.ses || !$(`#side [data-ses="${S.ses}"]`)) { SIDE.ses=true; renderSide(); }
  const b=$(`#side [data-ses="${S.ses}"]`);
  if(!b) return null;
  b.scrollIntoView({block:'nearest',behavior:'instant'});
  return b.getBoundingClientRect();
}
function revealSession(){
  const r=bubbleRect(), col=$('#agentcol'), a=col.getBoundingClientRect();
  if(!r) return;
  const origin=`0px ${r.y+r.height/2-a.y}px`;
  col.animate([{clipPath:`circle(18px at ${origin})`,opacity:.45},{clipPath:`circle(130% at ${origin})`,opacity:1}],{duration:315,easing:'ease-out'});
}
function morphAgent(open, opt = {}) {
  if (MORPH.busy && !opt.force) return;
  const L0 = planLayout({ agent: !open }), L1 = planLayout({ agent: open });
  const g = L1.gap;
  let b0 = bubbleRect();
  // 关合时预量最终侧栏中同一行的矩形，避免图标栏变宽时落到空白。
  if(!open && L0.side!==L1.side) { applyPlan(L1); b0=bubbleRect(); applyPlan(L0); }
  MORPH.anchor=b0 && {key:S.ses,x:b0.left,y:b0.top,w:b0.width,h:b0.height};
  const finish = () => {
    S.agent = open; writeHash();
    applyPlan(L1); renderAgentCol(); renderSide(); refreshTop?.();
    if (S.view === 'wb') { if (S.stage === 'shots') renderStage(); if (S.stage === 'edit') { renderTimeline(); renderPlayer(true); renderBin(); } }
    requestAnimationFrame(() => syncSegs());
    if (!open) { const target=bubbleRect(); const el=$(`#side [data-ses="${S.ses}"]`); if(target && el){ el.focus({preventScroll:true}); if(!reduceMotion()) el.animate([{background:'var(--brand-soft)'},{background:'transparent'}],{duration:550}); } }
    MORPH.busy = false;
    if (open) setTimeout(() => $('#ag-in')?.focus({ preventScroll: true }), 30);
  };
  if (reduceMotion() || !b0) {
    finish();
    const col = $('#agentcol'); if (col && open) { col.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 120 }); }
    return;
  }
  MORPH.busy = true;
  // 面板最终矩形：侧栏右侧、通高
  const top = g, h = innerHeight - 2 * g;
  const panelRect = (sidePx, agPx) => ({ x: g + (sidePx ? sidePx + g : 0), y: top, w: agPx, h });
  const ghost = document.createElement('div'); ghost.className = 'morph-ghost glass'; ghost.innerHTML = `<span class="orb">${ic('spark')}</span>`;
  ghost.dataset.session=S.ses;
  document.body.appendChild(ghost);
  const col = $('#agentcol');
  if (open) { S.agent = true; renderAgentCol(); col.classList.add('morphing'); }
  else { col.classList.add('morphing'); }
  // 列表等离散状态：展开时先切到目标态（它在变窄），收起时最后再切
  if (open) { const b = $('#wb-body'); if (b) b.dataset.list = L1.list;  }
  const lerp = (a, b, t) => a + (b - a) * t;
  const r0p = panelRect(L0.sidePx, L0.agPx);
  const from = open ? { x: b0.left, y: b0.top, w: b0.width, h: b0.height, r: b0.height / 2 } : { ...r0p, r: 18 };
  const step = p => {
    const e = easeIO(p);
    // 列宽
    const app = $('#app');
    const sidePx = lerp(L0.sidePx, L1.sidePx, e), agPx = lerp(L0.agPx, L1.agPx, e);
    app.style.setProperty('--side-col', (L1.side === 'none' && L0.side === 'none') ? '0px' : (sidePx + g) + 'px');
    app.style.setProperty('--side-now', sidePx + 'px');
    app.style.setProperty('--ag-col', agPx > .5 ? (agPx + g) + 'px' : '0px');
    app.style.setProperty('--ag-now', Math.max(agPx, 1) + 'px');
    if(L0.side!==L1.side) { const next=sidePx < 158 ? 'rail':'full'; if(LAYOUT.side!==next) {LAYOUT.side=next; renderSide();} }
    const body = $('#wb-body');
    if (body) {
      const lp = lerp(L0.listPx, L1.listPx, e), ip = lerp(L0.inspPx, L1.inspPx, e);
      const cols = []; if (L0.listPx || L1.listPx) cols.push(lp + 'px'); cols.push('minmax(0, 1fr)'); if (L0.inspPx || L1.inspPx) cols.push(ip + 'px');
      body.style.setProperty('--cols', cols.join(' '));
    }
    // 幽灵：展开时从泡泡长到（正在变宽的）面板；收起时从面板缩回（可能正在移动的）泡泡
    const live = panelRect(sidePx, Math.max(agPx, 1));
    let A, B;
    if (open) { A = from; B = { ...live, r: 18 }; }
    else { A = { ...from, x: live.x }; const br = b0; B = br ? { x: br.left, y: br.top, w: br.width, h: br.height, r: br.height / 2 } : from; }
    const x = lerp(A.x, B.x, e), y = lerp(A.y, B.y, e), w = lerp(A.w, B.w, e), hh = lerp(A.h, B.h, e), rr = lerp(A.r, B.r, e);
    Object.assign(ghost.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: hh + 'px', borderRadius: rr + 'px' });
    ghost.style.setProperty('--p', (open ? e : 1 - e).toFixed(3));
    col.style.opacity = open ? Math.max(0, (e - .72) / .28).toFixed(3) : Math.max(0, 1 - e / .25).toFixed(3);
  };
  if (opt.pauseAt != null) { step(opt.pauseAt); ghost.dataset.paused = '1'; MORPH.busy = false; return; }
  const t0 = performance.now();
  const tick = now => {
    const p = Math.min(1, (now - t0) / MORPH.dur);
    step(p);
    if (p < 1) requestAnimationFrame(tick);
    else { ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 140 }).onfinish = () => ghost.remove(); col.classList.remove('morphing'); col.style.opacity = ''; if (!open) S.agent = false; finish(); }
  };
  requestAnimationFrame(tick);
}
function toggleAgent(force) {
  const v = typeof force === 'boolean' ? force : !S.agent;
  if (!inProject() || v === S.agent) { if (v && S.agent) $('#ag-in')?.focus({ preventScroll: true }); return; }
  morphAgent(v);
}
