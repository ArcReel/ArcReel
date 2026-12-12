const VERSIONS = {
  s1: [{ v: 1, f: 'saturate(.55) brightness(.92)', t: '昨天 22:10', note: '初版' }, { v: 2, f: 'sepia(.25) contrast(1.05)', t: '今天 10:42', note: '暖调加重' }, { v: 3, f: 'none', t: '12 分钟前', note: '当前' }],
  s2: [{ v: 1, f: 'brightness(.85)', t: '昨天 22:14', note: '初版' }, { v: 2, f: 'none', t: '今天 10:50', note: '当前' }]
};
const versionsOf = s => VERSIONS[s.k] || (s.ver ? Array.from({ length: s.ver }, (_, i) => ({ v: i + 1, f: i === s.ver - 1 ? 'none' : 'saturate(.6)', t: i === s.ver - 1 ? '刚刚' : '今天', note: i === s.ver - 1 ? '当前' : '' })) : []);
const FILTERS = [['all', '全部', () => true], ['attn', '需要关注', needsAttention], ['todo', '待生成', s => s.st === 'todo' || s.st === 'run'], ['ready', '有分镜图', s => hasImg(s) && !s.stale]];
function filtered() { const f = FILTERS.find(x => x[0] === S.filter) || FILTERS[0]; return SHOTS.filter(f[2]); }
const totalDur = () => SHOTS.reduce((a, s) => a + s.dur, 0);
const pickedSet = () => new Set((S.picked || '').split(',').filter(Boolean));
const setPicked = set => { S.picked = SHOTS.filter(s => set.has(s.k)).map(s => s.k).join(','); S.pick = true; writeHash(); };

function shotsHTML() {
  return { center: `<section class="stage" id="stage"></section>`, insp: `<div class="inspector" id="inspector"></div>` };
}
function mountShots() { renderStage(); renderInspector(); if (S.grid) openGrid(true); }

/* ---------- 胶片单元（共用） ----------
   角标：右上状态点（失败红 / 描述已改琥珀 / 排队灰圈）、底部进度条（生成中）、
        左上 Agent 角标（正在处理：品牌色 / 等你确认：琥珀）、外圈高亮跟随 Agent 标记；多选时整格染色并打勾 */
function fsCell(s, o = {}) {
  const [t, c] = stOf(s);
  const m = agentMarks()[s.k];
  const choosing=S.pick && o.size==="grid", picked=choosing && o.picked?.has(s.k);
  const id = idOf(s.k);
  const tip = `${id} · ${esc(s.title)} · ${t}${m ? ' · ' + m[1] : ''}${s.st === 'video' ? ' · 有视频' : ''}`;
  const dot = s.st === 'fail' ? 'err' : s.stale && hasImg(s) ? 'warn' : s.q && s.st === 'todo' ? 'q' : '';
  return `<button class="fs-cell ${o.size ? 'sz-' + o.size : ''} st-${c} ${!choosing && s.k === S.shot ? 'on' : ''} ${picked ? 'picked' : ''} ${m ? 'mk-' + m[0] : ''}" data-k="${s.k}" ${o.tipless ? '' : `data-tip="${tip}"`} aria-label="${tip}" ${s.k === S.shot ? 'aria-current="true"' : ''} aria-pressed="${picked ? 'true' : 'false'}">
    <span class="fs-th">${frameHTML(s)}${dot ? `<i class="fs-dot ${dot}"></i>` : ''}${m ? `<span class="fs-ag ${m[0]}">${ic('spark', 'i-xs')}</span>` : ''}${s.st === 'run' ? `<span class="fs-prog"><i data-progbar="${s.k}" style="width:${s.progress}%"></i></span>` : ''}${s.st === 'video' && o.size !== 'grid' ? `<span class="fs-vid">${ic('video', 'i-xs')}</span>` : ''}${choosing ? `<span role="checkbox" aria-checked="${!!picked}" aria-label="选择 ${id}" class="fs-chk ${picked?'':'unchecked'}">${picked?ic('check','i-xs'):''}</span>` : ''}<span class="fs-id mono">${id.split("S").pop()}</span></span>
    ${o.size === 'grid' ? `<span class="fs-cap"><b>${esc(s.title)}</b><span class="st ${c}">${s.st === 'run' ? `生成中 <span data-prog="${s.k}">${s.progress}%</span>` : t}</span>${m&&m[0]==='wait' ? `<span class="ag-mark ${m[0]}">${m[1]}</span>` : ''}</span>` : ''}
  </button>`;
}

/* ---------- 工具坞：筛选 · 胶片条 · 插入 · 网格 ---------- */
let stripSize='auto', largeGrid=false, batchKind='image', batchRedo=false;
function stripDockHTML() {
  const f = FILTERS.find(x => x[0] === S.filter) || FILTERS[0];
  const list = filtered(), picked = pickedSet();
  const nAttn = SHOTS.filter(needsAttention).length;
  return `<div class="dock glass seq density-${stripSize}" role="toolbar" aria-label="镜头序列">
    <button class="fs-filter ${S.filter !== 'all' ? 'on' : ''}" id="fs-filter" aria-haspopup="menu" aria-label="筛选：${f[1]}" data-tip="筛选分镜 · 缩略图大小">
      ${ic('sort', 'i-sm')}<span class="ff-t">${S.filter === 'all' ? `<b>${SHOTS.length}</b><em>镜</em>` : `<b>${list.length}</b><em>${f[1]}</em>`}</span>${nAttn && S.filter === 'all' ? `<i class="dot-attn" title="${nAttn} 个需要关注"></i>` : ''}</button>
    <span class="dock-sep"></span>
    <div class="fs-scroll" id="fs-scroll"><div class="fs-list" id="fs-list" role="listbox" aria-label="第 ${S.ep} 集镜头" aria-multiselectable="false">
      ${list.length ? list.map(s => fsCell(s, { picked })).join('') : `<span class="fs-empty">${ic('check', 'i-sm')}没有${f[1]}的分镜</span>`}
    </div></div>
    <span class="dock-sep"></span>
    <button class="btn btn-icon btn-glass" id="fs-add" aria-label="插入分镜" data-tip="在 ${idOf(S.shot)} 前后插入" ${needs('shot-order')}>${ic('plus','i-sm')}</button>
    <button class="btn btn-glass" id="fs-grid" data-tip="浏览全集、选择与批量生成  G">${ic('grid','i-sm')}全集</button>
  </div>`;
}
/* 画面下方一行：当前分镜的名称与画面工具；多选时换成批量操作条 */
function capHTML(s, pane, canVideo, vers) {
  return `<div class="stage-cap">
    <span class="cap-t"><span class="mono cap-id">${idOf(s.k)}</span><b>${esc(s.title)}</b></span>
    <span class="sp"></span>
    <div class="preview43"><span>预览</span><div class="seg pane-seg" aria-label="切换预览">
      <button class="seg-btn ${pane === 'image' ? 'on' : ''}" data-pane="image" data-tip="分镜图" aria-label="分镜图">${ic('image', 'i-xs')}<span class="lb">分镜图</span></button>
      <button class="seg-btn ${pane === 'video' ? 'on' : ''}" data-pane="video" ${canVideo ? '' : 'disabled'} data-tip="${canVideo ? '视频' : S.vm ? '还没有视频' : '生成视频需要视频模型'}" aria-label="视频">${ic('video', 'i-xs')}<span class="lb">视频</span></button>
    </div></div>
    <button class="btn btn-sm btn-ghost" data-view ${hasImg(s) ? '' : 'disabled'} data-tip="查看：缩放、拖动、对比版本 <span class=kbd>空格</span>" aria-label="查看">${ic('max', 'i-sm')}<span class="lb">查看</span></button>
    <button class="btn btn-sm btn-ghost ver-btn" id="ver-btn" ${vers.length ? '' : 'disabled'} aria-label="版本" data-tip="${s.oldPrompt?'此图使用上一版描述':'查看版本'}">${vers.length ? `<span class="ver-stack">${vers.slice(-3).map(v => `<i style="background-image:url(${srcOf(s).src});filter:${v.f}"></i>`).join('')}</span>` : ''}v${vers.length || '—'}${ic('chev-u', 'i-xs')}</button>
  </div>`;
}

/* ---------- 中：舞台（画面居中限高 · 标题与画面工具 · 序列工具坞） ---------- */
function renderStage() {
  const box = $('#stage'); if (!box) return;
  const s = shotBy(S.shot);
  const vers = versionsOf(s);
  const cur = vers[vers.length - 1];
  const canVideo = s.st === 'video';
  const pane = S.pane === 'video' && canVideo ? 'video' : 'image';
  let badges = s.oldPrompt?'<span class="old-caption glass-media">此图使用上一版描述</span>':'';
  if (pane === 'video') badges += `<div class="vctl glass-media"><button class="vbtn" id="vplay" aria-label="播放">${ic('play', 'i-sm')}</button><div class="vtrack"><i id="vprog"></i></div><span class="mono">0:0${s.dur}</span></div>`;
  if (s.stale && hasImg(s)) badges += `<div class="stale glass-media">${ic('clock', 'i-sm')}<span><b>描述已改</b>画面描述在这张图生成后改过</span><button class="btn btn-sm" data-act="keep">沿用旧图，保留新描述</button></div>`;
  if (s.st === 'run') badges += `<div class="run-card glass-media"><div class="rc-top">${ic('spark', 'i-sm')}<b>正在生成分镜图</b><span class="mono" data-prog="${s.k}">${s.progress}%</span></div><div class="bar"><i data-progbar="${s.k}" style="width:${s.progress}%"></i></div><div class="rc-foot"><span>Seedream 4.0 · 已开始，不可取消</span></div></div>`;
  if (s.st === 'fail') badges += `<div class="fail-card"><span class="fc-ic">${ic('alert', 'i-lg')}</span>${pendingApproval(s.k)?'<b>生成失败</b>':''}<p>${esc(s.fail)}</p>${issueRow(issueFor(s),'fail')}</div>`;
  if(s.st==='todo'&&pendingApproval(s.k))badges+=`<div class="todo-card"><span class="tc-t">描述已更新</span>${issueRow(issueFor(s),'fail')}</div>`;
  else if (s.st === 'todo') badges += s.q ? `<div class="todo-card"><span class="tc-t">排队中 · 由 Agent 会话「补齐《暗号》分镜图」提交</span><button class="btn btn-line" data-act="dequeue">取消排队</button></div>` : `<div class="todo-card"><span class="tc-t">尚未生成</span></div>`;
  box.innerHTML = `
    <div class="stage-canvas"><div class="frame-wrap" id="frame-wrap">${frameHTML(s, { cls: 'stage-frame ' + markCls(s.k) + (pane === 'video' ? ' is-video' : '') + (hasImg(s) ? ' can-view' : ''), badges })}</div></div>
    ${capHTML(s, pane, canVideo, vers)}
    ${stripDockHTML()}`;
  {
    $$('[data-pane]', box).forEach(b => b.onclick = () => { S.pane = b.dataset.pane; writeHash(); renderStage(); });
    $('#ver-btn', box).onclick = e => versionPop(e.currentTarget, s);
  }
  $$('[data-view]', box).forEach(b => b.onclick = e => { e.stopPropagation(); openViewer(pane === 'video' ? 'vid' : 'img'); });
  bindIssues(box);
  if(!filtered().includes(s)){$$('[data-act],#ver-btn,[data-fix]',box).forEach(b=>b.disabled=true)}
  $$('[data-act]', box).forEach(b => b.onclick = e => { e.stopPropagation(); stageAct(b.dataset.act); });
  const vp = $('#vplay', box);
  if (vp) vp.onclick = () => {
    const f = $('.stage-frame', box); const on = !f.classList.contains('playing');
    f.classList.toggle('playing', on); vp.innerHTML = ic(on ? 'pause' : 'play', 'i-sm');
    const bar = $('#vprog', box); bar.style.transition = on ? `width ${s.dur}s linear` : 'none'; bar.style.width = on ? '100%' : '0%';
  };
  $$('[data-act="regen"],[data-act="retry"],[data-act="gen"]',box).forEach(b=>bindTarget41(b,s));
  bindStrip(box);
  requestAnimationFrame(() => { syncSegs(box); centerCurrent(); });
}
/* 只刷新胶片条（进度、Agent 标记、窗口变化） */
function renderStrip() {
  const d = $('#stage .dock.seq'); if (!d) return;
  const sc = $('#fs-scroll')?.scrollLeft || 0;
  d.outerHTML = stripDockHTML();
  bindStrip($('#stage'));
  const n = $('#fs-scroll'); if (n) n.scrollLeft = sc;
  if ($('#fs-grid-ov')) renderGrid();
}
const renderShotList = renderStrip;   // 旧调用点（Agent 标记刷新等）沿用这个名字
function centerCurrent(smooth) {
  const sc = $('#fs-scroll'), c = $(`#fs-list .fs-cell[data-k="${S.shot}"]`);
  if (!sc || !c) return;
  // 当前镜头离开可见区（留 24px 余量）时才滚动，滚到居中
  const left = c.offsetLeft, right = left + c.offsetWidth;
  if (left < sc.scrollLeft + 24 || right > sc.scrollLeft + sc.clientWidth - 24) sc.scrollTo({ left: left - sc.clientWidth / 2 + c.offsetWidth / 2, behavior: smooth && !reduceMotion() ? 'smooth' : 'auto' });
}
function bindStrip(root) {
  $('#fs-filter', root).onclick = e => filterMenu(e.currentTarget);
  $('#fs-add', root).onclick = e=>insertMenu(e.currentTarget);
  $('#fs-grid', root).onclick = () => S.grid ? closeGrid() : openGrid();
  const list = $('#fs-list', root); if (list) bindCells(list, 'x');
  const sc = $('#fs-scroll', root);
  if (sc) sc.onwheel = e => { if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) { sc.scrollLeft += e.deltaY; e.preventDefault(); } };
}

/* ---------- 点选 / 多选 / 拖动排序（胶片条与网格共用） ---------- */
function cellClick(k,e) {
  if(S.grid && S.pick){
    const set=pickedSet(); set.has(k)?set.delete(k):set.add(k); setPicked(set); renderGrid();
    $(`#fg-list [data-k="${k}"]`)?.focus({preventScroll:true}); return;
  }
  selectShot(k);
}
function clearPick(silent) { S.pick = false; S.picked = ''; writeHash(); if (!silent) { renderStage(); if ($('#fs-grid-ov')) renderGrid(); } }
function bindCells(list, axis) {
  $$('.fs-cell', list).forEach(c => {
    c.onclick = e => { if (list._dragged) { list._dragged = false; return; } cellClick(c.dataset.k, e); };
    c.onpointerdown = e => {
      if (S.pick || e.button !== 0 || e.shiftKey || e.metaKey || e.ctrlKey) return;
      const x0 = e.clientX, y0 = e.clientY; let drag = null;
      const move = ev => {
        if (!drag) {
          if (Math.hypot(ev.clientX - x0, ev.clientY - y0) < 6) return;
          if (S.filter !== 'all') { const note=$('.fg-notice'); if(note)note.textContent='切回「全部」后可调整顺序';else toast('切回「全部」后可调整顺序'); up(); return; }
          drag = startDrag(c, list, axis);
        }
        drag.move(ev);
      };
      const up = ev => { removeEventListener('pointermove', move); removeEventListener('pointerup', up); if (drag) { list._dragged = true; drag.drop(); setTimeout(() => { list._dragged = false; }, 0); } };
      addEventListener('pointermove', move); addEventListener('pointerup', up);
    };
  });
}
function startDrag(cell, list, axis) {
  const k = cell.dataset.k, r0 = cell.getBoundingClientRect();
  const ghost = cell.cloneNode(true); ghost.classList.add('fs-ghost'); ghost.removeAttribute('data-tip');
  Object.assign(ghost.style, { width: r0.width + 'px', height: r0.height + 'px', left: r0.left + 'px', top: r0.top + 'px' });
  document.body.appendChild(ghost); cell.classList.add('dragging'); document.body.classList.add('fs-dragging');
  const mark = document.createElement('i'); mark.className = 'fs-ins ' + (axis === 'x' ? 'v' : 'g'); list.appendChild(mark);
  let to = null;
  return {
    move(ev) {
      ghost.style.left = (ev.clientX - r0.width / 2) + 'px'; ghost.style.top = (ev.clientY - r0.height / 2) + 'px';
      const cells = $$('.fs-cell:not(.dragging)', list);
      // 胶片条只看横坐标；网格先找同一行，再看横坐标
      let best = null, bd = 1e9;
      cells.forEach(o => { const r = o.getBoundingClientRect(); const dy = axis === 'x' ? 0 : Math.max(0, Math.abs(ev.clientY - (r.top + r.height / 2)) - r.height / 2); const d = dy * 4 + Math.abs(ev.clientX - (r.left + r.width / 2)); if (d < bd) { bd = d; best = { o, r }; } });
      if (!best) return;
      const after = ev.clientX > best.r.left + best.r.width / 2;
      to = { k: best.o.dataset.k, after };
      const lr = list.getBoundingClientRect();
      const x = (after ? best.r.right : best.r.left) - lr.left + list.scrollLeft + (after ? 3 : -3);
      Object.assign(mark.style, { left: x + 'px', top: (best.r.top - lr.top + list.scrollTop) + 'px', height: best.r.height + 'px', opacity: 1 });
      // 拖到胶片条两端时自动滚动
      const sc = list.closest('.fs-scroll, .fg-body');
      if (sc && axis === 'x') { const sr = sc.getBoundingClientRect(); if (ev.clientX < sr.left + 30) sc.scrollLeft -= 12; if (ev.clientX > sr.right - 30) sc.scrollLeft += 12; }
    },
    drop() {
      ghost.remove(); mark.remove(); cell.classList.remove('dragging'); document.body.classList.remove('fs-dragging');
      if (!to || to.k === k) return;
      moveShot(k, to.k, to.after);
    }
  };
}
// 顺序变了：编号不变（稳定身份），只刷新顺序相关的视图；Agent 上下文芯片一并刷新以防万一
function afterOrder() { refreshTop(); renderStage(); renderInspector(); if ($('#fs-grid-ov')) renderGrid(); refreshAgentContext(); }
function moveShot(k, refK, after) {
  const from = shotIdx(k), item = SHOTS[from];
  const before = SHOTS.map(s => s.k);
  SHOTS.splice(from, 1);
  let at = shotIdx(refK) + (after ? 1 : 0);
  SHOTS.splice(at, 0, item);
  if (SHOTS.map(s => s.k).join() === before.join()) return;
  afterOrder();
  toast(`${idOf(k)}「${esc(item.title)}」已移到 ${idOf(refK)} ${after ? '之后' : '之前'} · 编号不变`, { scope:'stage', label: '撤销', fn: () => { SHOTS.sort((a, b) => before.indexOf(a.k) - before.indexOf(b.k)); afterOrder(); toast('已恢复原顺序'); } }, 5200);
}
let newSeq = 0;
function insertMenu(el){
 const p=openPop(el,`<div class="pm-h">${idOf(S.shot)} · 插入分镜</div><button class="mi on" data-add="after">${ic('plus','i-sm')}插到后面<span class="hint">默认</span></button><button class="mi" data-add="before">${ic('plus','i-sm')}插到前面</button><div class="sep"></div><button class="mi" data-add="agent">${ic('spark','i-sm')}让 Agent 按原文补全</button>`,{align:'right',up:el.id==='fs-add',cls:'fs-menu'});
 $$('[data-add]',p).forEach(b=>b.onclick=()=>{closePops(); if(S.grid)closeGrid(); if(b.dataset.add==='agent')return openSession('new',`请按原文在 ${idOf(S.shot)} 后补全一镜，保留现有分镜。`);insertShot(b.dataset.add==='before')});
}
function insertShot(before=false) {
  const ref=S.shot, at=shotIdx(ref)+(before?0:1);
  const k = 'n' + (++newSeq);
  SHOTS.splice(at, 0, { k, ep:S.ep, no: nextShotNo(), title: '新分镜', size: '中景', angle: '平视', move: '固定', dur: 4, st: 'todo', ver: 0, chars: [], scene: S.ep===1?'琥珀宫长廊':'', props: [], lines: [], prompt: '', vprompt: '' });
  S.shot = k; S.filter = 'all'; writeHash();
  const update=()=>{if(S.stage==='script'){renderMain(false);requestAnimationFrame(()=>$(`.sb[data-k="${S.shot}"] .sb-text`)?.focus());} else afterOrder();};
  update();
  requestAnimationFrame(() => { centerCurrent(true); $('#p-prompt')?.focus(); });
  toast(`已在 ${idOf(ref)} ${before?'前':'后'}插入 ${idOf(k)} · 已有编号不变`, { scope:'stage',label: '撤销', fn: () => { SHOTS.splice(shotIdx(k), 1); S.shot = ref; writeHash(); update(); } }, 5200);
}
function filterMenu(anchor) {
  const p = openPop(anchor, `<div class="pm-h">筛选分镜</div>${FILTERS.map(([k, t, fn]) => `<button class="mi ${S.filter === k ? 'on' : ''}" data-fl="${k}">${t}<span class="hint">${SHOTS.filter(fn).length}</span>${S.filter === k ? ic('check', 'i-sm') : ''}</button>`).join('')}
    ${anchor.id==='fs-filter'?`<div class="sep"></div><div class="pm-h">缩略图大小</div><div class="seg no-thumb">${[['auto','自动'],['sm','小'],['md','中'],['lg','大']].map(([k,t])=>`<button class="seg-btn ${stripSize===k?'on':''}" data-size="${k}">${t}</button>`).join('')}</div>`:''}
    <div class="pm-foot faint">${S.pick?'切换筛选将清空勾选':'筛选后不能调整顺序'}</div>`,{up:anchor.id==='fs-filter',cls:'pick-pop fs-menu'});
  $$('[data-size]',p).forEach(b=>b.onclick=()=>{stripSize=b.dataset.size;closePops();renderStrip();centerCurrent()});
  $$('[data-fl]',p).forEach(b=>b.onclick=()=>{
    closePops(); if(S.filter===b.dataset.fl)return;
    S.filter=b.dataset.fl;S.picked='';const rows=filtered();
    writeHash();renderStage();renderInspector();if(S.grid)renderGrid();
  });
}
function selectShot(k) {
  S.shot = k; S.pane = 'image'; writeHash();
  if (S.view !== 'wb' || S.stage !== 'shots') return;
  renderStage(); renderInspector(); refreshAgentContext();
  requestAnimationFrame(() => centerCurrent(true));
  if ($('#fs-grid-ov')) renderGrid();
}

/* ---------- 网格浮层：胶片条展开（全集浏览、多选、拖动排序）。只盖住舞台，Agent 与检查器照常可用 ---------- */
function openGrid(fromHash) {
  S.grid = true; if (!fromHash) writeHash();
  renderGrid();
  if (!fromHash && !reduceMotion()) $('#fs-grid-ov')?.animate([{ opacity: 0, transform: 'translateY(16px) scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 200, easing: 'cubic-bezier(.2,.8,.2,1)' });
  $('#fs-grid')?.classList.add('on-t');
}
function closeGrid() { S.grid = S.pick = largeGrid = false; S.picked=''; batchRedo=false; writeHash(); $('#fs-grid-ov')?.remove(); $('#fs-grid')?.classList.remove('on-t'); syncScope(); requestAnimationFrame(() => centerCurrent()); }
function renderGrid() {
  const ctr = $('#center'); if (!ctr) return;
  let ov = $('#fs-grid-ov');
  if (!ov) { ov = document.createElement('div'); ov.id = 'fs-grid-ov'; ov.className = 'fs-grid-ov glass'; ov.setAttribute('role', 'dialog'); ov.setAttribute('aria-label', '第 '+S.ep+' 集全部分镜'); ctr.appendChild(ov); }
  const f = FILTERS.find(x => x[0] === S.filter) || FILTERS[0];
  const list = filtered(), picked = pickedSet();
  const sc = $('.fg-body', ov)?.scrollTop || 0;
  ov.className='fs-grid-ov island'+(largeGrid?' enlarged':'');
  const selected=list.filter(s=>picked.has(s.k)), q=quote(selected,batchKind,batchRedo);
  const unit=batchKind==='image'?'张':'段', noVideo=batchKind==='video'&&!S.vm;
  ov.innerHTML=`<div class="fg-head">
    <div class="fg-t"><b>全集</b><span class="faint">${totalDur()}s</span></div>
    <button class="chip-btn" id="fg-filter">${f[1]} ${list.length}${ic('chev-d','i-xs')}</button>
    <span class="sp"></span>
    <button id="fg-zoom" class="btn btn-sm btn-ghost">${ic('max','i-xs')}${largeGrid?'还原':'放大浏览'}</button>
    <button id="fg-pick" class="btn btn-sm ${S.pick?'btn-soft':'btn-primary'}">${S.pick?'取消选择':'选择'}</button>
    <button class="btn btn-icon btn-sm btn-ghost" id="fg-x" aria-label="收起全集">${ic('x','i-sm')}</button>
  </div>
  <div class="fg-tools"><span class="fg-notice">${S.pick?'勾选仅用于下方批量操作':S.filter==='all'?'点按查看详情 · 拖动排序':'筛选中 · 暂停排序'}</span><span class="sp"></span>
    ${S.pick?`<button class="link" id="fg-all">${list.length===selected.length?'清空选择':'全选当前结果'}</button>`:`<button class="link" id="fg-add" ${needs('shot-order')}>${ic('plus','i-xs')}插入分镜</button>`}</div>
  <div class="fg-body scroll"><div class="fg-list" id="fg-list">${list.map(s=>fsCell(s,{size:'grid',picked})).join('')||'<p>没有符合条件的分镜</p>'}</div></div>
  ${S.pick?`<div class="fg-foot">
    <div class="batch-line"><div class="seg no-thumb">${['image','video'].map((v,i)=>`<button class="seg-btn ${batchKind===v?'on':''}" data-kind="${v}">${i?'视频':'分镜图'}</button>`).join('')}</div>
    <div class="seg no-thumb"><button class="seg-btn ${!batchRedo?'on':''}" data-redo="0">只补缺失</button><button class="seg-btn ${batchRedo?'on':''}" data-redo="1">重新生成</button></div></div>
    <div class="batch-line"><div><b>已选 ${selected.length} 镜</b><div class="faint">${noVideo?'需配置视频模型':`执行 ${q.n} · 跳过 ${q.skip}`}</div></div>
    <button class="btn btn-sm btn-ghost" id="fg-agent" ${selected.length?'':'disabled'}>${ic('spark','i-xs')}交给 Agent</button>
    <button class="btn btn-primary btn-sm" id="fg-batch" ${!selected.length?'disabled':''}>${noVideo?'去配置':q.n?`${batchRedo?'重做':'补齐'} ${q.n} ${unit} · ${yuan(q.total)}`:selected.length?'查看跳过原因':'请勾选'}</button></div>
  </div>`:''}`;
  $('.fg-body',ov).scrollTop=sc;
  $('#fg-x').onclick=closeGrid;
  $('#fg-pick').onclick=()=>{S.pick=!S.pick;S.picked='';batchKind='image';batchRedo=false;writeHash();renderGrid()};
  $('#fg-zoom').onclick=()=>{largeGrid=!largeGrid;renderGrid()};
  $('#fg-filter').onclick=e=>filterMenu(e.currentTarget);
  bindCells($('#fg-list'),'xy');syncScope();
  if(!S.pick){$('#fg-add').onclick=e=>insertMenu(e.currentTarget);return;}
  $('#fg-all').onclick=()=>{setPicked(new Set(selected.length===list.length?[]:list.map(s=>s.k)));renderGrid()};
  $$('[data-kind]',ov).forEach(b=>b.onclick=()=>{batchKind=b.dataset.kind;renderGrid()});
  $$('[data-redo]',ov).forEach(b=>b.onclick=()=>{batchRedo=b.dataset.redo==='1';renderGrid()});
  $('#fg-batch').onclick=()=>batchDialog(selected,batchKind,batchRedo);
  $('#fg-agent').onclick=()=>{
    const q=quote(selected,batchKind,batchRedo), name=batchKind==='image'?'分镜图':'视频';
    const lines=[],ids=xs=>xs.map(x=>idOf(x.s.k)).join('、');
    if(!noVideo&&q.n)for(const redo of [false,true]){
      const items=q.exec.filter(x=>x.exists===redo);
      if(items.length)lines.push(`请只为 ${ids(items)} ${redo?'重新生成':batchRedo?'新生成':'补齐缺失的'}${name}。`);
    }
    const skipped=noVideo?q.rows.map(x=>({...x,skip:'未配置视频模型'})):q.rows.filter(x=>x.skip);
    if(skipped.length){
      const reason=skipped.map(({s,skip})=>idOf(s.k)+' '+skip).join('，');
      lines.push(`${ids(skipped)} 仅诊断，未经确认不生成。（${reason}）`);
    }
    closeGrid();openSession('new',lines.join('\n'));const session=curSession();session.omit=true;session.ref=null;renderAgent();
  };
}
function syncScope(){
  $('#pane-insp > .pick-scope')?.remove();
  const chip=$('.cmp-ctx');
  chip?.classList.toggle('pick-scope',!!(S.pick&&S.grid));
  const scope=$('#gen-scope');
  if(scope)scope.textContent=S.pick&&S.grid?'仅操作此镜':'生成';
}
function stageAct(a) {
  const s = shotBy(S.shot);
  if (a === 'regen' || a === 'gen' || a === 'retry') { runGen(s.k, () => toast(`${idOf(s.k)} 分镜图已就绪`)); }
  if (a === 'keep') { s.stale = false; s.oldPrompt=true; refreshShotsUI(s.k); toast('已保留当前分镜图'); }
  if (a === 'dequeue') { const i=TASKS.findIndex(x=>x.k===s.k&&x.st==='queued');if(i>=0)TASKS.splice(i,1);renderSide();s.q = false; refreshShotsUI(s.k); toast(`已取消 ${idOf(s.k)} 的排队任务，未产生费用`); }
  if (a === 'ask') { if (s.st === 'fail') openSession('approve'); else openAgent(); }
}
function versionPop(anchor, s) {
  const vers = versionsOf(s);
  const p = openPop(anchor, `<div class="vp-head"><b>${idOf(s.k)} 的分镜图版本</b><span class="faint">${s.oldPrompt?'此图使用上一版描述 · ':''}点击设为当前 · 不会删除其他版本</span></div>
    <div class="vp-row">${vers.map((v, j) => `<button class="vp-item ${j === vers.length - 1 ? 'on' : ''}" data-v="${v.v}">
      <span class="vp-img"><img src="${srcOf(s).src}" style="object-position:${srcOf(s).o};transform:scale(${srcOf(s).sc});transform-origin:${srcOf(s).o};filter:${v.f}" alt=""></span>
      <b>v${v.v}${j === vers.length - 1 ? ' · 当前' : ''}</b><em>${v.t}</em></button>`).join('')}</div>
    <div class="vp-foot"><button class="btn btn-sm btn-ghost" data-cmp ${vers.length > 1 ? '' : 'disabled'}>${ic('compare', 'i-xs')}在查看浮层里对比</button><button class="btn btn-sm btn-ghost" data-more>${ic('more', 'i-xs')}管理</button></div>`, { up: true, align: 'center', cls: 'ver-pop' });
  $$('.vp-item', p).forEach(b => b.onclick = () => { closePops(); toast(`已将 v${b.dataset.v} 设为当前`, { label: '撤销', fn: () => toast('已恢复') }); });
  $('[data-cmp]', p).onclick = () => { closePops(); openViewer('cmp'); };
  $('[data-more]', p).onclick = e => openPop(e.currentTarget, `<button class="mi">${ic('download', 'i-sm')}下载全部版本</button><div class="sep"></div><button class="mi danger">${ic('trash', 'i-sm')}删除历史版本…</button>`, { up: true });
}

/* ---------- 右：检查器。滚动区放内容；时长、模型、生成按钮固定在底部 ---------- */
const MODEL_SEL = { image: 'Seedream 4.0', video: 'Seedance 1.0 Pro' };
function bindTarget41(b,s){
 b.dataset.target=s.k;b.disabled ||= !filtered().includes(s);
 if(!s.prompt.trim() && b.dataset.gen!=='vid'){b.disabled=true;b.textContent='先填写画面描述'}
 b.querySelector('.i')?.remove();
 b.setAttribute('aria-label',idOf(s.k)+' '+b.textContent);
}
function generationActions(s) {
 const image=hasImg(s),video=quote([s],'video',true),pending=pendingApproval(s.k);
 const imgAction=image?(s.stale?'更新分镜图':'重做分镜图'):'生成分镜图';
 const imgPrice=yuan(quote([],'image').price);
 if(s.q||s.st==='run'||s.vq||pending)return `<button class="btn btn-soft grow" id="insp-main" disabled>${pending?'等待审批':'已有任务'}</button>`;
 const both=image&&!s.stale&&S.vm;
 return `<button class="btn ${both?'btn-line':'btn-primary grow'}" ${both?'':'id="insp-main"'} data-gen="img">${imgAction} <span class="cost">${imgPrice}</span></button>`+
 (both?`<button class="btn btn-primary grow" id="insp-main" data-gen="vid" ${video.n?'':'disabled'}>${video.n?`${s.st==='video'?'重新生成视频':'生成视频'} <span class="cost">${yuan(video.total)}</span>`:'请调整时长'}</button>`:'');
}
function renderInspector() {
  const box = $('#inspector'); if (!box) return;
  const s = shotBy(S.shot);
  const refs = [...s.chars.map(c => `<span class="chip">${CHAR[c].img ? `<img class="av" src="${CHAR[c].img}" alt="">` : `<span class="av">${ic('user', 'i-xs')}</span>`}${CHAR[c].name}${CHAR[c].img ? '' : '<span class="kind warn-t">缺设定图</span>'}</span>`),
    `<span class="chip"><img class="av" src="${IMG.cover}" alt="">${esc(s.scene||'未设定')}<span class="kind">场景</span></span>`,
    ...s.props.map(p => `<span class="chip"><span class="av">${ic('box', 'i-xs')}</span>${p}<span class="kind">道具</span></span>`)].join('');
  const act=generationActions(s);
  box.innerHTML = `
    <div class="insp-head">
      <span id="insp-shot-id" class="mono insp-id">${idOf(s.k)}</span>
      <input class="insp-title" value="${esc(s.title)}" aria-label="分镜标题">

      <button class="btn btn-icon btn-sm btn-ghost" id="insp-more" aria-label="更多">${ic('more', 'i-sm')}</button>
    </div>
    <div class="insp-body scroll">
      <div class="sec"><div class="field-label">引用资产<span class="aside">从脚本自动识别</span></div><div class="refs">${refs}<button class="chip plain add" aria-label="添加引用">${ic('plus', 'i-xs')}</button></div></div>
      <div class="sec"><div class="field-label">画面<span class="aside"><span class="mono" id="p-count">${s.prompt.length} 字</span></span></div>
        <textarea class="textarea" id="p-prompt" rows="6">${esc(s.prompt)}</textarea></div>
      <div class="sec"><div class="field-label">镜头语言</div>
        <div class="trio">${[['景别', s.size, ['特写', '近景', '中近景', '中景', '全景', '远景']], ['机位', s.angle, ['平视', '仰拍', '俯拍', '略仰', '侧拍']], ['运镜', s.move, ['固定', '缓推', '后拉', '缓摇', '跟拍', '环绕']]].map(([l, v, o], j) =>
          `<label class="mini"><span>${l}</span><button class="select" data-pick="${j}" data-opts="${o.join(',')}">${v}</button></label>`).join('')}</div></div>
      <div class="sec"><div class="field-label">视频动作<span class="aside">${S.vm ? '描述人物和镜头怎么动' : '接入视频模型后用于生成视频'}</span></div><textarea class="textarea" id="p-vprompt" rows="3">${esc(s.vprompt)}</textarea></div>
      <div class="sec"><div class="field-label">台词与画外音</div>
        ${s.lines.length ? `<div class="lines">${s.lines.map(l => `<div class="line"><span class="who ${l.who === '画外音' ? 'vo' : ''}">${l.who}</span><span>${esc(l.t)}</span></div>`).join('')}</div>` : '<div class="faint">无台词 · 纯画面</div>'}</div>
    </div>
    <div class="insp-foot">
      <div class="if-row"><span class="if-l" data-tip="时长档位由视频模型支持的档位决定">时长</span>
        <div class="seg seg-square dur-seg">${durationOptions().map(d => `<button class="seg-btn ${s.dur === d ? 'on' : ''}" data-dur="${d}">${d}s</button>`).join('')}</div></div>
      <div class="if-row">
        <div class="if-models" aria-label="模型">
          <button class="model-chip" id="m-img" aria-label="分镜图模型：${MODEL_SEL.image}" data-tip="分镜图模型：${MODEL_SEL.image} · ${yuan(quote([], 'image').price)} / 张">${ic('image', 'i-xs')}<span>${MODEL_SEL.image}</span>${ic('chev-d', 'i-xs')}</button>
          ${S.vm ? `<button class="model-chip" id="m-vid" aria-label="视频模型：${MODEL_SEL.video}" data-tip="视频模型：${MODEL_SEL.video} · ${yuan(quote([],'video').price)} / 5s">${ic('video', 'i-xs')}<span>${MODEL_SEL.video}</span>${ic('chev-d', 'i-xs')}</button>`
            : `<button class="model-chip warn" id="m-novm" data-tip="生成视频需要视频模型；不影响分镜图和预演">${ic('video', 'i-xs')}<span>需要视频模型</span>${ic('arrow-r', 'i-xs')}</button>`}
        </div></div>
      <div class="gen-group43 ${pendingApproval(s.k)?'pending43':''}" role="group" aria-labelledby="insp-shot-id gen-id"><div id="gen-id"><b id="gen-scope">${S.pick&&S.grid?'仅操作此镜':'生成'}</b><span>${hasImg(s)?'保留已有版本':''}</span></div><div class="if-act">${act}</div></div>
    </div>`;
  const outside=!filtered().includes(s);
  if(outside){
    box.classList.add('outside43');
    $$('input,textarea',box).forEach(el=>el.readOnly=true);
    $$('button',box).forEach(el=>el.disabled=true);
    $('.if-act',box).hidden=true;
    $('#gen-id',box).innerHTML=`<span>当前镜不在筛选结果中 · 只读</span>`;
    $('.gen-group43',box).insertAdjacentHTML('beforeend',`<div class="out41">${filtered().length?'<button class="btn btn-sm btn-soft" id="select-visible">定位首个结果</button>':''}<button class="btn btn-sm btn-line" id="resume-target">继续编辑 ${pad(s.no)}</button></div>`);
    const first=$('#select-visible');if(first)first.onclick=()=>selectShot(filtered()[0].k);
    $('#resume-target').onclick=()=>{S.filter='all';S.picked='';if(S.grid)closeGrid();selectShot(s.k);$('#p-prompt').focus()};
    return;
  }
  box.classList.remove('outside43');
  $$('[data-gen]',box).forEach(b=>bindTarget41(b,s));
  const pr = $('#p-prompt', box);
  pr.oninput = () => {
    if(hasImg(s)&&!s.stale&&!s.oldPrompt)s.before43=s.prompt;
    const empty=!s.prompt.trim();s.prompt = pr.value; $('#p-count').textContent = pr.value.length + ' 字';
    if ((hasImg(s) && !s.stale) || empty!==!s.prompt.trim()) {
      const start=pr.selectionStart,end=pr.selectionEnd;
      if(hasImg(s))s.stale=true;
      refreshTop(); renderInspector(); renderStage(); if(S.grid)renderGrid();
      $('#p-prompt').focus();$('#p-prompt').setSelectionRange(start,end);
    }
  };
  $('#p-vprompt', box).oninput = e => { s.vprompt = e.target.value; };
  $('.insp-title', box).oninput = e => { s.title = e.target.value; $(`.sl-row[data-k="${s.k}"] .sl-title`)?.replaceChildren(document.createTextNode(s.title)); };
  $$('[data-dur]', box).forEach(b => b.onclick = () => {
    s.dur=+b.dataset.dur;refreshTop();renderStage();renderInspector();if(S.grid)renderGrid();
  });
  $$('[data-pick]', box).forEach(b => b.onclick = () => {
    const p = openPop(b, b.dataset.opts.split(',').map(o => `<button class="mi" data-o="${o}">${o}${o === b.textContent ? ic('check', 'i-sm') : ''}</button>`).join(''), { cls: 'pick-pop' });
    $$('[data-o]', p).forEach(m => m.onclick = () => { b.textContent = m.dataset.o; const key = ['size', 'angle', 'move'][+b.dataset.pick]; s[key] = m.dataset.o; closePops(); renderShotList(); });
  });
  $$('[data-gen]', box).forEach(b => b.onclick = () => {
    if (b.dataset.gen === 'img') runGen(s.k, () => toast(`${idOf(s.k)} 分镜图已就绪`));
    else videoTask(s);
  });
  const mi = (id, kind, list) => { const el = $(id, box); if (el) el.onclick = e => { const p = openPop(e.currentTarget, `<div class="pm-h">${kind === 'image' ? '分镜图模型' : '视频模型'}<span class="faint" style="margin-left:6px">本项目默认在「项目设置 · 模型」里改</span></div>${list.map(([n, d]) => `<button class="mi ${MODEL_SEL[kind] === n ? 'on' : ''}" data-mm="${n}">${ic(kind, 'i-sm')}<span class="ep-t"><b>${n}</b><em>${d}</em></span>${MODEL_SEL[kind] === n ? ic('check', 'i-sm') : ''}</button>`).join('')}`, { up: true, align: 'right', cls: 'perm-pop' }); $$('[data-mm]', p).forEach(m => m.onclick = () => { closePops(); MODEL_SEL[kind] = m.dataset.mm; renderStage(); renderInspector(); refreshTop(); if(S.grid)renderGrid(); }); }; };
  mi('#m-img', 'image', [['Seedream 4.0', '火山方舟 · 2K · ¥0.20 / 张'], ['Nano Banana Pro', 'Google · 2K · ¥0.28 / 张']]);
  mi('#m-vid', 'video', [['Seedance 1.0 Pro', '火山方舟 · 1080p · 3–8s · ¥1.80 / 5s'], ['Veo 3.1 Fast', 'Google · 1080p · 4/6/8s · ¥2.40 / 5s']]);
  const nv = $('#m-novm', box); if (nv) nv.onclick = () => needVideoModel();
  $('#insp-more', box).onclick = e => openPop(e.currentTarget, `<button class="mi">${ic('copy', 'i-sm')}复制分镜</button><button class="mi">${ic('split', 'i-sm')}在此处拆分</button><button class="mi">${ic('download', 'i-sm')}下载分镜图</button><div class="sep"></div><button class="mi danger">${ic('trash', 'i-sm')}删除分镜…</button>`, { align: 'right' });
  requestAnimationFrame(() => syncSegs(box));
}
function renderStageSoft() { renderStage(); }
document.addEventListener('keydown', e => {
  if (e.target.closest('input, textarea, [contenteditable]') || S.view !== 'wb' || S.stage !== 'shots' || $('#viewer') || $('.scrim')) return;
  if(S.pick && !['Escape','g','G'].includes(e.key))return;
  const visible=filtered(), i=visible.indexOf(shotBy(S.shot));
  if (e.key === 'ArrowLeft' && i > 0) selectShot(visible[i-1].k);
  if (e.key === 'ArrowRight' && i < visible.length - 1) selectShot(visible[i+1].k);
  if (e.key === ' ' && hasImg(shotBy(S.shot))) { e.preventDefault(); openViewer('img'); }
  if (e.key === 'g' || e.key === 'G') { S.grid ? closeGrid() : openGrid(); }
  if (e.key === 'Escape') { if(S.pick)clearPick();else if(S.grid)closeGrid(); }
});
