/* =====================================================================
   Core · 状态、URL hash、通用组件
   ===================================================================== */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const ic = (n, c = '') => `<svg class="i ${c}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const yuan = v => '¥' + v.toFixed(2);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const pad = n => String(n).padStart(2, '0');


const S = {
  view: 'wb', stage: 'shots', shot: 's1', theme: 'light',
  agent: false, tokens: false, review: false, sec: 'appearance', psec: 'basics', asset: null, filter: 'all',
  glass: 'std', chrome: true, lobby: 'all', pane: 'image', prov: 'ark', reader:false, src: false,
  ses: 'run', sub: null, side: 'auto', proj: 'main', sst: 'full', tc: false, np: null,
  sb: 'b', vm: true, pick: false, picked: '', vw: null, from: null,
  cn: null, cm: null, oa: null, remote: false, conn: 'cc-sub',
  lgl: LOGO_LIGHT_REC, lgd: 3, wl: false, ann: false, rm: false, aw: null, iw: null, lw: null, demo: null, mt: null,
  grid: false, n: null, ar: '9', ep:1
};
const HASH_KEYS = { ep:'ep', v: 'view', st: 'stage', shot: 'shot', theme: 'theme', agent: 'agent', tokens: 'tokens', review: 'review', sec: 'sec', psec: 'psec', asset: 'asset', f: 'filter', glass: 'glass', chrome: 'chrome', lobby: 'lobby', pane: 'pane', prov: 'prov', reader:'reader', src: 'src',
  ses: 'ses', sub: 'sub', side: 'side', proj: 'proj', sst: 'sst', tc: 'tc', np: 'np', sb: 'sb', vm: 'vm', pick: 'pick', picked: 'picked', vw: 'vw', from: 'from',
  cn: 'cn', cm: 'cm', oa: 'oa', remote: 'remote', conn: 'conn', lgl: 'lgl', lgd: 'lgd', wl: 'wl', ann: 'ann', rm: 'rm', aw: 'aw', iw: 'iw', lw: 'lw', demo: 'demo', mt: 'mt', grid: 'grid', n: 'n', ar: 'ar' };
const BOOL = new Set(['reader','grid', 'agent', 'tokens', 'review', 'chrome', 'src', 'tc', 'wl', 'vm', 'pick', 'remote', 'ann', 'rm']);
const NUM = new Set(['ep','n', 'lgd', 'lgl', 'aw', 'iw', 'lw', 'mt']);
function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  for (const [h, k] of Object.entries(HASH_KEYS)) {
    if (!p.has(h)) continue;
    const v = p.get(h);
    S[k] = BOOL.has(k) ? v === '1' : NUM.has(k) ? (v === 'null' ? null : +v) : (v === 'null' ? null : v);
  }
  if (S.view === 'workbench') S.view = 'wb';
  if(!p.has('ep')||!episodeRows()[S.ep-1])S.ep=1;
  if(S.ep!==1){S.stage='script';S.reader=false;S.grid=false;S.pick=false;S.vw=null;}
  activateEpisode();
  S.sb='b'; if(S.pick) S.grid=true;
}
const inProject = () => S.view === 'wb' || S.view === 'psettings';
function writeHash() {
  const p = new URLSearchParams();
  p.set('v', S.view);
  if (S.sb !== 'b') p.set('sb', S.sb);
  if (inProject()) {
    if(S.ep>1)p.set('ep',S.ep);
    if (S.proj !== 'main') p.set('proj', S.proj);
    if (S.agent) p.set('agent', '1');
    if (S.ses !== 'run') p.set('ses', S.ses);
    if (S.sub) p.set('sub', S.sub);
  }
  if (S.view === 'wb') {
    p.set('st', S.stage);
    if (S.stage === 'shots') p.set('shot', shotIdx(S.shot) >= 0 ? idOf(S.shot) : S.shot);
    if (S.asset) p.set('asset', S.asset); if (S.filter !== 'all') p.set('f', S.filter); if (S.pane !== 'image') p.set('pane', S.pane); if (S.src) p.set('src', '1'); if(S.reader)p.set('reader','1');
    if (S.stage === 'script' && S.sst !== 'full') p.set('sst', S.sst);
    if (S.pick) { p.set('pick', '1'); if (S.picked) p.set('picked', S.picked); }
    if (S.vw) p.set('vw', S.vw);
    if (S.grid && S.stage === 'shots') p.set('grid', '1');
  }
  if (S.view === 'psettings') p.set('psec', S.psec);
  if (S.view === 'settings') { p.set('sec', S.sec); if (S.sec === 'providers') p.set('prov', S.prov); if (S.sec === 'agent') { if (S.conn !== 'cc-sub') p.set('conn', S.conn); } }
  if (S.from) p.set('from', S.from);
  if (S.cn) { p.set('cn', S.cn); if (S.cm) p.set('cm', S.cm); }
  if (S.oa) p.set('oa', S.oa); if (S.remote) p.set('remote', '1');
  if (S.view === 'lobby' && S.lobby !== 'all') p.set('lobby', S.lobby);
  if (S.side !== 'auto') p.set('side', S.side);
  if (!S.vm) p.set('vm', '0');
  if (S.n) p.set('n', S.n); if (S.ar !== '9') p.set('ar', S.ar);
  if (S.tc) p.set('tc', '1'); if (S.np) p.set('np', S.np); if (S.demo) p.set('demo', S.demo); if (S.mt != null) p.set('mt', S.mt);
  for (const k of ['aw', 'iw', 'lw']) if (S[k] != null) p.set(k, (+S[k]).toFixed(1));
  p.set('theme', S.theme);
  if (S.lgl !== LOGO_LIGHT_REC) p.set('lgl', S.lgl); if (S.wl) p.set('wl', '1');
  if (S.ann) p.set('ann', '1'); if (S.rm) p.set('rm', '1');
  if (S.tokens) p.set('tokens', '1');
  if (S.review) p.set('review', '1');
  if (S.glass !== 'std') p.set('glass', S.glass);
  if (!S.chrome) p.set('chrome', '0');
  history.replaceState(null, '', '#' + p.toString().replace(/%2C/g, ','));
}
// 每集独立保存内容和下一个稳定编号。侧栏和 Agent 从任意集引用同一个对象。
const episodes43={1:{shots:SHOTS,max:0}};
let activeEp43=1;
const shotIdx = k => SHOTS.findIndex(s=>s.k===k);
const shotBy = k => SHOTS.find(s=>s.k===k)||Object.values(episodes43).map(e=>e.shots.find(s=>s.k===k)).find(Boolean);
const nextShotNo=()=>++episodes43[activeEp43].max;
const numberShots=()=>SHOTS.forEach(s=>{s.ep=activeEp43;s.no??=nextShotNo();episodes43[activeEp43].max=Math.max(episodes43[activeEp43].max,s.no)});
const idOf=k=>{const s=shotBy(k);if(s&&!s.no)numberShots();return 'E'+(s?.ep||1)+'S'+pad(s?.no||0)};
const currentEpisodeTitle=()=>`第 ${S.ep} 集 · ${esc(episodeName(episodeRows()[S.ep-1]))}`;
function activateEpisode(){
 const page=episodes43[S.ep]??={shots:[],max:0};
 if(S.ep!==activeEp43){
   const prev=episodes43[activeEp43];
   if(prev.shots.some(x=>x.k===S.shot))prev.shot=S.shot;
   stopPlayback();S.sst='full';S.filter='all';S.pick=S.grid=false;S.picked='';S.pane='image';S.src=false;
   activeEp43=S.ep;SHOTS=page.shots;
   S.shot=SHOTS.find(x=>x.k===S.shot)?.k||page.shot||SHOTS[0]?.k||null;
   $$('.toast[data-scope=stage]').forEach(t=>t.remove());
 }
 if(!SHOTS.length)S.stage='script';
 if(S.ep===1)ED=episodes43[1].timeline;
 else if(S.stage==='edit'||S.stage==='shots'&&page.timeline)ED=page.timeline??=initTimeline();
}
function resolveShotParam(v) {
  if (!SHOTS.length)return null;
  if (!v) return SHOTS[0].k;
  const m = /^E\d+S(\d+)$/i.exec(v);
  if (m) { numberShots(); const s = SHOTS.find(x => x.no === +m[1]); return s ? s.k : 's1'; }
  return shotBy(v) ? v : 's1';
}

/* ---------- 画面：同一张底片按裁切模拟不同分镜 ---------- */
function srcOf(s) {
  if (s.demo) return { src: IMG[s.demo.img], o: s.demo.o, sc: s.demo.s };
  return { src: IMG.shot, o: s.crop?.o || '50% 40%', sc: s.crop?.s || 1 };
}
function imgOf(s) { return hasImg(s) ? srcOf(s) : null; }
function hasImg(s) { return s.st === 'video' || s.st === 'image'; }
function frameHTML(s, opt = {}) {
  const im = imgOf(s);
  if (s.st === 'run') {
    const d = srcOf(s);
    return `<div class="frame ${opt.cls || ''}">${d ? `<img class="ph" style="--o:${d.o};--sc:${d.sc};filter:blur(14px) saturate(.6);opacity:.75" src="${d.src}" alt="">` : sketchHTML(s)}<div class="shimmer"></div>${opt.badges ?? ''}</div>`;
  }
  if (!im) return `<div class="frame ${opt.cls || ''}">${sketchHTML(s)}${opt.badges ?? ''}</div>`;
  return `<div class="frame ${opt.cls || ''}"><img class="ph" style="--o:${im.o};--sc:${im.sc}" src="${im.src}" alt="${esc(s.title)}" draggable="false">${opt.badges ?? ''}</div>`;
}
/* 草图：未出图的分镜按景别画一个极简构图示意 */
function sketchHTML(s) {
  const fig = {
    '全景': '<path d="M10 92 L50 60 L90 92"/><path d="M50 60 V8"/><circle cx="50" cy="66" r="3"/><path d="M50 69 v9"/>',
    '中景': '<circle cx="50" cy="42" r="9"/><path d="M33 92 C33 66 67 66 67 92"/>',
    '近景': '<circle cx="50" cy="46" r="17"/><path d="M24 96 C26 74 74 74 76 96"/>',
    '中近景': '<circle cx="50" cy="44" r="12"/><path d="M28 94 C28 68 72 68 72 94"/>',
    '特写': '<rect x="22" y="34" width="56" height="34" rx="3"/><path d="M30 58 l12-10 10 8 8-6 10 8"/>'
  }[s.size] || '<circle cx="50" cy="50" r="12"/>';
  return `<div class="sketch"><svg viewBox="0 0 100 100" preserveAspectRatio="xMidYMid meet"><rect x="4" y="4" width="92" height="92" rx="2" stroke-dasharray="3 3"/><path d="M4 36 H96 M4 66 H96 M36 4 V96 M66 4 V96" opacity=".35"/>${fig}</svg></div>`;
}
const ST_TEXT = { video: ['视频就绪', 'ok'], image: ['分镜图就绪', 'ok'], run: ['生成中', 'run'], fail: ['生成失败', 'err'], todo: ['待生成', 'idle'] };
function stOf(s) {
  if (s.stale && hasImg(s)) return ['描述已改', 'warn'];
  if (s.st === 'run') return [`生成中 ${s.progress ?? 0}%`, 'run'];
  if (s.q && s.st === 'todo') return ['排队中', 'idle'];
  return ST_TEXT[s.st];
}
const speakSec = s => s.lines.reduce((a, l) => a + l.t.replace(/[，。、！？「」…\s]/g, '').length, 0) * 0.24;
const needsAttention = s => !!issueFor(s);

/* ---------- 提示 / 弹层 / 吐司 ---------- */
let tipEl = null;
document.addEventListener('pointerover', e => {
  const t = e.target.closest('[data-tip]');
  if (!t) { tipEl?.remove(); tipEl = null; return; }
  if (tipEl && tipEl._for === t) return;
  tipEl?.remove();
  tipEl = document.createElement('div'); tipEl.className = 'tip'; tipEl._for = t;
  tipEl.innerHTML = t.dataset.tip;
  document.body.appendChild(tipEl);
  const r = t.getBoundingClientRect(), w = tipEl.offsetWidth, h = tipEl.offsetHeight;
  const side = t.dataset.tipSide || (r.left < 90 ? 'right' : 'top');
  let x, y;
  if (side === 'right') { x = r.right + 10; y = r.top + r.height / 2 - h / 2; }
  else if (side === 'bottom') { x = r.left + r.width / 2 - w / 2; y = r.bottom + 8; }
  else { x = r.left + r.width / 2 - w / 2; y = r.top - h - 8; }
  tipEl.style.left = clamp(x, 6, innerWidth - w - 6) + 'px'; tipEl.style.top = clamp(y, 6, innerHeight - h - 6) + 'px';
});
document.addEventListener('pointerdown', () => { tipEl?.remove(); tipEl = null; });

function closePops() { $$('#layer .pop').forEach(p => p.remove()); }
function openPop(anchor, html, opt = {}) {
  closePops();
  const p = document.createElement('div');
  p.className = 'pop glass ' + (opt.cls || '');
  p.innerHTML = html;
  $('#layer').appendChild(p);
  const r = anchor.getBoundingClientRect(), w = p.offsetWidth, h = p.offsetHeight;
  let x = opt.align === 'right' ? r.right - w : opt.align === 'center' ? r.left + r.width / 2 - w / 2 : r.left;
  let y = opt.up ? r.top - h - 8 : r.bottom + 8;
  if (opt.side === 'right') { x = r.right + 10; y = r.bottom - h; }
  if (y + h > innerHeight - 8) y = r.top - h - 8;
  p.style.left = clamp(x, 8, innerWidth - w - 8) + 'px';
  p.style.top = clamp(y, 8, innerHeight - h - 8) + 'px';
  setTimeout(() => document.addEventListener('pointerdown', function h(e) { if (!p.contains(e.target) && !anchor.contains(e.target)) { p.remove(); document.removeEventListener('pointerdown', h); } }), 0);
  return p;
}
function toast(msg, action, ms = 3200) {
  let box = $('.toasts');
  if (!box) { box = document.createElement('div'); box.className = 'toasts'; document.body.appendChild(box); }
  const t = document.createElement('div'); t.className = 'toast glass';
  t.innerHTML = `${ic('check', 'i-sm')}<span>${msg}</span>${action ? `<button class="btn btn-sm btn-ghost">${action.label}</button>` : ''}`;
  if (action) t.querySelector('button').onclick = () => { action.fn(); t.remove(); };
  box.appendChild(t);
  if(action?.scope)t.dataset.scope=action.scope;
  setTimeout(() => { t.style.transition = 'opacity .25s, transform .25s'; t.style.opacity = '0'; t.style.transform = 'translateY(-6px)'; setTimeout(() => t.remove(), 260); }, ms);
}
function modal(html, onMount) {
  const sc = document.createElement('div'); sc.className = 'scrim';
  sc.innerHTML = `<div class="modal" role="dialog" aria-modal="true">${html}</div>`;
  sc.addEventListener('pointerdown', e => { if (e.target === sc) sc.remove(); });
  document.body.appendChild(sc);
  onMount?.(sc.firstElementChild, () => sc.remove());
  return sc;
}

/* 液态分段控件：把玻璃水滴滑到当前项 */
function syncSegs(root = document) {
  $$('.seg', root).forEach(seg => {
    if (seg.classList.contains('no-thumb')) return;
    let th = seg.querySelector(':scope > .seg-thumb');
    if (!th) { th = document.createElement('span'); th.className = 'seg-thumb'; seg.prepend(th); }
    const on = seg.querySelector(':scope > .seg-btn.on');
    if (!on) { th.style.opacity = '0'; return; }
    th.style.opacity = '1';
    th.style.width = on.offsetWidth + 'px';
    th.style.transform = `translateX(${on.offsetLeft}px)`;
  });
}
addEventListener('resize', () => syncSegs());

/* HSL 明度微调（logo 胶片条） */
function shiftL(hex, d) {
  let [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b); let h = 0, s = 0, l = (mx + mn) / 2;
  if (mx !== mn) { const dd = mx - mn; s = l > .5 ? dd / (2 - mx - mn) : dd / (mx + mn); h = mx === r ? (g - b) / dd + (g < b ? 6 : 0) : mx === g ? (b - r) / dd + 2 : (r - g) / dd + 4; h /= 6; }
  l = clamp(l + d / 100, 0, 1);
  const f = n => { const k = (n + h * 12) % 12, a = s * Math.min(l, 1 - l); return Math.round((l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1))) * 255).toString(16).padStart(2, '0'); };
  return ('#' + f(0) + f(8) + f(4)).toUpperCase();
}
function relLum(hex) { const c = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(x => x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4); return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]; }
function contrast(a, b) { const x = relLum(a), y = relLum(b); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05); }

/* ---------- 主题 / 品牌 ---------- */
function applyTheme() {
  const r = document.documentElement;
  r.dataset.theme = S.theme; r.dataset.brand = 'arc'; r.dataset.glass = S.glass;
  if (S.wl) r.dataset.wl = '1'; else delete r.dataset.wl;
  if (!S.wl) { r.style.setProperty('--logo-mark-dark', LOGO_DARK[3].hex); r.style.setProperty('--logo-mark-light', shiftL(LOGO_LIGHT_BASE, S.lgl)); }
  else { r.style.removeProperty('--logo-mark-dark'); r.style.removeProperty('--logo-mark-light'); }
  r.dataset.ann = S.ann ? '1' : '0';
  r.dataset.ar = S.ar === '16' ? '16' : '9';
  r.dataset.rm = reduceMotion() ? '1' : '0';
}
function setTheme(t) { S.theme = t; applyTheme(); writeHash(); renderReview(); renderTokens(); }

/* 减少动态效果：系统设置优先，设置页 / 评审面板的开关也能打开 */
const reduceMotion = () => S.rm || matchMedia('(prefers-reduced-motion: reduce)').matches;
matchMedia('(prefers-reduced-motion: reduce)').addEventListener?.('change', () => applyTheme());

/* ---------- 路由 ---------- */
function go(patch) {
  if(return43&&(patch.proj==='idea'||patch.view&&patch.view!=='wb'||patch.stage&&patch.stage!=='shots'||patch.ep&&patch.ep!==S.ep))return43=null;
  const prev = { view: S.view, stage: S.stage, proj: S.proj };
  const wasProject = inProject(); if(wasProject && patch.view==='settings'){S.returnTo=S.view;S.wasAgent=S.agent;}
  if (patch.stage && patch.stage!==S.stage) $$('.toast[data-scope=stage]').forEach(t=>t.remove());
  if(!patch.ep && (patch.proj||patch.view==='lobby'))S.ep=1;
  Object.assign(S, patch);
  activateEpisode();
  if(patch.stage||patch.view) S.drawer=false; if(patch.stage && patch.stage!=='script')S.reader=false;
  if(S.view!=='wb'||S.stage!=='shots'){S.pick=false; S.picked=''; S.grid=false;}
  if (patch.stage && patch.stage !== prev.stage) { S.asset = null; S.filter = 'all'; S.pick = !!patch.pick; S.picked = patch.picked || ''; S.grid = !!patch.grid; }
  if (!inProject()) { S.agent = false; S.sub = null; }
  writeHash();
  const layer = wasProject !== inProject() ? (inProject() ? 'push' : 'pop') : null;
  renderSide(layer);
  renderMain(prev.view !== S.view || prev.stage !== S.stage || prev.proj !== S.proj);
  renderReview();
}
function renderMain(animate = true) {
  stopPlayback?.();
  const m = $('#main');
  document.body.dataset.view = S.view;
  if (S.view === 'lobby') m.innerHTML = lobbyHTML();
  else if (S.view === 'settings') m.innerHTML = settingsHTML();
  else if (S.view === 'psettings') m.innerHTML = psettingsHTML();
  else m.innerHTML = wbHTML();
  if (animate) { m.firstElementChild?.classList.add('enter'); }
  layout();
  mount();
  if(!inProject())renderReview();
  requestAnimationFrame(() => syncSegs(m));
  renderTaskCenter?.();
}
function mount() {
  if (S.view === 'wb') mountWB();
  if (S.view === 'settings') mountSettings();
  if (S.view === 'psettings') mountPSettings();
  if (S.view === 'lobby') mountLobby();
  renderAgentCol();
  if (S.view === 'wb' && S.vw) openViewer(S.vw, true);
}
