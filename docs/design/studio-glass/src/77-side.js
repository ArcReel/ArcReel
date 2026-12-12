
const SES_T = { running: '运行中', waiting: '等你确认', error: '出错', interrupted: '已中断', done: '已完成', idle: '空闲' };
const ACTIVE = new Set(['running', 'waiting', 'error']);
const SIDE = { ses: true };
// 追加的 42 集只用于评审长列表，正式的六集演示数据保持不变。
const longEpisodes = EPISODES.concat('散场铃 反向寄存 试音 夜巡表 空谱架 尾音 第三只手 借来的耳朵 红毯背面 掌纹 台口 白手套 拍号 空心印章 过期的谢幕 弱起 两枚银戳 隔墙合奏 钟楼的休止符 无人领回 第二十七格 蓝纽扣 失声日 代领 盲听 缺席的乐手 水晶雨 无声练习 短一拍 两排脚印 假票 独奏 倒走的指针 第二排左座 返场前夜 收件人的手 来迟的和弦 开门的人 封存 合掌 归还掌声 天明谢幕'.split(' ').map((t,i)=>({n:i+7,t,st:'none',meta:'未拆分'})));
function episodeRows(){return S.proj==='idea'?[]:S.demo==='episodes'?longEpisodes:EPISODES}
function episodeName(e){return e.n===1?episodeTitle:e.t}
function episodeList(eps,rail){
 const rows=eps.map(e=>{
   const current=e.n===S.ep, label=`第 ${e.n} 集 · ${esc(episodeName(e))}`;
   return `<button class="sd-i ${current?'on':''}" data-ep="${e.n}" ${current?'disabled aria-current="true"':''} aria-label="${label}" data-tip="${label}" data-tip-side="right"><span class="sd-ep ${e.st==='none'?'none':''}">${e.n}</span>${rail?'':`<span class="t">${esc(episodeName(e))}<em>${current?'当前分集':episodes43[e.n]?.shots.length?episodes43[e.n].shots.length+' 分镜':episodeDrafts[e.n]?'脚本草稿':e.meta}</em></span>`}</button>`;
 }).join('');
 return `<section class="sd-grp sd-eps" aria-labelledby="ep-heading"><div class="sd-h" id="ep-heading">分集${eps.length&&!rail?' · '+eps.length:''}</div>
  <div class="sd-list scroll" id="ep-list">${rows||(rail?'<span class="faint">–</span>':'<div class="sd-i" style="cursor:default"><span class="sd-ep none">–</span><span class="t">还没有分集<em>故事写好后，由 Agent 拆分</em></span></div>')}</div></section>`;
}
// 按完整行分配可见高度。集数少时只占内容所需位置。列表中段为当前集上下各留一行。
function fitEpisodeList(){
 const list=$('#ep-list'), current=$('#ep-list [aria-current]');
 if(!list||!current)return;
 const body=list.closest('.sd-body'),rail=sideCollapsed(),css=getComputedStyle(body);
 const h=body.clientHeight-parseFloat(css.paddingBlockStart)-parseFloat(css.paddingBlockEnd);
 const header=$('#ep-heading').getBoundingClientRect().height;
 const gap=parseFloat(getComputedStyle(list).rowGap)||0, step=current.getBoundingClientRect().height+gap;
 const share=rail ? .36 : (list.childElementCount<=6 ? .52 : .44);
 const budget=SIDE.ses?h*share:h-$('.sd-ses').getBoundingClientRect().height-parseFloat(css.rowGap);
 const rows=Math.min(list.childElementCount,Math.max(3,Math.floor((budget-header+gap)/step)));
 list.style.height=Math.ceil(rows*step-gap)+'px';
 // 仅改变内部 scrollTop，避免 scrollIntoView 连带舞台和会话区滚动。
 list.scrollTop=Math.round(Math.max(0,S.ep-1-Math.floor((rows-1)/2))*step);
}
function switchEpisode(n){
 if(n===S.ep)return;
 if(S.ep===1)SIDE.returnStage=S.stage;
 go({view:'wb',stage:n===1?(SIDE.returnStage||'script'):'script',ep:n,reader:false,src:false,grid:false,pick:false,picked:'',vw:null,tc:false});
 fitEpisodeList();
}
function sideCollapsed() { return LAYOUT.side === 'rail'; }
function sesStatusIcon(st, cls = '') { return `<span class="ses-ic ${st} ${cls}">${st === 'running' ? '<i class="spin"></i>' : st === 'waiting' ? ic('shield', 'i-xs') : st === 'error' ? ic('alert', 'i-xs') : '<i class="dotx"></i>'}</span>`; }
function sesRow(x,on) {
 return `<button class="sd-i ses-row ${on?'on':''}" data-ses="${x.id}" ${on?'aria-current="true" disabled':''} data-tip="${esc(x.title)}" data-tip-side="right">
   ${on?ic('spark','i-sm'):sesStatusIcon(x.status)}
   <span class="t">${esc(x.title)}<em>${on?'':`<span class="ses-st ${x.status}">${SES_T[x.status]}</span> · `}${x.when}</em></span></button>`;
}
function agentAgg(list) {
  const run = list.filter(x => x.status === 'running').length, wait = list.filter(x => x.status === 'waiting').length, err = list.filter(x => x.status === 'error').length;
  return { run, wait, err, top: wait ? 'waiting' : err ? 'error' : run ? 'running' : 'idle' };
}
/* 图标栏里的活跃会话：图标 + 两到四个字的状态，不只是圆点 */
function railPinHTML(x){
 const shorthand=({run:'1集补图',approve:'06审核',fail:'2集拆镜',done:'灯色',idle:'查袖口',new:'新会话',setup:'接入',idea:'写故事'})[x.id]||x.title.replace(/^草稿 · /,'').slice(0,4);
 const on=S.agent && S.ses===x.id;
 return `<button class="rail-pin ${on?'on':'st-'+x.status}" data-ses="${x.id}" ${on?'disabled aria-current="true"':''} data-tip="${esc(x.title)} · ${SES_T[x.status]}" aria-label="${esc(x.title)}，${SES_T[x.status]}" data-tip-side="right">${on?ic('spark','i-sm'):sesStatusIcon(x.status)}<span class="rp-t">${esc(shorthand)}</span></button>`;
}
function footHTML(scope) {
  const runningTasks = TASKS.filter(t => t.st === 'run' || t.st === 'queued').length;
  return `<div class="sd-foot">

      <button class="sd-i ${S.tc ? 'on' : ''}" id="sd-tasks" ${S.tc?'disabled':''} data-tip="任务 · ${runningTasks} 个进行或排队" data-tip-side="right">${ic('clock', 'i-sm')}<span class="t">任务</span>${!S.tc&&runningTasks ? `<span class="badge-n">${runningTasks}</span>` : ''}</button>
      <button class="sd-i ${S.view==='psettings'?'on':''}" id="sd-psettings" data-tip="${S.view==='psettings'?'返回工作台':'项目设置'}" data-tip-side="right">${ic(S.view==='psettings'?'back':'settings','i-sm')}<span class="t">${S.view==='psettings'?'返回工作台':'项目设置'}</span></button>
      <button class="sd-user" id="sd-user" aria-label="创作者，管理员，账号菜单" aria-haspopup="menu" data-tip="账号 · 全局设置" data-tip-side="right"><span class="avatar">创</span><span class="t" style="font-size:var(--fs-12);color:var(--ink-2)">创作者<em>管理员 · 本机</em></span>${ic('more', 'i-xs hide-col')}</button>
      <div id="review-cap"></div>
    </div>`;
}
function projectLayerHTML(col) {
  const P = S.proj === 'idea' ? IDEA_PROJ : { t: '掌声寄存处', cover: IMG.cover };
  const eps = episodeRows();
  const sess = sessionsFor();
  const act = sess.filter(x => ACTIVE.has(x.status)), rest = sess.filter(x => !ACTIVE.has(x.status));
  const rowWithKids = x => sesRow(x,S.agent && S.ses===x.id);
  const pins = [...act,...rest];
  const agg=agentAgg(act.filter(x=>!S.agent||x.id!==S.ses));
  const countText=`${sess.length} 个会话`;
  const cover = P.cover ? `<img src="${P.cover}" alt="">` : `<span class="sd-art" style="background:${COVER_IDEA.bg};color:${COVER_IDEA.fg}">信</span>`;
  if (col) return `<div class="sd-layer proj rail">
      <div class="sd-ph">
        <button class="rail-up" data-nav="lobby" data-tip="返回所有项目" data-tip-side="right" aria-label="返回所有项目">${ic('back', 'i-sm')}</button>
        <div class="rail-proj" data-tip="${esc(P.t)}" data-tip-side="right">${cover}</div>
        <button class="btn btn-icon btn-sm btn-ghost sd-tog" id="sd-tog" data-tip="展开侧栏" data-tip-side="right" aria-label="展开侧栏">${ic('sidebar', 'i-sm')}</button>
      </div>
      <div class="sd-body">
        ${episodeList(eps,true)}
        <section class="sd-grp sd-ses ${SIDE.ses?'':'shut'}">
          <button class="sd-h" data-fold="ses" aria-label="Agent 会话" aria-expanded="${SIDE.ses}" aria-controls="session-list" data-tip="${countText}" data-tip-side="right">${ic('chev-d','i-xs fold')}会话</button>
          <button class="rail-all" id="sd-new-ses" ${S.agent&&S.ses==='new'&&!SESSIONS.new.items.length&&!SESSIONS.new.draft?'hidden':''} data-tip="新会话" data-tip-side="right" aria-label="新会话">${ic('plus','i-sm')}<span class="rp-t">新建</span></button>
          <div class="rail-pins sd-list scroll" id="session-list">${pins.map(railPinHTML).join('')}</div>
        </section>
      </div>
      ${footHTML('project')}
    </div>`;
  return `<div class="sd-layer proj">
    <div class="sd-ph">
      <div class="sd-crumb"><button class="sd-up" data-nav="lobby" data-tip="所有项目" data-tip-side="right">${ic('back', 'i-xs')}<span>所有项目</span></button>
        <button class="btn btn-icon btn-sm btn-ghost sd-tog" id="sd-tog" data-tip="收起侧栏" data-tip-side="right" aria-label="收起侧栏">${ic('sidebar', 'i-sm')}</button></div>
      <div class="sd-proj">${cover}<span class="pt"><b>${esc(P.t)}</b><em>${S.proj==='idea'?'构思中':S.view==='psettings'?'当前项目':'剧情演绎 · '+(S.ar==='16'?'16:9':'9:16')}</em></span></div>
    </div>
    <div class="sd-body">
      ${episodeList(eps,false)}
      <section class="sd-grp sd-ses ${SIDE.ses ? '' : 'shut'}">
        <button class="sd-h" data-fold="ses" aria-expanded="${SIDE.ses}" aria-controls="session-list" data-tip="${countText}" data-tip-side="right"><span>${ic('chev-d','i-xs fold')}Agent 会话 <small>· ${sess.length}</small></span>
          ${!SIDE.ses ? `<span class="fold-state" aria-label="${agg.wait} 等你确认，${agg.run} 运行中，${agg.err} 出错">${act.filter(x=>!S.agent||x.id!==S.ses).map(x=>sesStatusIcon(x.status)).join('')}</span>` : ''}
        </button>
        <button class="btn btn-icon btn-sm btn-ghost grp-add" id="sd-new-ses" ${S.agent&&S.ses==='new'&&!SESSIONS.new.items.length&&!SESSIONS.new.draft?'hidden':''} aria-label="新会话" data-tip="新会话">${ic('plus','i-xs')}</button>
        <div class="sd-list scroll" id="session-list">${[...act,...rest].map(rowWithKids).join('')}</div>
      </section>
    </div>
    ${footHTML('project')}
  </div>`;
}
function renderSide(layer) {
  const el = $('#side'); if (!el) return;
  const scheme = sideScheme();
  el.hidden = scheme === 'none';
  el.dataset.scheme = scheme; el.dataset.sb = S.sb;
  if (scheme === 'none') { el.innerHTML = ''; renderReview(); return; }
  const col = sideCollapsed();
  LAYOUT.sideCol = col;   // 记下按哪种形态渲染的；布局引擎改了侧栏形态时会重新渲染
  el.classList.toggle('col', col);
  const sy = $('#session-list',el)?.scrollTop || 0;
  el.innerHTML = projectLayerHTML(col);
  $('#session-list',el).scrollTop=sy;
  bindSide(el);
  renderReview();
  fitEpisodeList();
}
function bindSide(el) {
  $('#sd-tog', el).onclick = () => { S.side = sideCollapsed() ? 'exp' : 'col'; writeHash(); layout(); renderSide(); };
  $$('[data-nav]', el).forEach(b => b.onclick = () => {
    const v = b.dataset.nav;
    if (v === 'lib') { toast('全局资产库：跨项目复用的角色、场景、道具（原型未展开）'); return; }
    if (v === 'usage') { go({ view: 'settings', sec: 'usage', from: null }); return; }
    if (v === 'settings') { go({ view: 'settings', sec: S.sec === 'usage' ? 'appearance' : S.sec, from: null }); return; }
    go({ view: v, proj: 'main' });
  });
  $$('[data-open]', el).forEach(b => b.onclick = () => { if (b.dataset.open === '0') go({ view: 'wb', proj: 'main' }); else toast('原型只展开《掌声寄存处》'); });
  $$('[data-gses]', el).forEach(b => b.onclick = () => { S.ses = b.dataset.gses; S.sub = null; go({ view: 'wb', proj: 'main', stage: S.stage || 'shots', agent: true }); });
  $$('[data-ep]',el).forEach(b=>b.onclick=()=>switchEpisode(Number(b.dataset.ep)));
  $$('[data-ses]', el).forEach(b => b.onclick = () => b.dataset.parent ? openSession(b.dataset.parent, null, b.dataset.ses) : openSession(b.dataset.ses));
  $$('[data-fold]',el).forEach(b=>b.onclick=()=>{
    const k=b.dataset.fold, old=$('.sd-ses').getBoundingClientRect().top;
    SIDE[k]=!SIDE[k];renderSide();
    const h=$(`[data-fold="${k}"]`,el), group=$('.sd-ses',el);
    h.focus({preventScroll:true});
    if(reduceMotion())return;
    const dy=old-group.getBoundingClientRect().top;
    group.animate([{transform:`translateY(${dy}px)`},{transform:'translateY(0)'}],{duration:235,easing:'cubic-bezier(.2,.75,.2,1)'});
  });
  const ns = $('#sd-new-ses', el); if (ns) ns.onclick = e => { e.stopPropagation(); openSession('new',null,null,true); };
  const ps = $('#sd-psettings', el); if (ps) ps.onclick=()=>go({view:S.view==='psettings'?'wb':'psettings'});
  $('#sd-user', el).onclick = e => userMenu(e.currentTarget);
  $('#sd-tasks', el).onclick = () => { S.tc = !S.tc; writeHash(); renderSide(); renderTaskCenter();focusTask42(); };
}
const renderRail = renderSide;
function userMenu(anchor) {
  const p = openPop(anchor, `<div class="pm-pop"><div class="pm-h">${inProject()?'账号':'创作者 · 管理员'}</div>
    ${inProject()?`<button class="mi" data-u="settings">${ic('settings','i-sm')}<span class="ep-t"><b>全局设置</b><em>外观、供应商、Agent、用量</em></span></button>`:''}
    <div class="sep"></div><button class="mi">${ic('export', 'i-sm')}退出登录</button></div>`, { ...(inProject()?{side:'right'}:{align:'right'}), cls: 'ep-menu' });
  $$('[data-u]', p).forEach(b => b.onclick = () => { closePops(); const from = inProject() ? 'project' : null; const sec = b.dataset.u === 'settings' ? 'appearance' : b.dataset.u; go({ view: 'settings', sec, from }); });
}
const TASKS = [
  { id: 't5', kind: 'image', k: 's5', t: 'E1S05 分镜图', st: 'run', p: 62, cost: 0.20, by: 'run', when: '刚刚' },
  { id: 'ta', kind: 'asset', t: '设定图 · 宴会大厅', st: 'run', p: 40, cost: 0.20, by: null, when: '2 分钟前', asset: 'banquet' },
  { id: 't7', kind: 'image', k: 's7', t: 'E1S07 分镜图', st: 'queued', cost: 0.20, by: 'run', when: '排队第 1' },
  { id: 't8', kind: 'image', k: 's8', t: 'E1S08 分镜图', st: 'queued', cost: 0.20, by: 'run', when: '排队第 2' },
  { id: 't9', kind: 'image', k: 's9', t: 'E1S09 分镜图', st: 'queued', cost: 0.20, by: 'run', when: '排队第 3' },
  { id: 't6', kind: 'image', k: 's6', t: 'E1S06 分镜图', st: 'fail', cost: 0, by: null, when: '14:06', why: '节目单徽记未获授权，未扣费' },
  { id: 't2', kind: 'video', k: 's2', t: 'E1S02 视频', st: 'done', cost: 1.80, by: null, when: '13:40', clip: 'c2' },
  { id: 't4', kind: 'image', k: 's4', t: 'E1S04 分镜图', st: 'done', cost: 0.20, by: 'done', when: '13:22' },
  { id: 'tx', kind: 'export', t: '导出 · 第 1 集预演 MP4', st: 'done', cost: 0, by: null, when: '昨天 22:10' }
];
const TK_IC = { image: 'image', video: 'video', asset: 'user', export: 'export' };
function renderTaskCenter() {
  let p = $('#task-center');
  if (!S.tc) { p?.remove(); return; }
  if (!p) { p = document.createElement('aside'); p.id = 'task-center'; p.className = 'tc glass'; document.body.appendChild(p); }
  const grp = [['进行中', t => t.st === 'run'], ['排队中', t => t.st === 'queued'], ['需要处理', t => t.st === 'fail'], ['已完成', t => t.st === 'done']];
  const spent = TASKS.filter(t => t.st === 'done' || t.st === 'run').reduce((a, t) => a + t.cost, 0);
  p.style.left = `${8 + (LAYOUT.sidePx ? LAYOUT.sidePx + 8 : 0) + (LAYOUT.agPx ? LAYOUT.agPx + 8 : 0)}px`;
  p.innerHTML = `<div class="tc-h"><div><b>任务</b><span>${inProject() ? '当前项目：掌声寄存处 · ' : '所有项目 · '}今天参考费用 ${yuan(spent)}</span></div><button class="btn btn-icon btn-sm btn-ghost" id="tc-x" aria-label="关闭">${ic('x', 'i-sm')}</button></div>
    <div class="tc-body scroll">${grp.map(([g, f]) => { const l = TASKS.filter(f); if (!l.length) return ''; return `<div class="tc-g"><div class="tc-gh">${g}<span>${l.length}</span></div>${l.map(t => `
      <div class="tc-row ${t.st}" data-task="${t.id}">
        <span class="tc-ic">${ic(TK_IC[t.kind], 'i-sm')}</span>
        <div class="tc-main"><b>${t.t}</b><em>掌声寄存处 · 第 ${t.ep||1} 集${t.by ? ` · <span>${t.by === 'run' ? 'Agent 会话「补齐《暗号》分镜图」' : 'Agent 会话「调整长廊灯色」'}</span>` : ' · 手动发起'}</em>
          ${t.st === 'run' ? `<div class="bar"><i style="width:${t.p}%"></i></div>` : ''}
          ${t.st === 'fail' ? `<em class="err">${t.why}</em>` : ''}</div>
        <div class="tc-meta"><span class="mono faint">${t.st === 'run' ? t.p + '%' : t.when}</span>${t.cost ? `<span class="mono faint">${yuan(t.cost)}</span>` : ''}</div>
        <div class="tc-side">
          ${t.st === 'queued' ? `<button class="btn btn-sm btn-ghost" data-cancel="${t.id}">取消</button>` : ''}
          ${t.st === 'run' ? `<span class="faint tc-note" data-tip="已开始执行的任务不再支持取消">不可取消</span>` : ''}
          ${t.k ? `<button class="btn btn-sm btn-soft" data-loc="${t.id}">${ic('locate', 'i-xs')}${t.clip ? '在时间线查看' : '查看'}</button>` : ''}
          ${t.kind === 'export' && t.st==='done' ? `<button class="btn btn-sm btn-soft">${ic('download', 'i-xs')}下载</button>` : ''}
        </div>
      </div>`).join('')}</div>`; }).join('')}</div>`;
  $('#tc-x', p).onclick = () => { S.tc = false; writeHash(); renderSide();if(!inProject())renderMain(false); renderTaskCenter(); };
  $$('[data-cancel]', p).forEach(b => b.onclick = () => { const t = TASKS.find(x => x.id === b.dataset.cancel); if(t.k){const s=shotBy(t.k);if(t.kind==='video')s.vq=false;else s.q=false;refreshShotsUI(t.k);} t.st = 'cancelled'; TASKS.splice(TASKS.indexOf(t), 1);if(t.k)refreshShotsUI(t.k); toast(`已取消 ${t.t}，未产生费用`); renderTaskCenter(); renderSide(); });
  $$('[data-loc]', p).forEach(b => b.onclick = () => { const t = TASKS.find(x => x.id === b.dataset.loc); S.tc = false; locateTarget(t.k, t.clip); });
  $$('[data-ses]', p).forEach(b => b.onclick = () => { S.tc = false; writeHash(); renderTaskCenter(); openSession(b.dataset.ses); });
}

function locateTarget(k, clip) {
  const ep=shotBy(k)?.ep||1;
  if (clip) {
    const c = ED.clips.find(c => c.k === k);
    go({ view: 'wb', proj: 'main', stage: 'edit',ep });
    if (c) { ED.sel = { type: 'v', id: c.cid }; seek(startOf(c.cid) + .01); renderTimeline(); renderPlayer(true); renderClipInsp(); pulseEl(`.clip.v[data-cid="${c.cid}"]`); }
    return;
  }
  S.shot = k; S.pane = 'image';
  go({ view: 'wb', proj: 'main', stage: 'shots',ep,shot:k,filter:'all',grid:false,pick:false });
  pulseEl(`#fs-list .fs-cell[data-k="${k}"]`); pulseEl('#stage .stage-frame');
}
function pulseEl(sel) { requestAnimationFrame(() => { const el = $(sel); if (!el) return; el.scrollIntoView({ block: 'nearest', inline: 'nearest' }); el.classList.remove('locate'); void el.offsetWidth; el.classList.add('locate'); }); }
