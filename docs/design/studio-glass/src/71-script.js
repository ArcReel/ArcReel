
let splitHintDismissed = false;
const SOURCES=[{name:'掌声寄存处 · 第一章.txt', kind:'novel', text:SOURCE.join('\n\n'), episodes:'第 1 集',changed:false}];
const sourceFile=()=>SOURCES[srcIndex];
let srcIndex=0, episodeTitle=EPISODES[0].t;
const kindName=k=>k==='screenplay'?'剧本':'小说';
const paras=()=>sourceFile().text.split(/\n+/).map(t=>t.trim()).filter(Boolean);
const sourceMap={s1:0,s2:1,s3:1,s4:2,s5:2,s6:3,s7:4,s8:4,s9:5};
function docNav(){
 const mode=S.reader?'read':S.src?'compare':'script';
 return `<div class="doc-tools"><div id="src-seg" class="seg">${[['script','正文'],['read','原文'],['compare','对照']].map(([k,t])=>`<button class="seg-btn ${mode===k?'on':''}" data-src="${k}" ${k==='compare'&&srcIndex!==0?'disabled data-tip="该文件尚未关联分集"':''}>${t}</button>`).join('')}</div>
 <button class="btn btn-soft btn-sm" id="source-upload">${ic('upload','i-xs')}导入原文</button></div>`;
}
function scriptHTML() {
  if(S.reader)return sourceReader();
  const sst = S.sst;
  const n = SHOTS.length, done = sst === 'full' ? n : 6;
  return { center: `
    <section class="island doc" id="doc">
      <header class="doc-head">
        <div class="dh-l">
          <h1>分镜脚本</h1>
          <div class="dh-meta"><span>${sst === 'full' ? n : done + ' / ' + n} 分镜</span><span>${totalDur()}s</span><span>分镜图生视频</span>${sst === 'stream' ? `<span class="gen-live"><i class="breath"></i>正在生成第 ${done + 1} 个分镜</span>` : sst === 'cut' ? `<span class="gen-cut">${ic('alert', 'i-xs')}生成中断</span>` : `<span class="saved">${ic('check', 'i-xs')}已自动保存</span>`}</div>
        </div>
        ${docNav()}
      </header>
      ${SOURCES[0].changed?`<div class="source-warn">原文已改 · 请核对本集脚本<button class="link" id="review-source">让 Agent 核对</button></div>`:''}
      ${sst === 'cut' ? `<div class="stream-cut">${ic('alert', 'i-sm')}<span><b>脚本生成在第 ${done + 1} 个分镜处中断</b><em>模型服务连接超时。已生成的 ${done} 个分镜已保存，可以照常编辑。</em></span><button class="btn btn-sm btn-primary" id="cont-gen">${ic('spark', 'i-xs')}继续生成剩余 ${n - done} 个分镜</button></div>` : ''}
      <div class="doc-scroll scroll"><div class="doc-body ${S.src ? 'with-src' : ''}" id="doc-body"></div></div>
    </section>`, insp: `<div class="outline scroll" id="outline"></div>` };
}
function blockHTML(s, i) {
  const [t, c] = stOf(s);

  const refs = [...s.chars.map(k => CHAR[k].name), s.scene, ...s.props];
  return `<article class="sb ${s.k === S.shot ? 'cur' : ''}" data-k="${s.k}">
    ${S.src ? `<blockquote class="sb-src">${srcIndex===0&&!sourceFile().replaced && sourceMap[s.k]!=null?`<button class="link mono" data-passage="${sourceMap[s.k]}">原文 ¶${sourceMap[s.k]+1} ↗</button>${esc(paras()[sourceMap[s.k]]||'')}`:'尚未关联原文段落'}</blockquote>` : ''}
    <div class="sb-card">
      <div class="sb-head">
        <span class="mono sb-id">${idOf(s.k)}</span>
        <input class="sb-title" value="${esc(s.title)}" aria-label="分镜标题">
        <span class="sb-lang">${s.size} · ${s.angle} · ${s.move} · <span class="mono">${s.dur}s</span></span>
        <span class="st ${c}">${t}</span>
        <button class="btn btn-icon btn-sm btn-ghost sb-more" aria-label="更多">${ic('more', 'i-sm')}</button>
      </div>
      <div class="sb-field"><span class="lbl">画面</span><div class="sb-text" contenteditable="plaintext-only" spellcheck="false">${esc(s.prompt)}</div></div>
      ${s.lines.length ? `<div class="sb-lines">${s.lines.map(l => `<div class="sb-line"><span class="who ${l.who === '画外音' ? 'vo' : ''}">${l.who}</span><div contenteditable="plaintext-only" spellcheck="false">${esc(l.t)}</div></div>`).join('')}</div>` : ''}
      <div class="sb-refs">${refs.filter(Boolean).map(r => `<span class="ref">@${r}</span>`).join('')}</div>
      <div class="hint-slot43">${dialogueHint(s)}</div>
    </div>
  </article>
  <div class="sb-ins" ${S.ep>1&&i===SHOTS.length-1?'hidden':''}><button data-ins="${i}">${ic('plus', 'i-xs')}插入分镜</button></div>`;
}
/* 流式：正在写的这一镜带光标，其后为骨架占位 */
function streamTail(done) {
  const s = SHOTS[done];
  return `<article class="sb streaming"><div class="sb-card"><div class="sb-head"><span class="mono sb-id">${idOf(s.k)}</span><b class="sb-title">${esc(s.title)}</b><span class="st run">生成中</span></div>
    <div class="sb-field"><span class="lbl">画面</span><div class="sb-text">${esc(s.prompt.slice(0, 28))}<i class="caret"></i></div></div></div></article>${skelHTML(SHOTS.length - done - 1)}
    <div class="stream-stop"><button class="btn btn-sm btn-line" id="stop-gen">${ic('stop', 'i-xs')}停止生成</button><span class="faint">已写好的分镜可以直接编辑，不会被覆盖</span></div>`;
}
const skelHTML = (n, cut) => Array.from({ length: n }, (_, i) => `<article class="sb skel ${cut ? 'cut' : ''}"><div class="sb-card"><span class="sk w30"></span><span class="sk w90"></span><span class="sk w70"></span>${cut && i === 0 ? '<em class="sk-note">未生成</em>' : ''}</div></article>`).join('');
function renderDoc() {
  const b = $('#doc-body'); if (!b) return;
  const done = S.sst === 'full' ? SHOTS.length : 6;
  b.innerHTML = SHOTS.slice(0, done).map(blockHTML).join('') + (S.sst === 'stream' ? streamTail(done) : S.sst === 'cut' ? skelHTML(SHOTS.length - done, true) : '');
  $$('.sb[data-k]', b).forEach(el => {
    const s = shotBy(el.dataset.k);
    el.addEventListener('focusin', () => { S.shot = s.k;S.draftFocus=false; $$('.sb', b).forEach(x => x.classList.toggle('cur', x === el)); refreshAgentContext(); });
    $('.sb-text', el).addEventListener('input', e => { const empty=!s.prompt.trim();if(hasImg(s)&&!s.stale&&!s.oldPrompt)s.before43=s.prompt;s.prompt = e.target.textContent;if(empty!==!s.prompt.trim())refreshTop(); if (hasImg(s) && !s.stale) { s.stale = true; const st = $('.sb-head .st', el); st.className = 'st warn'; st.textContent = '描述已改'; refreshTop(); renderOutline(); } });
    $$('.sb-line [contenteditable]',el).forEach((x,i)=>x.oninput=()=>{s.lines[i].t=x.innerText;s.hideHint=false;$('.hint-slot43',el).innerHTML=dialogueHint(s);renderOutline()});
    $('.sb-title', el).addEventListener('input', e => { s.title = e.target.value; });
    $('.sb-more',el).onclick=e=>{
     const p=openPop(e.currentTarget,`<button class="mi" id="new-line">${ic('plus','i-sm')}添加台词或旁白</button>${$('[data-split]',el)?'':`<button class="mi" id="split-shot">${ic('spark','i-sm')}让 Agent 拆成两镜</button>`}`,{align:'right'});
     $('#new-line',p).onclick=()=>{closePops();s.lines.push({who:'画外音',t:''});renderDoc();$(`.sb[data-k="${s.k}"] .sb-line:last-child [contenteditable]`)?.focus()};
     if($('#split-shot',p))$('#split-shot',p).onclick=()=>{closePops();openSession('new',`把 ${idOf(s.k)} 拆成两镜，保持对白连贯。`)};
    };
  });
  b.onclick=e=>{
    const btn=e.target.closest('[data-split],[data-dismiss],[data-extend]');if(!btn)return;
    const s=shotBy(btn.closest('.sb').dataset.k);S.shot=s.k;S.draftFocus=false;
    if(btn.hasAttribute('data-split'))return openSession('new',`把 ${idOf(s.k)} 拆成两镜，保持对白连贯。`);
    if(btn.hasAttribute('data-extend'))s.dur=+btn.dataset.extend;else s.hideHint=true;
    const sc=$('.doc-scroll'),top=sc.scrollTop;
    renderMain(false);$('.doc-scroll').scrollTop=top;
    $(`.sb[data-k="${s.k}"]`)?.scrollIntoView({block:'nearest'});renderSide();
  };
  $$('[data-passage]',b).forEach(x=>x.onclick=()=>{go({reader:true,src:false});jumpPara(+x.dataset.passage)});
  $$('[data-ins]', b).forEach(x => x.onclick = () => {S.shot=SHOTS[+x.dataset.ins].k;insertShot()});
}
function renderOutline() {
  const o = $('#outline'); if (!o) return;
  const tot = totalDur();
  const counts = {}; SHOTS.forEach(s => s.chars.forEach(c => counts[c] = (counts[c] || 0) + 1));
  const hints = SHOTS.filter(s => speakSec(s) > s.dur && !splitHintDismissed);
  const att = SHOTS.filter(s => s.st === 'fail');
  const stale = SHOTS.filter(s => s.stale && hasImg(s));
  o.innerHTML = `
    <div class="pane-h"><b>本集概览</b></div>
    <div class="ol-sec"><div class="ol-h">本集节奏</div>
      <div class="ol-rhythm">${SHOTS.map((s, i) => `<button class="olr ${s.k === S.shot ? 'on' : ''} ${S.sst !== 'full' && i >= 6 ? 'pend' : ''}" data-k="${s.k}" style="height:${12 + s.dur * 9}px" data-tip="${idOf(s.k)} · ${s.dur}s"></button>`).join('')}</div>
      <div class="ol-axis mono faint"><span>${idOf(SHOTS[0].k)}</span><span>${idOf(SHOTS.at(-1).k)}</span></div></div>
    <div class="ol-sec"><div class="ol-h">出场</div>
      ${Object.entries(counts).map(([k, n]) => `<div class="ol-cast">${CHAR[k].img ? `<img src="${CHAR[k].img}" alt="">` : `<span class="ph">${ic('user', 'i-xs')}</span>`}<b>${CHAR[k].name}</b><span class="faint">${n} 镜</span>${CHAR[k].img ? '<span class="st ok">有设定图</span>' : '<span class="st idle">缺设定图</span>'}</div>`).join('')}</div>
    <div class="ol-sec"><div class="ol-h">历史</div><button class="ol-hist">${ic('history', 'i-sm')}<span>12 次自动保存 · 2 个命名版本</span>${ic('chev-r', 'i-xs')}</button></div>`;
  $$('.olr', o).forEach(b => b.onclick = () => { S.shot = b.dataset.k; refreshAgentContext();$(`.sb[data-k="${b.dataset.k}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' }); $$('.olr', o).forEach(x => x.classList.toggle('on', x === b)); $$('.sb').forEach(x => x.classList.toggle('cur', x.dataset.k === b.dataset.k)); });
  $$('[data-goassets]', o).forEach(b => b.onclick = () => go({ stage: 'assets' }));
}
function mountScript() {
  $$('[data-src]').forEach(b=>b.onclick=()=>{if(b.dataset.src!=='read')srcIndex=0;go({reader:b.dataset.src==='read',src:b.dataset.src==='compare'});});
  $('#source-upload').onclick=()=>importSource();
  if(S.reader){mountReader();return;}
  const rev=$('#review-source');if(rev)rev.onclick=()=>openSession('new','请根据新版原文核对第 1 集脚本，先列出差异。');
  renderDoc(); renderOutline();
  const cg = $('#cont-gen'); if (cg) cg.onclick = () => { go({ sst: 'stream' }); toast('从第 7 个分镜继续生成，前 6 个不受影响'); };
  const sg = $('#stop-gen'); if (sg) sg.onclick = () => go({ sst: 'cut' });
}

// 草稿保留原文，首镜使用整稿或当前选段，其后可追加空镜或继续用选段建镜。
function otherEpisode(){
 const n=SHOTS.length;
 return {center:`<section class="island doc draft43">
  <header class="doc-head"><div class="dh-l"><h1>脚本草稿</h1>${n?`<div class="dh-meta">${n} 分镜 · ${totalDur()}s</div>`:''}</div>
    <div class="draft-actions43"><button class="btn btn-sm btn-line" id="draft-agent">${ic('spark','i-xs')}让 Agent 拆分</button>
    <button class="btn btn-sm btn-primary" id="draft-add" ${needs('shot-order')}>${ic('plus','i-xs')}<span>${n?'添加下一镜':'手动添加第一镜'}</span></button></div></header>
  <div class="doc-scroll scroll"><div class="draft-paper43">
    <textarea class="ep-draft42 scroll" placeholder="写下这一集的故事…" aria-label="本集草稿">${esc(episodeDrafts[S.ep]||'')}</textarea>
    <div class="draft-note43">${ic('info','i-xs')}${n?'选中草稿文字可继续建镜，原文会保留。':'选中文字可用选段建镜。未选择时，第一镜会带入整篇草稿。'}</div>
  </div><div class="doc-body" id="doc-body"></div></div></section>`};
}
function mountEpisodeDraft(){
 const ep=S.ep,area=$('.ep-draft42'),add=$('#draft-add'),agent=$('#draft-agent');
 const selected=()=>area.value.slice(area.selectionStart,area.selectionEnd).trim();
 function sync(){
   $('span',add).textContent=selected()?'用选段建镜':SHOTS.length?'添加下一镜':'手动添加第一镜';
   agent.disabled=!area.value.trim();agent.dataset.tip=agent.disabled?'请先写下草稿':'把本集草稿交给 Agent 拆分';
 }
 area.oninput=()=>{episodeDrafts[ep]=area.value;sync()};
 area.onfocus=()=>{S.draftFocus=true;refreshAgentContext()};
 area.onselect=area.onkeyup=area.onmouseup=area.onselectionchange=sync;
 add.onmousedown=e=>e.preventDefault();
 add.onclick=()=>{
   const no=nextShotNo(),k='ep'+ep+'s'+no,prompt=selected()||(!SHOTS.length?area.value.trim():'');
   SHOTS.push({ep,k,no,title:'新分镜',prompt,vprompt:'',chars:[],props:[],scene:'',lines:[],st:'todo',ver:0,dur:4,angle:'平视',size:'中景',move:'固定'});
   S.shot=k;S.draftFocus=false;writeHash();renderMain(false);renderSide();
   const row=$(`.sb[data-k="${k}"]`);
   row.scrollIntoView({block:'nearest'});$('.sb-text',row).focus({preventScroll:true});
 };
 agent.onclick=()=>{S.draftFocus=true;openSession('new',`请把第 ${ep} 集的脚本草稿拆成分镜${SHOTS.length?'，保留已有镜头':''}。\n${area.value.trim()}`)};
 sync();renderDoc();
}
function durationOptions(){return MODEL_SEL.video==='Veo 3.1 Fast'?[4,6,8]:[3,4,5,6,8]}
function dialogueHint(s){
 const seconds=speakSec(s);if(seconds<=s.dur||s.hideHint)return '';
 const next=S.vm&&durationOptions().find(x=>x>=seconds);
 return `<div class="sb-hint">${ic('info','i-sm')}<span>台词约 ${seconds.toFixed(1)} 秒，当前只有 ${s.dur} 秒。${next?'':S.vm?'当前模型最长支持 '+durationOptions().at(-1)+' 秒，建议拆镜。':'未配置视频模型，可先拆镜。'}</span>
 <div class="hint-actions43">${next?`<button class="btn btn-sm btn-soft" data-extend="${next}">延长到 ${next} 秒</button>`:''}
 <button class="btn btn-sm btn-line" data-split="${s.k}">${ic('spark','i-xs')}拆成两镜</button><button class="btn btn-sm btn-ghost" data-dismiss>忽略</button></div></div>`;
}

