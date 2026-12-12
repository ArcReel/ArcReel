
const KIND = { character: { t: '角色', ratio: '3 / 4', cls: 'portrait' }, scene: { t: '场景', ratio: '16 / 9', cls: 'wide' }, prop: { t: '道具', ratio: '1 / 1', cls: 'square' } };
const findAsset = k => { for (const [kind, arr] of Object.entries(ASSETS)) { const a = arr.find(x => x.k === k); if (a) return { a, kind }; } return null; };
let assetSug = true;
const ASSET_ST = { locked: ['有设定图', 'ok'], todo: ['缺设定图', 'idle'], run: ['生成中', 'run'] };
function assetImg(a, kind) {
  if (a.st === 'run') return `<div class="frame a-img">${sketchHTML({ size: kind === 'character' ? '中景' : '全景' })}<div class="shimmer"></div><div class="a-run glass-media"><span class="mono" data-aprog="${a.k}">${a.progress || 10}%</span></div></div>`;
  if (!a.img) return `<div class="frame a-img a-empty"><div class="a-empty-in">${ic(kind === 'character' ? 'user' : kind === 'scene' ? 'image' : 'box', 'i-xl')}</div></div>`;
  return `<div class="frame a-img ${kind === 'character' ? 'on-paper' : ''}"><img class="ph" style="--o:${a.o || '50% 30%'};--sc:${a.s || 1};${kind === 'character' ? 'object-fit:contain' : ''}" src="${a.img}" alt="${a.name}"></div>`;
}
function assetActions(a) {
  return a.st === 'todo' ? [['spark', '生成设定图', 'gen', yuan(COST.asset)], ['upload', '上传参考图', 'up']]
    : [['refresh', '重新生成', 'gen', yuan(COST.asset)], ['upload', '替换为上传图', 'up']];
}
function assetsHTML() {
  const st = assetStats();
  return { center: `
    <section class="assets" id="assets">
      <div class="as-scroll scroll">
        <div class="as-inner">
          <header class="as-hero">
            <div class="ah-l">
              <span class="eyebrow">项目资产 · 6 集共用</span>
              <h2>先有设定图，再出分镜</h2>
              <p class="muted">引用角色、场景或道具时，设定图能帮助不同集数保持人物和画风一致。可以先跳过，之后再补。</p>
            </div>
            <div class="ah-r">
              <div class="ah-ring" style="--p:${st.locked / st.all.length * 100}"><b class="num">${st.locked}<em>/${st.all.length}</em></b><span>有设定图</span></div>

            </div>
          </header>
          ${st.todo.length ? `<div class="as-miss" id="as-miss">
            ${ic('alert', 'i-sm')}<span class="am-t"><b>第 1 集缺设定图</b><em>这些资产出现在 ${SHOTS.filter(s => st.todo.some(a => s.chars.some(c => CHAR[c].name === a.name) || s.scene === a.name || s.props.includes(a.name))).length} 个分镜里；先补设定图，分镜里的人物和场景更稳定</em></span>
            <button class="btn btn-sm btn-primary" id="am-gen">${ic('spark', 'i-xs')}生成 ${st.todo.length} 张<span class="cost">${yuan(st.todo.length * COST.asset)}</span></button>
          </div>` : ''}
          ${assetSug ? `<div class="as-suggest">
            <span class="orb sm">${ic('spark')}</span>
            <span><b>Agent 从第 2–3 集原文里识别到 1 个新角色「洛晴」</b><em>出现在 4 个分镜，建议现在加入项目资产</em></span>
            <button class="btn btn-sm btn-soft" id="add-sug">加入资产</button><button class="btn btn-sm btn-ghost" id="dis-sug">忽略</button>
          </div>` : ''}
          ${Object.entries(KIND).map(([kind, v]) => `
            <section class="as-sec">
              <div class="as-sec-h"><h3>${v.t}</h3><span class="faint">有设定图 ${ASSETS[kind].filter(a => a.st === 'locked').length}/${ASSETS[kind].length} · 建议画幅 ${v.ratio.replace(' / ', ':')}</span><span class="sp"></span><button class="btn btn-sm btn-ghost">${ic('plus', 'i-sm')}新建${v.t}</button></div>
              <div class="as-grid ${v.cls}">${ASSETS[kind].map(a => { const [t, c] = ASSET_ST[a.st]; return `
                <article class="acard ${S.asset === a.k ? 'on' : ''}" data-a="${a.k}" tabindex="0">
                  <div class="acard-img" style="aspect-ratio:${v.ratio}">${assetImg(a, kind)}
                    ${a.st === 'locked' && S.asset!==a.k ? `<span class="badge glass-media tl">v${a.ver}</span>` : ''}${a.inEp === false ? `<span class="badge glass-media tr">本集未出场</span>` : ''}

                  </div>
                  <div class="acard-foot"><div class="af-t"><b>${a.name}</b>${a.k===S.asset?'':`<span class="st ${c}">${t}</span>`}</div><span class="af-m">${a.role} · <span class="mono">${a.eps}</span> · ${a.uses} 镜</span></div>
                </article>`; }).join('')}</div>
            </section>`).join('')}
        </div>
      </div>
    </section>`, insp: `<div class="drawer" id="drawer"></div>` };
}
function renderDrawer() {
  const d = $('#drawer'); if (!d) return;
  const f = findAsset(S.asset); if (!f) { d.innerHTML = ''; return; }
  const { a, kind } = f; const v = KIND[kind]; const [t, c] = ASSET_ST[a.st];
  d.innerHTML = `
    <div class="dr-head"><div><span class="eyebrow">${v.t}</span><h3>${a.name}</h3></div><span class="st pill ${c}">${t}</span><button class="btn btn-icon btn-sm btn-ghost" id="dr-x" aria-label="关闭">${ic('x', 'i-sm')}</button></div>
    <div class="dr-body scroll">
      <div class="dr-img ${v.cls}" style="aspect-ratio:${v.ratio}">${assetImg(a, kind)}</div>
      ${a.ver > 1 ? `<div class="dr-vers">${Array.from({ length: a.ver }, (_, i) => `<button class="dv ${i === a.ver - 1 ? 'on' : ''}" style="aspect-ratio:${v.ratio}"><img src="${a.img}" style="object-fit:${kind === 'character' ? 'contain' : 'cover'};filter:${i === a.ver - 1 ? 'none' : 'saturate(.5) brightness(.95)'}" alt=""><span>v${i + 1}</span></button>`).join('')}</div>` : ''}
      <div class="dr-acts">${assetActions(a).map(([i, l, k, cost], j) => `<button class="btn ${j === 0 ? 'btn-primary' : 'btn-soft'} btn-sm" data-aact="${k}">${ic(i, 'i-xs')}${l}${cost ? `<span class="cost">${cost}</span>` : ''}</button>`).join('')}</div>
      <div class="sec"><div class="field-label">外观描述</div><textarea class="textarea" rows="4" placeholder="例如：白色立领制服，习惯侧身为人留门">${esc(a.desc)}</textarea></div>
      ${kind === 'character' ? `
        <div class="sec"><div class="field-label">声音</div><div class="voice"><button class="vplay" aria-label="试听">${ic('play', 'i-xs')}</button><span><b>${a.voice}</b><em>音色绑定到角色，角色造型共用</em></span><button class="btn btn-sm btn-ghost">更换</button></div></div>
        <div class="sec"><div class="field-label">角色造型<span class="aside">共享身份与声音</span></div>
          ${a.derivs.length ? a.derivs.map(x => `<div class="deriv"><span class="dph">${ic('user', 'i-xs')}</span><b>${x.n}</b><span class="st idle">缺设定图</span></div>`).join('') : '<div class="faint">暂无</div>'}
          <button class="btn btn-sm btn-ghost" style="margin-top:6px">${ic('plus', 'i-xs')}新增角色造型</button></div>` : ''}
      <div class="sec"><div class="field-label">出场</div>
        <div class="dr-uses">${SHOTS.filter(s => s.chars.some(c => CHAR[c].name === a.name) || s.scene === a.name || s.props.includes(a.name)).map(s => `<button class="du" data-k="${s.k}" data-tip="${idOf(s.k)} · ${esc(s.title)}">${frameHTML(s)}</button>`).join('') || '<span class="faint">本集未出场</span>'}</div></div>
    </div>`;
  $('#dr-x', d).onclick = () => { S.asset = null; writeHash(); rerenderAssets(); };
  $$('[data-aact]', d).forEach(b => b.onclick = () => assetAct(a, b.dataset.aact));
  $$('.du', d).forEach(b => b.onclick = () => { S.shot = b.dataset.k; go({ stage: 'shots' }); });

}
function assetAct(a, k) {
  if (k === 'gen') genAsset(a);
  else toast('此资产操作仅演示入口');
}
function genAsset(a) {
  if(a.st==='run')return;
  const task=registerTask('asset',a.k,'设定图 · '+a.name,COST.asset,{asset:a.k,st:'run',p:6});
  a.st = 'run'; a.progress = 6; rerenderAssets();
  const tick = () => {
    a.progress = Math.min(100, a.progress + 9 + Math.round(Math.random() * 9));
    task.p=a.progress;if(S.tc)renderTaskCenter();
    if (a.progress >= 100) {
      task.st='done';renderSide();renderTaskCenter();
      a.st = 'locked'; a.ver = (a.ver || 0) + 1;
      if (!a.img) { a.img = a.k === 'waiter' ? IMG.shot : a.k === 'voucher' ? IMG.shot : IMG.cover; a.o = a.k === 'waiter' ? '22% 58%' : a.k === 'voucher' ? '72% 82%' : a.k === 'banquet' ? '72% 40%' : '30% 50%'; a.s = a.k === 'waiter' ? 2.1 : a.k === 'voucher' ? 2.8 : 1.2; if (a.k === 'waiter') { CHAR.waiter.img = IMG.shot; } }
      rerenderAssets(); refreshTop(); return;
    }
    $$(`[data-aprog="${a.k}"]`).forEach(e => e.textContent = a.progress + '%');
    setTimeout(tick, 380);
  };
  setTimeout(tick, 380);
}
function batchAssets() {
  const todo = assetStats().todo;
  modal(`<div class="modal-head"><div><h3>补齐第 1 集设定图</h3><p class="muted">只列出本集引用、缺图且未在生成的资产。</p></div></div>
  <div class="modal-body">${todo.map(a=>`<label class="asset-line"><input type="checkbox" checked data-assetpay="${a.k}">${pair(a.name,assetRefs(a).map(s=>idOf(s.k)).join('、'))}<span class="mono">${yuan(COST.asset)}</span></label>`).join('')}
  <div class="cl-sum"><span>Seedream 4.0 · 火山方舟</span><b id="asset-total"></b></div></div><div class="modal-foot"><button class="btn btn-ghost" data-x>取消</button><button class="btn btn-primary" data-ok></button></div>`,(m,close)=>{
    const selected=()=>todo.filter(a=>$(`[data-assetpay="${a.k}"]`,m).checked&&assetStats().todo.includes(a));
    const ok=$('[data-ok]',m),update=()=>{const n=selected().length;ok.disabled=!n;ok.textContent='生成 '+n+' 张';$('#asset-total').textContent='预计 '+yuan(n*COST.asset)};
    $$('[data-assetpay]',m).forEach(b=>b.onchange=update);update();$('[data-x]',m).onclick=close;
    ok.onclick=()=>{const rows=selected();close();if(S.stage!=='assets')go({stage:'assets'});rows.forEach(a=>genAsset(a))};
  });
}
function rerenderAssets() {
  if (S.view !== 'wb' || S.stage !== 'assets') return;
  const sc = $('.as-scroll')?.scrollTop || 0;
  const st = assetsHTML();
  $('#center').innerHTML = st.center;
  const pi = $('#pane-insp'); if (pi) $('#drawer', pi).outerHTML = st.insp;
  layout(); mountAssets(); refreshTop();
  $('.as-scroll').scrollTop = sc;
}
function mountAssets() {
  renderDrawer();
  $$('.acard').forEach(c => {
    c.onclick = e => {
      S.asset = c.dataset.a; writeHash(); rerenderAssets(); refreshAgentContext();
    };
  });
  $$('[data-miss]').forEach(b => b.onclick = () => { S.asset = b.dataset.miss; writeHash(); rerenderAssets(); refreshAgentContext(); });
  const ag = $('#am-gen'); if (ag) ag.onclick = () => batchAssets();
  const as = $('#add-sug'); if (as) as.onclick = () => { assetSug = false; ASSETS.character.push({ k: 'qing', inEp:false,name: '洛晴', role: '洛安的妹妹 · 第 2–3 集', img: null, st: 'todo', eps: 'E2–E3', uses: 4, voice: '—', ver: 0, desc: '', derivs: [] }); rerenderAssets(); refreshTop(); toast('已加入「洛晴」，还缺设定图'); };
  const ds = $('#dis-sug'); if (ds) ds.onclick = () => { assetSug = false; $('.as-suggest').remove(); };
}
