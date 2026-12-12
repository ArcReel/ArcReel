/* =====================================================================
   工作台：单行顶栏（本集 · 四阶段 · 下一步 · Agent）+ 三段式主体（左栏 · 中区 · 右侧停靠区）
   「下一步」只从项目事实实时推导，不是流程状态机；动词写确定的动作，有费用就显示费用
   ===================================================================== */
const STAGES = [
  { id: 'script', n: 1, t: '脚本' }, { id: 'assets', n: 2, t: '资产' }, { id: 'shots', n: 3, t: '分镜' }, { id: 'edit', n: 4, t: '剪辑' }
];
function assetRefs(a){return SHOTS.filter(s=>s.chars.includes(a.k)||s.scene===a.name||s.props.includes(a.name))}
function assetStats() {
  const all = [...ASSETS.character, ...ASSETS.scene, ...ASSETS.prop];
  return { all, locked: all.filter(a => a.st === 'locked').length, todo: all.filter(a => a.st==='todo' && !a.img && assetRefs(a).length>0) };
}
function stageMeta(id) {
  if (S.proj === 'idea') return { meta: id === 'script' ? '原文草稿' : '—', done: false };
  if (id === 'script') return { meta: `${SHOTS.length} 分镜`, done: S.sst === 'full' };
  if (id === 'assets') { const a = assetStats(); return { meta: `${a.locked}/${a.all.length}`, done: a.locked === a.all.length }; }
  if (id === 'shots') { const n = SHOTS.filter(s => hasImg(s) && !s.stale).length; return { meta: `${n}/${SHOTS.length}`, done: n === SHOTS.length }; }
  const v = SHOTS.filter(s => s.st === 'video').length;
  return { meta: S.vm ? `${v} 段视频` : '预演', done: false };
}
/* 按创作顺序排。图像与视频使用同一可执行清单。 */
function projectFacts() {
 const out=[], opt=[], running=SHOTS.filter(s=>s.st==='run'||s.q||s.vq);
 const a=assetStats(), gap=quote(SHOTS,'image'), vid=quote(SHOTS,'video');
 if(S.ep===1&&SOURCES[0].changed)out.push({k:'source',g:'01  脚本',txt:'核对原文变更',why:'原文或文件类型有变化',btn:'核对',fn:()=>{srcIndex=0;go({stage:'script',reader:true})}});
 if(S.ep===1&&S.sst!=='full') out.push({k:'script',g:'01  脚本',txt:S.sst==='cut'?'继续写完本集脚本':'查看脚本进度',why:'已完成的分镜仍可修改',btn:'查看',fn:()=>go({stage:'script'})});
 if(a.todo.length) out.push({k:'asset',g:'02  资产',txt:`补齐 ${a.todo.length} 张设定图`,why:a.todo.map(x=>x.name).join('、'),cost:a.todo.length*COST.asset,fn:batchAssets});
 const g='03  分镜';
 for(const s of SHOTS){
   const issue=issueFor(s);
   if(issue)out.push({k:'issue-'+s.k,g,txt:idOf(s.k)+' '+issue.reason,issue});
 }
 if(gap.n) out.push({k:'img',g,txt:`补齐本集缺图（${gap.n} 张）`,why:'已有图、排队中和失败的分镜均跳过',cost:gap.total,fn:()=>batchDialog(SHOTS,'image')});
 if(S.vm && vid.n) opt.push({k:'vid',g,txt:`生成本集缺失视频（${vid.n} 段）`,why:'可选 · 仅使用与描述一致的分镜图',cost:vid.total,fn:()=>batchDialog(SHOTS,'video')});
 if(!S.vm) opt.push({k:'novm',g,txt:'生成视频需要视频模型',why:'可选 · 不影响写脚本、出图或导出预演',fn:()=>go({view:'settings',sec:'providers',from:'project'}),btn:'去配置'});
 if(S.stage!=='edit')opt.push({k:'export',g:'04  剪辑',txt:'导出本集',why:'图片包、分镜表 PDF、预演 MP4 或剪映草稿',fn:()=>exportModal(),btn:'导出'});
 // 只列出本屏尚未提供的操作。批量和单镜按对象区分。
 const omit=new Set();
 if(S.view==='wb'){
   if(S.stage==='assets')omit.add('asset');
   if(S.stage==='script'){omit.add('script');omit.add('source')}
   if(S.stage==='shots')omit.add('novm');
   if(S.stage==='edit')omit.add('novm');
 }
 return {totalPending:out.length,out:out.filter(f=>!omit.has(f.k)),opt:opt.filter(f=>!omit.has(f.k)),running};
}
function nextStep() { const f = projectFacts(); return f.out[0] || f.opt[0]||{txt:'本集已就绪'}; }
const episodeDrafts={2:'琥珀宫的取声窗只开一刻钟。洛安把券塞进去，窗口却退回一张妹妹洛晴的值班表。',3:'空椅一把把折起，像琴键按下。洛晴站在最后一排，朝哥哥做了个噤声的手势。',27:'洛安数到第二十七个寄存格。格子里只有一颗蓝纽扣。\n\n他贴近柜门，听见妹妹在里面数拍。'};
function topHTML() {
  if (S.proj!=='idea'&&S.ep>1&&!SHOTS.length)return `<div class="crumb"><span class="t"><b>${currentEpisodeTitle()}</b><span class="crumb-project">掌声寄存处</span></span></div>
    <nav class="seg stages" aria-label="创作阶段">${STAGES.map(s=>`<button class="seg-btn ${s.id==='script'?'on':''}" disabled data-stage="${s.id}" ${s.id!=='script'?'data-tip="先建至少一镜" title="先建至少一镜"':'aria-current="step"'}><span class="n">${s.n}</span><span class="st-t">${s.t}</span></button>`).join('')}</nav><span class="lock43">${ic('lock','i-xs')}先建至少一镜</span>`;
  if (S.proj === 'idea') return ideaTopHTML();
  const { out, opt, running, totalPending } = projectFacts();
  const nx = nextStep();
  return `
    <div class="crumb"><span class="t"><b>${S.ep===1&&S.stage==='script'&&!S.reader?`第 1 集 · <span contenteditable="plaintext-only" id="ep-title" aria-label="分集标题" spellcheck="false">${esc(episodeTitle)}</span>`:currentEpisodeTitle()}</b><span class="crumb-project">掌声寄存处</span></span></div>
    <nav class="seg stages" aria-label="创作阶段">
      ${STAGES.map(s => { const m = stageMeta(s.id); const on = S.stage === s.id;
        return `<button class="seg-btn ${on ? 'on' : ''} ${m.done && !on ? 'done' : ''}" data-stage="${s.id}" ${on ? 'disabled aria-current="step"' : ''}>
          <span class="n">${m.done && !on ? ic('check', 'i-xs') : s.n}</span><span class="st-t">${s.t}</span>${on?'':`<span class="meta">${m.meta}</span>`}</button>`; }).join('')}
    </nav>
    <div class="top-actions">
      <button class="btn btn-sm btn-ghost drawer-tog" id="drawer-tog" hidden data-tip="检查器在这个宽度下收成抽屉">${ic('panel', 'i-sm')}<span>详情</span></button>
      ${return43?`<button class="next" id="back-issue"><span class="nx-action">‹ ${returnLabel()}</span></button>`:`<button class="next ${totalPending ? 'has-attn' : ''}" id="next-btn" aria-haspopup="dialog" data-tip="${esc(nx.txt)}" data-tip-side="bottom">
        ${totalPending?`<span class="nx-k">${totalPending} 项待处理</span>`:''}<span class="nx-action">下一步</span><span class="go">${ic('chev-d')}</span></button>`}
    </div>`;
}
function ideaTopHTML() {
  return `<div class="crumb"><span class="t"><b>${esc(IDEA_PROJ.t)}</b><span>从一句灵感开始 · 还没有分集</span></span></div>
    <nav class="seg stages" aria-label="创作阶段">${STAGES.map(s => `<button class="seg-btn ${S.stage === s.id ? 'on' : ''}" data-stage="${s.id}" ${s.id !== 'script' ? 'disabled' : ''}><span class="n">${s.n}</span><span class="st-t">${s.t}</span><span class="meta">${s.id === 'script' ? '原文草稿' : '—'}</span></button>`).join('')}</nav>
    <div class="top-actions"><span class="next idea-next42" id="next-btn"><span class="nx-action">下一步</span><span class="txt">${IDEA.accepted?'阅读正文':AG.qa.step < 3 ? '确定故事方向':IDEA.stream < IDEA.parts.length ? '阅读故事稿' : '确认分集大纲'}</span></span></div>`;
}

/* ---------- 主体：[左栏] [中区] [检查器]。Agent 在侧栏旁边，不在这里 ---------- */
const INSP_T = { script: '本集概览', assets: '资产详情', shots: '分镜详情', edit: '片段属性' };
function wbHTML() {
  const st = S.ep>1&&S.stage==='script'?otherEpisode():S.proj === 'idea' ? ideaStage() : S.stage === 'script' ? scriptHTML() : S.stage === 'assets' ? assetsHTML() : S.stage === 'shots' ? shotsHTML() : editHTML();
  return `<div class="wb">
    <header class="wb-top glass" id="wb-top">${topHTML()}</header>
    <section class="wb-body" id="wb-body" data-stage="${S.stage}">
      ${st.left || ''}
      <div class="center" id="center">${st.center}</div>
      ${st.insp ? `<aside class="pane island" id="pane-insp" aria-label="${INSP_T[S.stage] || '详情'}"><span class="rz" data-rz="iw" aria-hidden="true"></span><button hidden id="drawer-close" aria-label="关闭详情" class="btn btn-icon btn-sm btn-ghost">${ic("x","i-sm")}</button>${st.insp}</aside>` : ''}
    </section>
  </div>`;
}
function refreshTop() { const t = $('#wb-top'); if (!t) return; t.innerHTML = topHTML(); bindTop(); layout(); requestAnimationFrame(() => syncSegs(t)); }
function setDrawer(on) {
  S.drawer=on; layout();
  if(S.stage==='edit'){renderTimeline();renderPlayer(true);renderBin();}
  syncSegs(); (on?$('#drawer-close'):$('#drawer-tog'))?.focus({preventScroll:true});
}
function bindTop() {
  $$('#wb-top [data-stage]').forEach(b => b.onclick = () => go({ stage: b.dataset.stage }));
  const title=$('#ep-title');if(title)title.oninput=e=>{episodeTitle=e.target.innerText;renderSide()};
  if($('#next-btn')&&S.proj!=='idea')$('#next-btn').onclick=e=>factsPop(e.currentTarget);
  if($('#back-issue'))$('#back-issue').onclick=finishIssue;
  const dt = $('#drawer-tog'); if (dt) dt.onclick = () => { setDrawer(!S.drawer); };
}
/* 顶栏唯一入口：本集还差什么。失败与描述已改不再有单独的「需要关注」计数 */
function factsPop(anchor) {
  const { out, opt, running, totalPending } = projectFacts();
  const all = [...out, ...opt];
  const groups = [...new Set(all.map(f => f.g))];
  const p = openPop(anchor, `<div class="facts">
    <div class="vp-head"><b>第 ${S.ep} 集还差什么</b><span class="faint">按创作顺序 · 视频可选</span></div>
    ${groups.map(g => `<div class="fact-g">${g}</div>${all.filter(f => f.g === g).map(f => { if(f.issue)return issueRow(f.issue,'next');const i = all.indexOf(f); return `<div class="fact k-${f.k}"><span class="fact-n">${f.k === 'fail' ? ic('alert', 'i-xs') : f.k === 'stale' ? ic('clock', 'i-xs') : f.k === 'novm' ? ic('video', 'i-xs') : f.k === 'export' ? ic('download', 'i-xs') : f.k === 'vid' ? ic('video', 'i-xs') : ic('image', 'i-xs')}</span><span class="ep-t"><b>${f.txt}</b><em>${esc(f.why)}</em></span>${f.cost ? `<span class="mono faint">${yuan(f.cost)}</span>` : ''}<button class="btn btn-sm ${i === 0 ? 'btn-primary' : 'btn-soft'}" data-f="${i}">${f.btn || '核对'}</button></div>`; }).join('')}`).join('')}
    ${!all.length?'<div class="facts-foot faint">本集已就绪</div>':''}
  </div>`, { align: 'right', cls: 'facts-pop' });
  bindIssues(p,closePops);
  $$('[data-f]', p).forEach(b => b.onclick = () => { closePops(); all[+b.dataset.f].fn(); });
  const tc = $('[data-tc]', p); if (tc) tc.onclick = () => { closePops(); S.tc = true; writeHash(); renderSide(); renderTaskCenter(); };
}
function mountWB() {
  bindTop();
  if(S.ep>1&&S.stage==='script'){mountEpisodeDraft();return}
  if (S.proj === 'idea') mountIdea();
  else if (S.stage === 'script') mountScript();
  else if (S.stage === 'assets') mountAssets();
  else if (S.stage === 'shots') mountShots();
  else mountEdit();
  bindResizers();
}
document.addEventListener('keydown', e => {
  if(e.key==='Escape'){
    if($('.scrim') || $('.pop')) {if($('.pop'))closePops();else $('.scrim').remove();e.stopImmediatePropagation();return;}
    if(!$('#viewer') && S.drawer && LAYOUT.insp==='docked') {setDrawer(false);return;}
  }
  if (e.target.closest('input, textarea, [contenteditable]')) return;
  if (e.key === '/' && inProject()) { e.preventDefault(); toggleAgent(); }
  if (e.key === 'Escape') { if ($('#viewer')) { closeViewer(); return; } closePops(); $('.scrim')?.remove(); }
});

/* 代价先于执行：批量动作统一走确认层 */
const confirmVideo=list=>batchDialog(list,'video');
function quote(list,kind,redo=false){
 const img=kind==='image', price=img?(MODEL_SEL.image==='Nano Banana Pro'?.28:.20):(MODEL_SEL.video==='Veo 3.1 Fast'?2.4:1.8);
 const rows=list.map(s=>{
   const exists=img?hasImg(s):s.st==='video';
   const skip=pendingApproval(s.k)?'等待审批':s.q||s.vq?'排队中':s.st==='run'?'生成中':s.st==='fail'?'请先处理失败':exists&&!redo?(img?'已有图':'已有视频'):img&&!s.prompt.trim()?'缺画面描述':!img&&!hasImg(s)?'缺分镜图':!img&&s.stale?'描述已改':!img&&!durationOptions().includes(s.dur)?'时长不支持':'';
   return {s,skip,exists,cost:skip?0:Math.round(price*(img?1:s.dur/5)*100)/100};
 });
 const exec=rows.filter(x=>!x.skip), n=exec.length, again=exec.filter(x=>x.exists).length;
 return {rows,exec,n,again,add:n-again,skip:rows.length-n,total:exec.reduce((t,x)=>t+x.cost,0),price};
}
function batchDialog(list,kind,redo=false){
 if(kind==='video'&&!S.vm){needVideoModel();return;}
 const q=quote(list,kind,redo),img=kind==='image',name=img?'分镜图':'视频';
 modal(`<div class="modal-head"><span class="mh-ic">${ic(kind,'i-lg')}</span><div><h3>${redo?'重新生成':'补齐缺失'}${name} · ${list===SHOTS?'第 '+S.ep+' 集':'所选 '+list.length+' 镜'}</h3>
 <p class="muted">${redo?'已有的生成新版本，原版本保留。缺失的会新生成。':'只补缺失项，已有的版本保持不变。'}</p></div></div>
 <div class="modal-body"><div class="bill-stat"><b>新生成 ${q.add} 镜</b><b>重新生成 ${q.again} 镜</b><span>跳过 ${q.skip} 镜</span></div>
 <div class="cost-list scroll">${q.rows.map(({s,skip,exists,cost})=>`<div class="cl-row" data-line="${s.k}"><span class="mono">${idOf(s.k)}</span><span>${esc(s.title)}${img?'':' · '+s.dur+'s'}</span><span class="${skip?'faint':'bill-act'}">${skip?'跳过 · '+skip:exists?'重新生成':'新生成'}</span><span class="mono">${skip?'—':yuan(cost)}</span></div>`).join('')}</div>
 <div class="cl-sum" ${needs('estimate-api')}><span>${MODEL_SEL[kind]} · ${yuan(q.price)} / ${img?'张':'5s，按时长'}</span></div></div>
 <div class="modal-foot"><button data-x class="btn btn-ghost">取消</button><button data-ok class="btn btn-primary" ${q.n?'':'disabled'}>提交 ${q.n} 镜 ${yuan(q.total)}</button></div>`,(m,close)=>{
   $('[data-x]',m).onclick=close;
   $('[data-ok]',m).onclick=()=>{
     const next=quote(list,kind,redo);close();
     if(next.total!==q.total||next.exec.map(x=>x.s.k).join()!==q.exec.map(x=>x.s.k).join()){batchDialog(list,kind,redo);toast('可执行项已变化，请重新核对');return}
     if(S.grid)closeGrid();
     const rows=q.exec.map(({s})=>img?runGen(s.k,null,true):videoTask(s,true));
     if(rows[0])noteTask(rows[0],`已提交 ${q.n} 镜 · 跳过 ${q.skip} 镜`);
   };
 });
}

function runGen(k, onDone, quiet=false) {
  const s = shotBy(k); if (!s) return;
  if(pendingApproval(k))return toast(idOf(k)+' 等待审批');
  if (!s.prompt.trim()) return toast(idOf(k)+' 请先填写画面描述');
  const old=TASKS.find(t=>t.kind==='image'&&t.k===k&&['run','queued'].includes(t.st));
  if(old){noteTask(old,'已有任务');return old}
  const task=registerTask('image',k,idOf(k)+' · 分镜图',quote([],'image').price,{st:'run',p:4,k},quiet);
  s.before43=s.prompt;s.oldPrompt=false;s.st = 'run'; s.progress = 4; s.stale = false; s.fail = null; s.q = false;
  refreshShotsUI(k);
  const tick = () => {
    s.progress = Math.min(100, s.progress + 6 + Math.round(Math.random() * 10));
    task.p=s.progress;if(S.tc)renderTaskCenter();
    if (s.progress >= 100) {
      task.st='done';renderTaskCenter();renderSide();
      s.genDone = true; s.st = 'image'; s.ver = (s.ver || 0) + 1;
      refreshShotsUI(k);
      if (onDone) onDone(); else if(!quiet) toast(`${idOf(k)} 分镜图已生成 · v${s.ver}`, { label: S.stage === 'edit' ? '在时间线查看' : `查看 ${idOf(k)}`, fn: () => locateTarget(k) });
      return;
    }
    updateProgress(k); setTimeout(tick, 420);
  };
  setTimeout(tick, 420);return task;
}
function regenShot(k) { runGen(k); }
function updateProgress(k) {
  const s = shotBy(k);if(!s)return;
  $$(`[data-prog="${k}"]`).forEach(el => { el.textContent = s.progress + '%'; });
  $$(`[data-progbar="${k}"]`).forEach(el => { el.style.width = s.progress + '%'; });
}
function refreshShotsUI(k) {
  if (S.view !== 'wb') return;
  refreshTop();
  if (S.stage === 'shots') { renderShotList(); if (k === S.shot) { renderStage(); renderInspector(); } }
  if (S.stage === 'edit') { renderTimeline(); renderPlayer(true); renderBin(); renderClipInsp(); }
  if(S.stage==='shots'&&S.grid)renderGrid();
  if ($('#viewer')) renderViewer();
}
/* 没配视频模型：视频相关操作说明原因并给配置入口，不算未完成 */
function needVideoModel() {
  modal(`<div class="modal-head"><span class="mh-ic">${ic('video', 'i-lg')}</span><div><h3>生成视频需要视频模型</h3><p class="muted">这个 ArcReel 还没有接入任何视频模型。规划、分镜图、剪辑和导出预演都不受影响；没有视频的分镜在预演里用分镜图加运动。</p></div></div>
    <div class="modal-body"><div class="admit">${ic('info', 'i-sm')}<span><b>接入后即可生成</b><em>在「设置 · 供应商」里添加带视频能力的供应商，例如火山方舟的 Seedance。</em></span></div></div>
    <div class="modal-foot"><button class="btn btn-ghost" data-x>先不用</button><button class="btn btn-primary" data-go>${ic('plug', 'i-sm')}去配置视频模型</button></div>`,
  (m, close) => { $('[data-x]', m).onclick = close; $('[data-go]', m).onclick = () => { close(); go({ view: 'settings', sec: 'providers', from: 'project' }); }; });
}
