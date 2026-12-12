
function initTimeline(){return {
  originalOrder:SHOTS.map(s=>s.k).join(','),orderMuted:null,
  clips: SHOTS.map((s, i) => ({ cid: 'c' + (i + 1), k: s.k, dur: s.dur, in: 0, motion: s.move === '后拉' ? '缓拉' : s.move === '缓摇' ? '上移' : '缓推', speed: 1 })),
  trans: S.ep===1?{c4:'叠化'}:{}, t: 0, playing: false, sel: { type: 'v', id: 'c1' }, zoom: 1, snap: true, hist: [], fut: [], tab: 'media',
  music: { vol: 32, fin: 1.5, fout: 2.5, duck: true }, voice: { vol: 100 }, subs: true, mute: {}, seq: Math.max(SHOTS.length+1,10),
  buf: new Set(['c1']), loading: null, pe: false
}}
let ED=episodes43[1].timeline=initTimeline();
const kindOf = c => { const s = shotBy(c.k); return s.st === 'video' ? 'video' : hasImg(s) ? 'anim' : 'sketch'; };
const KIND_T = { video: '视频', anim: '图片加运镜', sketch: '文字占位卡' };
const edTotal = () => ED.clips.reduce((a, c) => a + c.dur, 0);
const fmt = t => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, '0')}`;
function clipAt(t) { let a = 0; for (const c of ED.clips) { if (t < a + c.dur) return { c, start: a, lt: t - a }; a += c.dur; } const c = ED.clips[ED.clips.length - 1]; return c ? { c, start: a - c.dur, lt: c.dur } : null; }
function startOf(cid) { let a = 0; for (const c of ED.clips) { if (c.cid === cid) return a; a += c.dur; } return 0; }
function snapshot() { ED.hist.push(JSON.stringify({ clips: ED.clips, trans: ED.trans })); if (ED.hist.length > 50) ED.hist.shift(); ED.fut = []; }
function restore(str) { const o = JSON.parse(str); ED.clips = o.clips; ED.trans = o.trans; }

function editHTML() {
  return { insp: `<div class="clip-insp" id="clip-insp"></div>`, center: `<section class="edit" id="edit">
    <aside class="island bin" id="bin"></aside>
    <section class="island player" id="player">
      <div class="pl-stage"><div class="pl-frame" id="pl-frame"></div><div class="pl-edit glass" id="pl-edit" hidden></div></div>
      <div class="pl-ctl">
        <span class="mono pl-time"><b id="pl-cur">0:00.0</b><span> / <span id="pl-tot">${fmt(edTotal())}</span></span></span>
        <div class="pl-mid">
          <button class="btn btn-icon btn-ghost" id="pl-prev" data-tip="上一片段" aria-label="上一片段">${ic('skip-b')}</button>
          <button class="pl-play" id="pl-play" data-tip="播放 / 暂停 <span class=kbd>空格</span>" aria-label="播放">${ic('play')}</button>
          <button class="btn btn-icon btn-ghost" id="pl-next" data-tip="下一片段" aria-label="下一片段">${ic('skip-f')}</button>
        </div>
        <div class="pl-right">
          <button class="btn btn-sm btn-ghost" id="pl-pe" aria-label="改描述" data-tip="改这一镜的描述并重新生成，不离开剪辑">${ic("pen", "i-xs")}改描述</button>
          <span class="pl-ratio mono">9:16</span>
        </div>
      </div>
    </section>
    <section class="island timeline" id="timeline">
      <div id="order-diff" class="order-diff" hidden><span>分镜顺序已更新，时间线保持原样</span><button class="link" id="dismiss-order" aria-label="关闭提示">知道了</button></div>
      <div class="tl-bar">
        <button class="btn btn-icon btn-sm btn-ghost" id="tl-undo" data-tip="撤销 <span class=kbd>⌘Z</span>" aria-label="撤销">${ic('undo', 'i-sm')}</button>
        <button class="btn btn-icon btn-sm btn-ghost" id="tl-redo" data-tip="重做 <span class=kbd>⇧⌘Z</span>" aria-label="重做">${ic('redo', 'i-sm')}</button>
        <span class="tl-sep"></span>
        <button class="btn btn-icon btn-sm btn-ghost" id="tl-split" data-tip="在播放头处分割 <span class=kbd>S</span>" aria-label="分割">${ic('scissors', 'i-sm')}</button>
        <button class="btn btn-icon btn-sm btn-ghost" id="tl-del" data-tip="删除片段 <span class=kbd>⌫</span>" aria-label="删除">${ic('trash', 'i-sm')}</button>
        <span class="tl-sep"></span>
        <button class="btn btn-icon btn-sm btn-ghost ${ED.snap ? 'on-t' : ''}" id="tl-snap" data-tip="吸附" aria-label="吸附">${ic('magnet', 'i-sm')}</button>
        <span class="tl-hint faint" id="tl-hint">拖动排序 · 拖两端裁剪 · 回看已载入的片段立即播放</span>
        <span class="tl-legend"><span><i class="k-video"></i>视频</span><span><i class="k-anim"></i>图片加运镜</span><span><i class="k-sketch"></i>文字占位卡</span></span>
        <div class="tl-zoom"><input type="range" class="range" id="z-range" min="60" max="400" value="${ED.zoom * 100}" aria-label="缩放"></div>
        <button class="btn btn-sm btn-soft" id="tl-export">${ic('download', 'i-xs')}导出…</button>
      </div>
      <div class="tl-main">
        <div class="tl-heads">
          <div class="th-ruler"></div>
          ${[['v', 'film', '视频'], ['a', 'mic', '台词'], ['t', 'text', '字幕'], ['m', 'music', '音乐']].map(([k, i, t]) => `<div class="th th-${k === 'm' ? 'mu' : k}"><span>${ic(i, 'i-xs')}${t}</span><button class="th-m ${ED.mute[k] ? 'off' : ''}" data-mute="${k}" aria-label="${t}开关">${ic(k === 't' ? 'eye' : k === 'v' ? 'eye' : 'volume', 'i-xs')}</button></div>`).join('')}
        </div>
        <div class="tl-scroll scroll" id="tl-scroll"><div class="tl-canvas" id="tl-canvas"></div></div>
      </div>
    </section>
  </section>` };
}
let PPS = 20;
function computePPS() {
  const sc = $('#tl-scroll'); if (!sc) return;
  const fit = (sc.clientWidth - 40) / (edTotal() + 2);
  PPS = Math.max(8, fit * ED.zoom);
}
function waveSVG(seed, w, h, dense = 1) {
  const n = Math.max(6, Math.floor(w / (3.2 / dense)));
  let d = ''; let x = 0; const step = w / n;
  for (let i = 0; i < n; i++) { const v = Math.abs(Math.sin(i * 0.7 + seed) * 0.6 + Math.sin(i * 0.23 + seed * 2) * 0.4); const hh = Math.max(1.5, v * h * 0.9); d += `M${x.toFixed(1)} ${((h - hh) / 2).toFixed(1)}v${hh.toFixed(1)}`; x += step; }
  return `<svg class="wave" viewBox="0 0 ${w.toFixed(0)} ${h}" preserveAspectRatio="none"><path d="${d}"/></svg>`;
}
function renderTimeline() {
  const cv = $('#tl-canvas'); if (!cv) return;
  $('#order-diff').hidden=storyOrder()===ED.originalOrder||storyOrder()===ED.orderMuted;
  $('#dismiss-order').onclick=()=>{ED.orderMuted=storyOrder();$('#order-diff').hidden=true};
  computePPS();
  const tot = edTotal();
  const W = Math.max($('#tl-scroll').clientWidth, (tot + 2) * PPS + 40);
  const major = PPS > 60 ? 1 : PPS > 24 ? 5 : 10;
  const minor = PPS > 60 ? 0.5 : PPS > 24 ? 1 : 2;
  let ticks = '';
  for (let t = 0; t <= tot + 2; t += major) ticks += `<span class="tk" style="left:${t * PPS}px">${fmt(t).replace(/\.0$/, '')}</span>`;
  let x = 0;
  const vclips = ED.clips.map((c, i) => {
    const s = shotBy(c.k), k = kindOf(c), w = c.dur * PPS, src = srcOf(s);
    const nTiles = Math.max(1, Math.min(14, Math.ceil(w / 34)));
    const tiles = k === 'sketch' ? '' : Array.from({ length: nTiles }, () => `<span class="tile"><img src="${src.src}" style="object-position:${src.o};transform:scale(${src.sc});transform-origin:${src.o}" alt="" draggable="false"></span>`).join('');
    const sel = ED.sel.type === 'v' && ED.sel.id === c.cid;
    const tr = ED.trans[c.cid];
    const h = `<div class="clip v k-${k} ${sel ? 'sel' : ''} ${markCls(c.k)} ${k === 'video' && ED.buf.has(c.cid) ? 'buf' : ''}" data-cid="${c.cid}" style="left:${x}px;width:${w}px">
      <div class="strip">${tiles}</div>
      <span class="cl-lbl"><b class="mono">${'S'+pad(shotBy(c.k).no)}</b>${w > 74 ? `<span>${c.dur.toFixed(1)}s</span>` : ''}</span>
      ${k !== 'video' && w > 96 ? `<span class="cl-kind">${KIND_T[k]}</span>` : ''}
      <span class="h hl" data-h="l"></span><span class="h hr" data-h="r"></span>
    </div>${i > 0 ? `<button class="tr ${tr ? 'on' : ''}" data-tr="${c.cid}" style="left:${x}px" data-tip="${tr ? '转场：' + tr : '添加转场'}" aria-label="转场">${ic('tr', 'i-xs')}</button>` : ''}`;
    x += w; return h;
  }).join('');
  x = 0;
  const aclips = [], tclips = [];
  ED.clips.forEach(c => {
    const s = shotBy(c.k); const st = x; x += c.dur * PPS;
    if (!s.lines.length || c.dur < 1) return;
    const txt = s.lines.map(l => l.t).join(' ');
    const len = Math.min(c.dur - 0.4, Math.max(1.2, txt.length * 0.26));
    const w = len * PPS, l = st + 0.2 * PPS;
    const selA = ED.sel.type === 'a' && ED.sel.id === c.cid, selT = ED.sel.type === 't' && ED.sel.id === c.cid;
    aclips.push(`<div class="clip a ${selA ? 'sel' : ''}" data-cid="${c.cid}" data-type="a" style="left:${l}px;width:${w}px">${waveSVG(shotIdx(c.k) + 1, w, 18)}<span class="cl-t">${s.lines[0].who}</span></div>`);
    tclips.push(`<div class="clip t ${selT ? 'sel' : ''}" data-cid="${c.cid}" data-type="t" style="left:${l}px;width:${w}px"><span class="cl-t">${esc(txt)}</span></div>`);
  });
  const mw = tot * PPS;
  const selM = ED.sel.type === 'm';
  cv.style.width = W + 'px';
  cv.innerHTML = `
    <div class="ruler" id="ruler" style="--mj:${major * PPS}px;--mn:${minor * PPS}px">${ticks}</div>
    <div class="track tv ${ED.mute.v ? 'muted' : ''}">${vclips}</div>
    <div class="track ta ${ED.mute.a ? 'muted' : ''}">${aclips.join('')}</div>
    <div class="track tt ${ED.mute.t ? 'muted' : ''}">${tclips.join('')}</div>
    <div class="track tm ${ED.mute.m ? 'muted' : ''}"><div class="clip m ${selM ? 'sel' : ''}" data-type="m" data-cid="bgm" style="left:0;width:${mw}px">
      <span class="fade fi" style="width:${ED.music.fin * PPS}px"></span><span class="fade fo" style="width:${ED.music.fout * PPS}px"></span>
      ${waveSVG(3.3, mw, 18, .7)}<span class="cl-t">${ic('music', 'i-xs')}夜巡 · 低弦 · ${ED.music.vol}%</span></div></div>
    <div class="playhead" id="playhead" style="left:${ED.t * PPS}px"><span class="ph-knob"></span></div>
    <div class="ins-mark" id="ins-mark"></div>`;
  $('#pl-tot') && ($('#pl-tot').textContent = fmt(tot));
}
function renderPlayer(force) {
  const f = $('#pl-frame'); if (!f) return;
  const at = clipAt(ED.t); if (!at) return;
  const { c, lt } = at; const s = shotBy(c.k); const k = kindOf(c);
  if (force || f.dataset.cid !== c.cid || f.dataset.kind !== k) {
    const changed = f.dataset.cid !== c.cid;
    f.dataset.cid = c.cid; f.dataset.kind = k;
    if (changed && k === 'video' && !ED.buf.has(c.cid)) { ED.loading = c.cid; setTimeout(() => { ED.buf.add(c.cid); ED.loading = null; $('#pl-load')?.remove(); if (S.stage === 'edit') renderTimeline(); }, 650); }
    const src = srcOf(s);
    f.innerHTML = `${k === 'sketch' ? `${sketchHTML(s)}<div class="pl-card"><b>${esc(s.title)}</b><em>${esc(s.prompt.slice(0, 40))}${s.prompt.length>40?"…":""}</em></div>` : `<img class="kb" id="kb" src="${src.src}" style="object-position:${src.o};transform-origin:${src.o}" alt="" draggable="false">`}
      <span class="badge glass-media tl">${ic(k === 'video' ? 'video' : k === 'anim' ? 'image' : 'pen', 'i-xs')}${KIND_T[k]}</span>
      <span class="badge glass-media tr mono">${idOf(c.k)}</span>
      ${markHTML(c.k) ? `<div class="ag-on-frame">${markHTML(c.k)}</div>` : ''}
      ${ED.loading === c.cid ? `<div class="pl-load" id="pl-load"><span class="spin"></span>首次载入</div>` : ''}
      <div class="sub" id="pl-sub"></div>`;
  }
  const kb = $('#kb', f);
  if (kb) {
    const p = clamp(lt / c.dur, 0, 1); const sc = srcOf(s).sc;
    const m = k === 'video' ? 'video' : c.motion;
    const z = m === '缓拉' ? 1.10 - .08 * p : m === '静止' ? 1 : m === '左移' || m === '右移' || m === '上移' ? 1.08 : m === 'video' ? 1.02 + .035 * p : 1 + .08 * p;
    const tx = m === '左移' ? 3 - 6 * p : m === '右移' ? -3 + 6 * p : 0, ty = m === '上移' ? 3 - 6 * p : 0;
    kb.style.transform = `scale(${(sc * z).toFixed(4)}) translate(${tx}%, ${ty}%)`;
    const tr = ED.trans[c.cid];
    kb.style.opacity = tr && lt < .35 ? (tr === '叠化' ? .35 + lt / .35 * .65 : 1) : 1;
    kb.style.filter = tr === '闪白' && lt < .25 ? `brightness(${1 + (1 - lt / .25) * 1.5})` : tr === '黑场' && lt < .3 ? `brightness(${lt / .3})` : 'none';
  }
  const sub = $('#pl-sub', f);
  if (sub) {
    const show = ED.subs && !ED.mute.t && s.lines.length && lt > .2 && lt < Math.min(c.dur - .2, .2 + Math.max(1.2, s.lines.map(l => l.t).join(' ').length * .26));
    const txt = s.lines.length ? (s.lines.length > 1 && lt > c.dur / 2 ? s.lines[1] : s.lines[0]) : null;
    sub.innerHTML = show && txt ? `<span>${esc(txt.t)}</span>` : '';
  }
  $('#pl-cur') && ($('#pl-cur').textContent = fmt(ED.t));
  const ph = $('#playhead'); if (ph) ph.style.left = ED.t * PPS + 'px';
}
let raf = 0, last = 0;
function stopPlayback() { ED.playing = false; cancelAnimationFrame(raf); const b = $('#pl-play'); if (b) b.innerHTML = ic('play'); }
function togglePlay() {
  if (ED.playing) { stopPlayback(); return; }
  if (ED.t >= edTotal() - .05) ED.t = 0;
  ED.playing = true; last = performance.now(); $('#pl-play').innerHTML = ic('pause');
  const loop = now => {
    if (!ED.playing) return;
    ED.t = Math.min(edTotal(), ED.t + (now - last) / 1000); last = now;
    renderPlayer(); followPlayhead();
    if (ED.t >= edTotal()) { stopPlayback(); return; }
    raf = requestAnimationFrame(loop);
  };
  raf = requestAnimationFrame(loop);
}
function followPlayhead() {
  const sc = $('#tl-scroll'); if (!sc) return; const x = ED.t * PPS;
  if (x > sc.scrollLeft + sc.clientWidth - 60) sc.scrollLeft = x - 120;
}
function seek(t) { ED.t = clamp(t, 0, edTotal()); renderPlayer(); }

/* ---------- 素材库 ---------- */
function renderBin() {
  const b = $('#bin'); if (!b) return;
  const tabs = [['media', 'film', '素材'], ['audio', 'music', '音频']];
  let body = '';
  if (ED.tab === 'media') body = `<div class="bin-h"><b>源素材预览</b><span class="faint">${SHOTS.length}</span></div><div class="bin-grid">${SHOTS.map(s => { const k = kindOf({ k: s.k }); return `<button class="bin-item" data-k="${s.k}" data-tip="预览源素材 · ${idOf(s.k)} · ${esc(s.title)}">${frameHTML(s, { badges: `<span class="bi-k k-${k}"></span><span class="bi-d mono">${s.dur}s</span>` })}<span class="bi-t mono">${'S'+pad(s.no)}</span></button>`; }).join('')}</div>
    <div class="bin-note">${ic('info', 'i-xs')}<span>${SHOTS.filter(s => s.st !== 'video').length} 个分镜还没有视频，暂用分镜图或文字占位卡；生成后自动替换，时间线不用重排。</span></div>`;
  if (ED.tab === 'audio') body = `<div class="bin-h"><b>音乐</b></div>${[['夜巡 · 低弦', '悬疑 · 1:12', true], ['空椅圆舞曲', '古典 · 0:58'], ['谢幕前一拍', '氛围 · 2:04']].map(([n, m, on]) => `<div class="aud ${on ? 'on' : ''}"><button class="vplay" aria-label="试听">${ic('play', 'i-xs')}</button><span><b>${n}</b><em>${m}</em></span>${on ? '<span class="st ok">使用中</span>' : '<button class="btn btn-sm btn-ghost">使用</button>'}</div>`).join('')}
    <div class="bin-h" style="margin-top:14px"><b>台词与画外音</b></div><div class="aud"><span class="vplay">${ic('mic', 'i-xs')}</span><span><b>${SHOTS.filter(s => s.lines.length).length} 段</b><em>按角色音色自动配音</em></span><span class="st ok">已配音</span></div>`;

  b.innerHTML = `<div class="bin-tabs">${tabs.map(([k, i, t]) => `<button class="bt ${ED.tab === k ? 'on' : ''}" data-tab="${k}">${ic(i, 'i-sm')}<span>${t}</span></button>`).join('')}</div><div class="bin-body scroll">${body}</div>`;
  $$('[data-tab]', b).forEach(x => x.onclick = () => { ED.tab = x.dataset.tab; renderBin(); });
  $$('.bin-item', b).forEach(x=>x.onclick=()=>{stopPlayback();S.shot=x.dataset.k;openViewer(shotBy(S.shot).st==='video'?'vid':'img')});
}

/* ---------- 属性 ---------- */
function renderClipInsp() {
  const b = $('#clip-insp'); if (!b) return;
  const sel = ED.sel;
  if (sel.type === 'm') {
    b.innerHTML = `<div class="ci-head"><span class="ci-ic m">${ic('music', 'i-sm')}</span><div><b>夜巡 · 低弦</b><em>音乐 · ${fmt(edTotal())}</em></div></div>
      <div class="ci-body scroll">
        ${sliderRow('音量', 'vol', ED.music.vol, 0, 100, '%')}${sliderRow('淡入', 'fin', ED.music.fin, 0, 5, 's', .5)}${sliderRow('淡出', 'fout', ED.music.fout, 0, 5, 's', .5)}
        <label class="ci-tg"><span><b>人声避让</b><em>台词出现时自动压低音乐</em></span><button class="switch ${ED.music.duck ? 'on' : ''}" id="duck" aria-label="人声避让"></button></label>
      </div>`;
    bindSliders(b, (k, v) => { ED.music[k] = v; renderTimeline(); });
    $('#duck', b).onclick = e => { ED.music.duck = !ED.music.duck; e.currentTarget.classList.toggle('on', ED.music.duck); };
    return;
  }
  const c = ED.clips.find(x => x.cid === sel.id) || ED.clips[0]; if (!c) { b.innerHTML = ''; return; }
  const s = shotBy(c.k), k = kindOf(c);
  if (sel.type === 'a' || sel.type === 't') {
    b.innerHTML = `<div class="ci-head"><span class="ci-ic ${sel.type}">${ic(sel.type === 'a' ? 'mic' : 'text', 'i-sm')}</span><div><b>${sel.type === 'a' ? '台词配音' : '字幕'} · ${idOf(c.k)}</b><em>跟随主轨片段 ${'S'+pad(shotBy(c.k).no)}</em></div></div>
      <div class="ci-body scroll">
        ${s.lines.map(l => `<div class="sec"><div class="field-label">${l.who}${sel.type === 'a' ? `<span class="aside">${l.who === '画外音' ? '旁白音色' : (Object.values(CHAR).find(x => x.name === l.who) ? '角色音色' : '默认音色')}</span>` : ''}</div><textarea class="textarea" rows="2">${esc(l.t)}</textarea></div>`).join('')}
        ${sel.type === 'a' ? `${sliderRow('音量', 'vvol', ED.voice.vol, 0, 150, '%')}<div class="sec"><div class="field-label">语速</div><div class="seg seg-square">${['0.9x', '1.0x', '1.1x', '1.2x'].map((v, i) => `<button class="seg-btn ${i === 1 ? 'on' : ''}">${v}</button>`).join('')}</div></div>` : `<div class="sec"><div class="field-label">样式</div><div class="seg seg-square">${['电影白字', '描边', '底框'].map((v, i) => `<button class="seg-btn ${i === 0 ? 'on' : ''}">${v}</button>`).join('')}</div></div>`}
      </div>
      <div class="ci-foot">${sel.type === 'a' ? `<button class="btn btn-soft grow">${ic('refresh', 'i-sm')}重新配音<span class="cost">¥0.02</span></button>` : ''}</div>`;
    bindSliders(b, (kk, v) => { ED.voice.vol = v; });
    $$('.seg', b).forEach(sg => $$('.seg-btn', sg).forEach(x => x.onclick = () => { $$('.seg-btn', sg).forEach(y => y.classList.toggle('on', y === x)); syncSegs(b); }));
    requestAnimationFrame(() => syncSegs(b));
    return;
  }
  const src = srcOf(s);
  const imgGate=pendingApproval(s.k)?'等待审批':s.q||s.st==='run'?'已有任务':!s.prompt.trim()?'先填写画面描述':'';
  const unsupported=S.vm&&!durationOptions().includes(s.dur);
  b.innerHTML = `
    <div class="pane-h"><b>片段属性</b></div>
    <div class="ci-head"><span class="ci-thumb">${frameHTML(s)}</span><div><b>${idOf(c.k)} · ${esc(s.title)}</b><em><span class="kdot k-${k}"></span>${KIND_T[k]} · 起点 ${fmt(startOf(c.cid))}</em></div></div>
    <div class="ci-body scroll">
      ${k !== 'video' ? `<div class="ci-callout">${ic(k === 'anim' ? 'image' : 'pen', 'i-sm')}<span>${k === 'anim' ? '还没有视频，正用分镜图加运动预演，节奏确认后再生成。' : '还没有分镜图，先用文字占位卡占住时长，出图后自动替换。'}</span></div>` : ''}
      <div class="sec"><div class="field-label">片段时长<span class="aside mono">${c.dur.toFixed(1)}s</span></div></div>
      ${k === 'video' ? `<div class="sec"><div class="field-label">入点<span class="aside mono">${c.in.toFixed(1)}s / 源 ${s.dur}s</span></div><div class="bar"><i style="margin-left:${c.in / s.dur * 100}%;width:${c.dur / s.dur * 100}%"></i></div></div>` : ''}
      ${k !== 'sketch' ? `<div class="sec"><div class="field-label">${k === 'video' ? '速度' : '预演运动'}</div><div class="seg seg-square seg-fill" id="ci-motion">${(k === 'video' ? ['0.5x', '1x', '1.5x', '2x'] : ['缓推', '缓拉', '左移', '上移', '静止']).map(v => `<button class="seg-btn ${(k === 'video' ? (c.speed + 'x') === v : c.motion === v) ? 'on' : ''}" data-mv="${v}">${v}</button>`).join('')}</div></div>` : ''}
      <div class="sec"><div class="field-label">画面</div>${sliderRow('缩放', 'zoom', 100, 80, 160, '%', 1, true)}</div>
    </div>
    <div class="ci-foot">
      ${k==='sketch'?`<button class="btn btn-primary grow" data-geni ${imgGate?'disabled':''}><small class="mono">${idOf(s.k)}</small>${imgGate||'生成分镜图 '+yuan(quote([],'image').price)}</button>`:
      `<button class="btn btn-primary grow" data-genv ${s.vq?'disabled':''}><small class="mono">${idOf(s.k)}</small>${s.vq?'已有任务':!S.vm?'配置视频模型':s.stale?'先更新分镜图':unsupported?'调整时长':(k==='video'?'重生成视频 ':'生成视频 ')+yuan(quote([s],'video',true).total)}</button>`}
    </div>`;
  bindSliders(b, (kk, v, commit) => {
    if (kk === 'dur') { if (commit) snapshot(); c.dur = Math.round(v * 10) / 10; renderTimeline(); renderPlayer(true); }
  });
  $$('[data-mv]', b).forEach(x => x.onclick = () => { if (k === 'video') c.speed = parseFloat(x.dataset.mv); else c.motion = x.dataset.mv; $$('[data-mv]', b).forEach(y => y.classList.toggle('on', y === x)); syncSegs(b); seek(startOf(c.cid) + .01); if (!ED.playing) togglePlay(); });
  const gv=$('[data-genv]',b);if(gv)gv.onclick=()=>!S.vm?needVideoModel():s.stale||unsupported?locateTarget(s.k):videoTask(s);
  const gi = $('[data-geni]', b); if (gi) gi.onclick = () => { runGen(c.k, () => { if (S.stage === 'edit') { renderTimeline(); renderPlayer(true); renderClipInsp(); renderBin(); } toast(`${idOf(c.k)} 分镜图已就绪，预演已自动更新`); }); };
  requestAnimationFrame(() => syncSegs(b));
}
function sliderRow(label, key, v, min, max, unit, step = 1, noop) {
  const p = (v - min) / (max - min) * 100;
  return `<div class="sec sl"><div class="field-label">${label}<span class="aside mono" data-out="${key}">${step < 1 ? (+v).toFixed(1) : v}${unit}</span></div><input type="range" class="range" data-sl="${key}" min="${min}" max="${max}" step="${step}" value="${v}" style="--p:${p}%" aria-label="${label}"></div>`;
}
function bindSliders(root, fn) {
  $$('[data-sl]', root).forEach(r => {
    const upd = commit => { const v = +r.value; r.style.setProperty('--p', (v - r.min) / (r.max - r.min) * 100 + '%'); const o = $(`[data-out="${r.dataset.sl}"]`, root); if (o) o.textContent = (+r.step < 1 ? v.toFixed(1) : v) + o.textContent.replace(/^[\d.]+/, ''); fn(r.dataset.sl, v, commit); };
    r.addEventListener('pointerdown', () => fn(r.dataset.sl, +r.value, true));
    r.oninput = () => upd(false);
  });
}

/* ---------- 时间线交互：pointer events 实现选择 / 拖动排序 / 两端裁剪 / 拖动播放头 ---------- */
function bindTimeline() {
  const cv = $('#tl-canvas'); if (!cv) return;
  cv.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    const sc = $('#tl-scroll');
    const xOf = ev => ev.clientX - cv.getBoundingClientRect().left;
    const trBtn = e.target.closest('.tr');
    if (trBtn) {
      const cid = trBtn.dataset.tr;
      const p = openPop(trBtn, ['无', '叠化', '闪白', '黑场'].map(t => `<button class="mi" data-t="${t}">${t}${(ED.trans[cid] || '无') === t ? ic('check', 'i-sm') : ''}</button>`).join(''), { align: 'center', up: true });
      $$('[data-t]', p).forEach(m => m.onclick = () => { snapshot(); if (m.dataset.t === '无') delete ED.trans[cid]; else ED.trans[cid] = m.dataset.t; closePops(); renderTimeline(); renderClipInsp(); seek(startOf(cid)); });
      return;
    }
    if (e.target.closest('.ruler') || e.target.closest('.playhead')) {
      stopPlayback();
      const mv = ev => { seek(xOf(ev) / PPS); };
      mv(e); cv.setPointerCapture(e.pointerId);
      cv.onpointermove = mv; cv.onpointerup = () => { cv.onpointermove = cv.onpointerup = null; };
      return;
    }
    const clip = e.target.closest('.clip');
    if (!clip) { seek(xOf(e) / PPS); return; }
    const type = clip.dataset.type || 'v';
    ED.sel = { type, id: clip.dataset.cid };
    $$('.clip.sel', cv).forEach(x => x.classList.remove('sel')); clip.classList.add('sel');
    renderClipInsp();
    if (type !== 'v') { if (type !== 'm') seek(startOf(clip.dataset.cid) + .25); return; }
    const c = ED.clips.find(x => x.cid === clip.dataset.cid); const s = shotBy(c.k); const k = kindOf(c);
    const h = e.target.closest('.h')?.dataset.h;
    const x0 = e.clientX; const orig = { dur: c.dur, in: c.in };
    cv.setPointerCapture(e.pointerId);
    let moved = false;
    if (h) {
      snapshot();
      cv.onpointermove = ev => {
        const dt = (ev.clientX - x0) / PPS; moved = true;
        if (h === 'r') {
          const max = k === 'video' ? s.dur - c.in : 12;
          let d = clamp(orig.dur + dt, 1, max);
          if (ED.snap) { const end = startOf(c.cid) + d; if (Math.abs(end - ED.t) * PPS < 7) d = ED.t - startOf(c.cid); }
          c.dur = Math.round(d * 10) / 10;
        } else {
          if (k === 'video') { const ni = clamp(orig.in + dt, 0, orig.in + orig.dur - 1); c.in = Math.round(ni * 10) / 10; c.dur = Math.round((orig.dur - (c.in - orig.in)) * 10) / 10; }
          else c.dur = Math.round(clamp(orig.dur - dt, 1, 12) * 10) / 10;
        }
        renderTimeline(); renderPlayer(true);
        $('#tl-hint').textContent = `${idOf(c.k)} · ${c.dur.toFixed(1)}s${k === 'video' ? ` · 入点 ${c.in.toFixed(1)}s` : ''}`;
      };
      cv.onpointerup = () => { cv.onpointermove = cv.onpointerup = null; if (!moved) ED.hist.pop(); renderClipInsp(); $('#tl-hint').textContent = '已裁剪 · ⌘Z 撤销'; };
      return;
    }
    const idx = ED.clips.indexOf(c);
    let target = idx;
    cv.onpointermove = ev => {
      const dx = ev.clientX - x0;
      if (!moved && Math.abs(dx) < 4) return;
      if (!moved) { moved = true; clip.classList.add('drag'); stopPlayback(); }
      clip.style.transform = `translateX(${dx}px)`;
      const mid = startOf(c.cid) * PPS + dx + c.dur * PPS / 2;
      let acc = 0; target = 0;
      ED.clips.forEach((o, i) => { if (o === c) return; const m = (acc + o.dur / 2) * PPS; if (mid > m) target = i < idx ? i + 1 : i; acc += o.dur; });
      target = clamp(target, 0, ED.clips.length - 1);
      const rest = ED.clips.filter(o => o !== c); let px = 0; for (let i = 0; i < target; i++) px += rest[i].dur * PPS;
      const im = $('#ins-mark'); im.style.left = px + 'px'; im.classList.add('on');
    };
    cv.onpointerup = () => {
      cv.onpointermove = cv.onpointerup = null;
      if (!moved) { seek(Math.max(startOf(c.cid), Math.min(startOf(c.cid) + c.dur - .05, xOf(e) / PPS))); return; }
      if (target !== idx) { snapshot(); ED.clips.splice(idx, 1); ED.clips.splice(target, 0, c); $('#tl-hint').textContent = `已把 ${idOf(c.k)} 移到第 ${target + 1} 位 · ⌘Z 撤销`; }
      renderTimeline(); renderPlayer(true); renderClipInsp();
    };
  });
}
function splitAtPlayhead() {
  const at = clipAt(ED.t); if (!at || at.lt < .3 || at.c.dur - at.lt < .3) { $('#tl-hint').textContent = '播放头离片段边缘太近，无法分割'; return; }
  snapshot();
  const { c, lt } = at; const i = ED.clips.indexOf(c);
  const b = { ...c, cid: 'c' + (++ED.seq), in: c.in + lt, dur: Math.round((c.dur - lt) * 10) / 10 };
  c.dur = Math.round(lt * 10) / 10;
  ED.clips.splice(i + 1, 0, b); ED.sel = { type: 'v', id: b.cid };
  renderTimeline(); renderClipInsp(); $('#tl-hint').textContent = `已在 ${fmt(ED.t)} 分割 ${idOf(c.k)}`;
}
function deleteSel() {
  if (ED.sel.type !== 'v' || ED.clips.length <= 1) return;
  snapshot(); const i = ED.clips.findIndex(c => c.cid === ED.sel.id); if (i < 0) return;
  const [c] = ED.clips.splice(i, 1); ED.sel = { type: 'v', id: (ED.clips[i] || ED.clips[i - 1]).cid };
  ED.t = Math.min(ED.t, edTotal());
  renderTimeline(); renderPlayer(true); renderClipInsp(); toast(`已删除片段 ${idOf(c.k)}`, { label: '撤销', fn: undo });
}
function undo() { if (!ED.hist.length) return; ED.fut.push(JSON.stringify({ clips: ED.clips, trans: ED.trans })); restore(ED.hist.pop()); renderTimeline(); renderPlayer(true); renderClipInsp(); }
function redo() { if (!ED.fut.length) return; ED.hist.push(JSON.stringify({ clips: ED.clips, trans: ED.trans })); restore(ED.fut.pop()); renderTimeline(); renderPlayer(true); renderClipInsp(); }
function mountEdit() {
  renderBin(); renderTimeline(); renderPlayer(true); renderClipInsp(); bindTimeline();
  $('#pl-play').onclick = togglePlay;
  $('#pl-prev').onclick = () => { const at = clipAt(ED.t); const i = ED.clips.indexOf(at.c); seek(at.lt > .5 ? at.start : startOf(ED.clips[Math.max(0, i - 1)].cid)); };
  $('#pl-next').onclick = () => { const at = clipAt(ED.t); const i = ED.clips.indexOf(at.c); if (i < ED.clips.length - 1) seek(startOf(ED.clips[i + 1].cid)); };
  $('#tl-undo').onclick = undo; $('#tl-redo').onclick = redo;
  $('#tl-split').onclick = splitAtPlayhead; $('#tl-del').onclick = deleteSel;
  $('#tl-snap').onclick = e => { ED.snap = !ED.snap; e.currentTarget.classList.toggle('on-t', ED.snap); };
  const zr = $('#z-range');
  const setZ = z => { ED.zoom = clamp(z, .6, 4); zr.value = ED.zoom * 100; zr.style.setProperty('--p', (ED.zoom * 100 - 60) / 340 * 100 + '%'); renderTimeline(); renderPlayer(); };
  zr.style.setProperty('--p', (ED.zoom * 100 - 60) / 340 * 100 + '%');
  zr.oninput = () => setZ(zr.value / 100);
  $('#tl-export').onclick = () => exportModal();
  $('#pl-pe').onclick = () => togglePE();
  $$('[data-mute]').forEach(b => b.onclick = () => { const k = b.dataset.mute; ED.mute[k] = !ED.mute[k]; b.classList.toggle('off', ED.mute[k]); renderTimeline(); renderPlayer(true); });
  const ro = new ResizeObserver(() => { if ($('#tl-canvas')) { renderTimeline(); renderPlayer(); } });
  ro.observe($('#tl-scroll'));
}
document.addEventListener('keydown', e => {
  if (S.view !== 'wb' || S.stage !== 'edit' || e.target.closest('input, textarea, [contenteditable]')) return;
  if (e.code === 'Space') { e.preventDefault(); togglePlay(); }
  if (e.key === 's' || e.key === 'S') splitAtPlayhead();
  if (e.key === 'Backspace' || e.key === 'Delete') deleteSel();
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); }
});


function togglePE(force) {
  const box = $('#pl-edit'); if (!box) return;
  ED.pe = typeof force === 'boolean' ? force : !ED.pe;
  $('#pl-pe')?.classList.toggle('on-t', ED.pe);
  if (!ED.pe) { box.hidden = true; return; }
  stopPlayback();
  const { c } = clipAt(ED.t); const s = shotBy(c.k); const k = kindOf(c);
  const vid = k === 'video';
  box.hidden = false;
  box.innerHTML = `<div class="pe-h"><b>${idOf(c.k)} · ${esc(s.title)}</b><span class="faint">${vid ? '视频动作' : '画面描述'} · 改动写回脚本</span><button class="btn btn-icon btn-sm btn-ghost" id="pe-x" aria-label="关闭">${ic('x', 'i-sm')}</button></div>
    <textarea class="textarea" id="pe-t" rows="3">${esc(vid ? s.vprompt : s.prompt)}</textarea>
    <div class="pe-act"><span class="faint">${vid ? '新视频生成好之前，时间线继续用当前版本' : '新图生成好之前，预演继续用旧图'}</span><button class="btn btn-sm btn-ghost" id="pe-save">只保存描述</button><button class="btn btn-sm btn-primary" id="pe-go">${ic('spark', 'i-xs')}${idOf(s.k)} ${vid ? '重生成视频' : '重生成分镜图'}<span class="cost">${yuan(vid?quote([s],'video',true).total:quote([],'image').price)}</span></button></div>`;
  const submit=$('#pe-go',box), gate=pendingApproval(s.k)?'等待审批':s.q||s.vq||s.st==='run'?'已有任务':vid&&(!S.vm||!quote([s],'video',true).n)?'暂不可生成视频':'';
  if(gate){submit.disabled=true;submit.textContent=gate}
  else if(!vid){const sync=()=>submit.disabled=!$('#pe-t',box).value.trim();$('#pe-t',box).oninput=sync;sync()}
  $('#pe-x', box).onclick = () => togglePE(false);
  $('#pe-save', box).onclick = () => { const v = $('#pe-t', box).value; if (vid) s.vprompt = v; else { if(v!==s.prompt&&hasImg(s)){if(!s.stale&&!s.oldPrompt)s.before43=s.prompt;s.stale=true} s.prompt = v; } togglePE(false); refreshTop();renderClipInsp();toast(`已保存 ${idOf(c.k)} 的描述`); };
  $('#pe-go', box).onclick = () => {
    const v = $('#pe-t', box).value; if (vid) s.vprompt = v; else s.prompt = v;
    togglePE(false);
    if(vid){videoTask(s);return}
    runGen(c.k);
  };
  $('#pe-t', box).focus();
}

/* ---------- 导出：如实说明成品里有什么 ---------- */
const storyOrder=()=>SHOTS.map(s=>s.k).join(',');
function exportComposition() {
  const n = { video: 0, anim: 0, sketch: 0 };
  ED.clips.forEach(c => n[kindOf(c)]++);
  return n;
}
function exportModal() {
  ED=episodes43[S.ep].timeline??=initTimeline();
  const n = exportComposition(), tot = ED.clips.length;
  const imgs = SHOTS.filter(hasImg).length, miss = tot - n.video;
  const plan=deliveryQuote();
  const covered=ED.clips.filter(c=>plan.videos.exec.some(x=>x.s.k===c.k)).length;
  const scope=`还缺 ${miss} 段，本次可生成 ${covered} 段${plan.images.n?'，另补 '+plan.images.n+' 张图':''} · ${yuan(plan.total)}${miss>covered?`<br>其余 ${miss-covered} 段后续另计`:''}`;
  const bar = (parts) => `<div class="comp-bar">${parts.filter(p => p[1]).map(([cls, v, t]) => `<i class="k-${cls}" style="flex:${v}" data-tip="${t} ${v}"></i>`).join('')}</div>`;
  /* 每一项：[key, 标题, 说明, 可用?, 不可用原因] —— 不可用的不算未完成，只说明缺什么 */
  const items = [
    ['pack', '图片包', `${imgs} 张分镜图 · 每个分镜一张 PNG，另附角色与场景设定图`, imgs > 0, ''],
    ['sheet', '分镜表 PDF', `${SHOTS.length} 个分镜 · 每页 6 镜，含台词、镜头语言与时长；没有图的以文字占位卡出现`, true, ''],
    ['previs', '预演 MP4', `${fmt(edTotal())} · ${n.video} 段视频 + ${n.anim} 张分镜图加运动 + ${n.sketch} 张文字占位卡；画面里标出哪些段还不是视频`, true, ''],
    ['jy', '剪映草稿', '保留 4 条轨道、字幕与转场，之后可在剪映里替换片段', true, ''],
    ['final','成片 MP4','所有片段均为视频',miss===0&&S.vm,!S.vm?'需要视频模型，成片要求每个片段都是视频':scope]
  ];
  const def = 'previs';
  const body = `<div class="comp"><b>现有素材</b><span>${n.video} 段视频 · ${imgs} 张分镜图 · ${SHOTS.length - imgs} 个分镜只有文字</span>${bar([['video', n.video, '视频'], ['anim', n.anim, '分镜图'], ['sketch', n.sketch, '文字占位卡']])}</div>
    <div class="ex-opts ex-list">${items.map(([k, t, d, ok, why]) => `<label class="ex-o ${k === def ? 'on' : ''} ${ok ? '' : 'dis'}" data-ex="${k}" ${ok ? '' : 'aria-disabled="true"'}><span class="qn-r"></span><span><b>${t}</b><em>${ok ? d : `<span class="ex-why">${why||'生成分镜图后可用'}</span>`}</em></span>${ok||k!=='final' ? '' : (!S.vm ? `<button class="btn btn-sm btn-soft" data-cfg>${ic('plug', 'i-xs')}去配置</button>` : `<button class="btn btn-sm btn-soft" data-vid>补片明细 ›</button>`)}</label>`).join('')}</div>
    <div class="ex-note">${ic('info', 'i-xs')}<span>导出本身不新增生成费用。成片补缺仅预估本次可提交项。</span></div>`;
  modal(`<div class="modal-head"><span class="mh-ic">${ic('download', 'i-lg')}</span><div><h3>导出</h3><p class="muted">${currentEpisodeTitle()}</p></div></div>
    <div class="modal-body">${body}</div>
    <div class="modal-foot"><button class="btn btn-ghost" data-c>取消</button><button class="btn btn-primary" data-go>${ic('download', 'i-sm')}<span id="ex-btn">导出预演 MP4</span></button></div>`,
  (m, close) => {
    $('[data-c]', m).onclick = close;
    $('[data-go]', m).onclick = () => { const t = $('#ex-btn', m).textContent; close();outputTask(t); };
    const v = $('[data-vid]', m); if (v) v.onclick = e => { e.preventDefault(); close(); deliveryPreview(); };
    const c = $('[data-cfg]', m); if (c) c.onclick = e => { e.preventDefault(); close(); go({ view: 'settings', sec: 'providers', from: 'project' }); };
    $$('.ex-o:not(.dis)', m).forEach(o => o.onclick = () => { $$('.ex-o', m).forEach(x => x.classList.toggle('on', x === o)); $('#ex-btn', m).textContent = '导出' + $('b', o).textContent; });
  });
}
