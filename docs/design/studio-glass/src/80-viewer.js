
const VW = { k: null, mode: 'img', z: 1, x: 0, y: 0, cmp: 'side', a: 0, b: 1, wipe: .5, playing: false, t: 0, raf: 0 };
function openViewer(mode = 'img', fromHash) {
  const s = shotBy(S.shot);
  VW.k = S.shot; VW.z = 1; VW.x = 0; VW.y = 0; VW.t = 0; VW.playing = false;
  const vers = versionsOf(s);
  VW.mode = mode === 'vid' && s.st !== 'video' ? 'img' : mode === 'cmp' && vers.length < 2 ? 'img' : mode;
  VW.a = Math.max(0, vers.length - 2); VW.b = Math.max(0, vers.length - 1);
  S.vw = VW.mode; if (!fromHash) writeHash();
  renderViewer();
  if (!fromHash && !reduceMotion()) $('#viewer')?.animate([{ opacity: 0, transform: 'scale(.98)' }, { opacity: 1, transform: 'none' }], { duration: 180, easing: 'cubic-bezier(.2,.8,.2,1)' });
}
function closeViewer() {
  cancelAnimationFrame(VW.raf); VW.playing = false;
  $('#viewer')?.remove(); S.vw = null; writeHash();
  if (S.view === 'wb' && S.stage === 'shots') { selectShot(VW.k); }
}
function vwMedia(s, filter, cls = '') {
  const d = srcOf(s);
  if (!hasImg(s)) return `<div class="vw-media ${cls} empty">${sketchHTML(s)}<span class="vw-none">还没有分镜图</span></div>`;
  const vid = VW.mode === 'vid';
  const kb = vid ? `transform:scale(${(1 + .08 * VW.t / s.dur).toFixed(4)})` : '';
  return `<div class="vw-media ${cls}"><img src="${d.src}" alt="" draggable="false" style="--o:${d.o};--sc:${d.sc};filter:${filter || 'none'}"><i class="vw-kb" style="${kb}"></i></div>`;
}
function renderViewer() {
  let el = $('#viewer');
  const s = shotBy(VW.k), vers = versionsOf(s), cur = vers[vers.length - 1];
  if (!el) { el = document.createElement('div'); el.id = 'viewer'; el.className = 'viewer'; el.setAttribute('role', 'dialog'); el.setAttribute('aria-modal', 'true'); document.body.appendChild(el); }
  el.setAttribute('aria-label', `查看 ${idOf(s.k)}`);
  el.dataset.mode = VW.mode; el.dataset.cmp = VW.cmp;
  const va = vers[VW.a], vb = vers[VW.b];
  const tf = `--z:${VW.z};--x:${VW.x}px;--y:${VW.y}px`;
  let stage;
  if (VW.mode === 'cmp' && VW.cmp === 'side') stage = [va, vb].map((v, j) => `<div class="vw-pane" data-p="${j}"><div class="vw-fit" style="${tf}">${vwMedia(s, v.f)}<span class="vw-lab glass-media">${j ? 'B' : 'A'} · ${v.t}${v === cur ? ' · 当前' : ''}</span></div></div>`).join('');
  else if (VW.mode === 'cmp') stage = `<div class="vw-pane wipe"><div class="vw-fit" style="${tf}">${vwMedia(s, va.f, 'under')}<div class="vw-top-layer" style="clip-path:inset(0 0 0 ${(VW.wipe * 100).toFixed(1)}%)">${vwMedia(s, vb.f)}</div></div>
      <div class="vw-handle" id="vw-handle" style="left:${(VW.wipe * 100).toFixed(1)}%" role="slider" aria-label="对比分界" aria-valuenow="${Math.round(VW.wipe * 100)}" tabindex="0"><i></i></div>
      <span class="vw-lab glass-media l">A</span><span class="vw-lab glass-media r">B${vb === cur ? ' · 当前' : ''}</span></div>`;
  else stage = `<div class="vw-pane"><div class="vw-fit" style="${tf}">${vwMedia(s, cur?.f)}</div></div>`;
  const dur = s.dur;
  el.innerHTML = `
    <header class="vw-top">
      <div class="vw-t"><span class="mono">${idOf(s.k)}</span><b>${esc(s.title)}</b><span class="faint">${VW.mode === 'vid' ? '' : VW.mode === 'cmp' ? '' : hasImg(s) ? 'v' + (cur?.v || 1) : '还没有分镜图'}</span></div>
      <div class="seg vw-modes" role="tablist">
        <button class="seg-btn ${VW.mode === 'img' ? 'on' : ''}" data-vm="img">${ic('image', 'i-xs')}分镜图</button>
        <button class="seg-btn ${VW.mode === 'vid' ? 'on' : ''}" data-vm="vid" ${s.st === 'video' ? '' : 'disabled'} data-tip="${s.st === 'video' ? '视频' : S.vm ? '这一镜还没有视频' : '生成视频需要视频模型'}">${ic('video', 'i-xs')}视频</button>
        <button class="seg-btn ${VW.mode === 'cmp' ? 'on' : ''}" data-vm="cmp" ${vers.length > 1 ? '' : 'disabled'} data-tip="${vers.length > 1 ? '对比两个版本' : '只有一个版本'}">${ic('compare', 'i-xs')}对比</button>
      </div>
      <button class="btn btn-icon vw-x" id="vw-x" aria-label="关闭查看（Esc）" data-tip="关闭 <span class=kbd>Esc</span>" data-tip-side="bottom">${ic('x')}</button>
    </header>
    <div class="vw-stage ${VW.z > 1 ? 'zoomed' : ''}" id="vw-stage">${stage}</div>
    <footer class="vw-bot">
      <div class="vw-zoom glass-media" role="group" aria-label="缩放">
        <button class="vbtn" id="vz-out" aria-label="缩小">${ic('minus', 'i-sm')}</button>
        <span class="mono vz-v" id="vz-v">${Math.round(VW.z * 100)}%</span>
        <button class="vbtn" id="vz-in" aria-label="放大">${ic('plus', 'i-sm')}</button>
        <span class="vsep"></span>
        <button class="vtxt ${VW.z === 1 ? 'on' : ''}" id="vz-fit">适应</button>
        <button class="vtxt" id="vz-1">原始尺寸</button>
      </div>
      <div class="vw-mid">
        ${VW.mode === 'vid' ? `<div class="vw-play glass-media"><button class="vbtn" id="vp-play" aria-label="${VW.playing ? '暂停' : '播放'}">${ic(VW.playing ? 'pause' : 'play', 'i-sm')}</button><button class="vbtn" id="vp-step" aria-label="下一帧" data-tip="下一帧">${ic('skip-f', 'i-sm')}</button><input type="range" class="range" id="vp-t" min="0" max="${dur * 24}" value="${Math.round(VW.t * 24)}" aria-label="播放进度"><span class="mono" id="vp-time">${VW.t.toFixed(1)} / ${dur.toFixed(1)}s</span></div>`
          : VW.mode === 'cmp' ? `<div class="vw-cmp glass-media"><button class="vtxt" id="vc-a">A：v${va.v}${ic('chev-u', 'i-xs')}</button><button class="vtxt" id="vc-b">B：v${vb.v}${ic('chev-u', 'i-xs')}</button><span class="vsep"></span><div class="seg seg-square no-thumb vc-style"><button class="seg-btn ${VW.cmp === 'side' ? 'on' : ''}" data-vc="side">并排</button><button class="seg-btn ${VW.cmp === 'wipe' ? 'on' : ''}" data-vc="wipe">滑动</button></div></div>`
          : `<span class="vw-hint">滚轮缩放 · 放大后拖动 · 双击放大 / 复原 · ←/→ 翻看全集</span>`}
      </div>
      <div class="vw-strip glass-media" aria-label="全集浏览">
        <div class="vs-list fs-list" id="vs-list">${SHOTS.map(x => fsCell(x, { size: 'viewer' }).replace('class="fs-cell', `data-vk="${x.k}" class="fs-cell${x.k === s.k ? ' cur' : ''}`)).join('')}</div>
      </div>
    </footer>`;
  bindViewer(el, s);
  requestAnimationFrame(() => { syncSegs(el); $('.fs-cell.cur', el)?.scrollIntoView({ inline: 'center', block: 'nearest' }); });
}
function vwApply() {
  $$('#viewer .vw-fit').forEach(f => { f.style.setProperty('--z', VW.z); f.style.setProperty('--x', VW.x + 'px'); f.style.setProperty('--y', VW.y + 'px'); });
  const v = $('#vz-v'); if (v) v.textContent = Math.round(VW.z * 100) + '%';
  $('#vw-stage')?.classList.toggle('zoomed', VW.z > 1.001);
  $('#vz-fit')?.classList.toggle('on', VW.z === 1);
}
/* 平移限幅：画面至少留 30% 在视口里 */
function vwClamp(pane) {
  const r = pane.getBoundingClientRect(), f = $('.vw-fit', pane);
  const w = f.offsetWidth * VW.z, h = f.offsetHeight * VW.z;
  const mx = Math.max(0, (w - r.width) / 2 + r.width * .3), my = Math.max(0, (h - r.height) / 2 + r.height * .3);
  VW.x = clamp(VW.x, -mx, mx); VW.y = clamp(VW.y, -my, my);
  if (VW.z <= 1.001) { VW.x = 0; VW.y = 0; }
}
function vwZoomAt(z, cx, cy, pane) {
  const r = pane.getBoundingClientRect();
  const px = cx - (r.left + r.width / 2), py = cy - (r.top + r.height / 2);
  const nz = clamp(z, 1, 8);
  VW.x = px - nz * (px - VW.x) / VW.z; VW.y = py - nz * (py - VW.y) / VW.z; VW.z = nz;
  vwClamp(pane); vwApply();
}
function bindViewer(el, s) {
  $('#vw-x', el).onclick = closeViewer;
  $$('[data-vm]', el).forEach(b => b.onclick = () => { if (b.disabled) return; VW.mode = b.dataset.vm; VW.playing = false; cancelAnimationFrame(VW.raf); S.vw = VW.mode; writeHash(); renderViewer(); });
  const stage = $('#vw-stage', el);
  const paneOf = e => e.target.closest('.vw-pane') || $('.vw-pane', el);
  stage.addEventListener('wheel', e => { e.preventDefault(); vwZoomAt(VW.z * Math.exp(-e.deltaY * .0016), e.clientX, e.clientY, paneOf(e)); }, { passive: false });
  stage.ondblclick = e => { if (e.target.closest('.vw-handle')) return; if (VW.z > 1.001) { VW.z = 1; VW.x = 0; VW.y = 0; vwApply(); } else vwZoomAt(2.5, e.clientX, e.clientY, paneOf(e)); };
  stage.onpointerdown = e => {
    if (e.button !== 0) return;
    if (e.target.closest('.vw-handle')) {
      const pane = $('.vw-pane.wipe', el), h = $('#vw-handle', el); stage.setPointerCapture(e.pointerId);
      stage.onpointermove = ev => { const r = pane.getBoundingClientRect(); VW.wipe = clamp((ev.clientX - r.left) / r.width, .02, .98); h.style.left = (VW.wipe * 100) + '%'; $('.vw-top-layer', el).style.clipPath = `inset(0 0 0 ${(VW.wipe * 100).toFixed(1)}%)`; h.setAttribute('aria-valuenow', Math.round(VW.wipe * 100)); };
      stage.onpointerup = () => { stage.onpointermove = null; };
      return;
    }
    if (VW.z <= 1.001) return;
    e.preventDefault(); stage.setPointerCapture(e.pointerId); stage.classList.add('dragging');
    const x0 = e.clientX, y0 = e.clientY, sx = VW.x, sy = VW.y, pane = paneOf(e);
    stage.onpointermove = ev => { VW.x = sx + ev.clientX - x0; VW.y = sy + ev.clientY - y0; vwClamp(pane); vwApply(); };
    stage.onpointerup = () => { stage.onpointermove = null; stage.classList.remove('dragging'); };
  };
  const pane0 = () => $('.vw-pane', el);
  const ctr = () => { const r = pane0().getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; };
  $('#vz-in', el).onclick = () => vwZoomAt(VW.z * 1.5, ...ctr(), pane0());
  $('#vz-out', el).onclick = () => vwZoomAt(VW.z / 1.5, ...ctr(), pane0());
  $('#vz-fit', el).onclick = () => { VW.z = 1; VW.x = 0; VW.y = 0; vwApply(); };
  $('#vz-1', el).onclick = () => { const f = $('.vw-fit', el); vwZoomAt(clamp(1920 / Math.max(1, f.offsetHeight), 1, 8), ...ctr(), pane0()); };
  const go2 = k => { VW.k = k; S.shot = k; VW.z = 1; VW.x = 0; VW.y = 0; VW.t = 0; VW.playing = false; const x = shotBy(k); if (VW.mode === 'vid' && x.st !== 'video') VW.mode = 'img'; if (VW.mode === 'cmp' && versionsOf(x).length < 2) VW.mode = 'img'; const vv = versionsOf(x); VW.a = Math.max(0, vv.length - 2); VW.b = Math.max(0, vv.length - 1); S.vw = VW.mode; writeHash(); renderViewer(); };
  $$('[data-vk]', el).forEach(b => b.onclick = () => go2(b.dataset.vk));
  const i = shotIdx(s.k);
  el._go2 = go2;
  $$('[data-vc]', el).forEach(b => b.onclick = () => { VW.cmp = b.dataset.vc; renderViewer(); });
  const vers = versionsOf(s);
  const verPick = (btn, key) => { const p = openPop(btn, `<div class="pm-h">选择版本 ${key.toUpperCase()}</div>${vers.map((v, j) => `<button class="mi ${VW[key] === j ? 'on' : ''}" data-vj="${j}">v${v.v}<span class="hint">${v.t}${j === vers.length - 1 ? ' · 当前' : ''}</span></button>`).join('')}`, { up: true, cls: 'pick-pop' }); $$('[data-vj]', p).forEach(m => m.onclick = () => { closePops(); VW[key] = +m.dataset.vj; renderViewer(); }); };
  const ca = $('#vc-a', el); if (ca) ca.onclick = e => verPick(e.currentTarget, 'a');
  const cb = $('#vc-b', el); if (cb) cb.onclick = e => verPick(e.currentTarget, 'b');
  const pl = $('#vp-play', el);
  if (pl) {
    const setT = t => { VW.t = clamp(t, 0, s.dur); const kb = $('.vw-kb', el); if (kb) kb.style.transform = `scale(${(1 + .08 * VW.t / s.dur).toFixed(4)})`; $$('#viewer .vw-media img').forEach(im => im.style.transform = `scale(calc(var(--sc) * ${(1 + .08 * VW.t / s.dur).toFixed(4)}))`); $('#vp-t', el).value = Math.round(VW.t * 24); $('#vp-time', el).textContent = `${VW.t.toFixed(1)} / ${s.dur.toFixed(1)}s`; };
    pl.onclick = () => {
      VW.playing = !VW.playing; pl.innerHTML = ic(VW.playing ? 'pause' : 'play', 'i-sm');
      if (VW.playing) { let last = performance.now(); const tick = now => { if (!VW.playing) return; setT(VW.t + (now - last) / 1000); last = now; if (VW.t >= s.dur) { VW.playing = false; pl.innerHTML = ic('play', 'i-sm'); return; } VW.raf = requestAnimationFrame(tick); }; VW.raf = requestAnimationFrame(tick); }
    };
    $('#vp-step', el).onclick = () => setT(VW.t + 1 / 24);
    $('#vp-t', el).oninput = e => setT(+e.target.value / 24);
  }
}
document.addEventListener('keydown', e => {
  const el = $('#viewer'); if (!el || e.target.closest('input, textarea')) return;
  const i = shotIdx(VW.k);
  if (e.key === 'ArrowLeft' && i > 0) { e.preventDefault(); el._go2(SHOTS[i - 1].k); }
  if (e.key === 'ArrowRight' && i < SHOTS.length - 1) { e.preventDefault(); el._go2(SHOTS[i + 1].k); }
  if (e.key === '+' || e.key === '=') $('#vz-in')?.click();
  if (e.key === '-') $('#vz-out')?.click();
  if (e.key === '0') $('#vz-fit')?.click();
});
