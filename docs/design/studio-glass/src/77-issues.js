/* 按镜头聚合，同一时刻只给出最先能处理的原因。 */
function issueFor(s){
 const ap=pendingApproval(s.k);
 const row=(type,reason,action)=>({k:s.k,type,reason,action});
 if(ap)return row('approve','等待审批',ap.kind==='gen'?'核对费用':'查看修改');
 if(s.st==='run'||s.vq||s.q)return null;
 if(s.st==='fail')return row('prompt','生成失败','修改描述');
 if(!s.prompt.trim())return row('prompt','缺画面描述','填写描述');
 if(s.stale&&hasImg(s))return row('compare','描述已改','对比旧图');
 if(S.vm&&s.st==='image'&&!durationOptions().includes(s.dur))return row('duration','时长不支持','调整时长');
 return null;
}
function issueRow({k,type,reason,action},origin){
 return `<div class="issue43" data-reason="${type}"><span class="mono">${idOf(k)}</span><span>${reason}</span>
 <button class="btn btn-sm btn-soft" data-fix="${k}" data-origin="${origin}">${action}</button></div>`;
}
let return43=null;
const returnLabel=()=>({next:'返回待处理',fail:'返回原视图',delivery:'返回补片明细'})[return43?.origin];
function finishIssue(){
 if(!return43)return;
 const {snapshot,origin,offsets,scroll}=return43;
 return43=null;
 Object.assign(S,snapshot);activateEpisode();writeHash();renderSide();renderMain(false);
 requestAnimationFrame(()=>{
   for(const [sel,top,left] of offsets){const el=$(sel);if(el){el.scrollTop=top;el.scrollLeft=left}}
   if(origin==='delivery')deliveryPreview();
   if(origin==='next')factsPop($('#next-btn'));
   const list=$('.facts-pop,.modal-body');if(list)list.scrollTop=scroll;
 });
}
function bindIssues(root,close){
 $$('[data-fix]',root).forEach(b=>b.onclick=e=>{
   e.stopPropagation();
   const {fix:k,origin}=b.dataset,s=shotBy(k),issue=issueFor(s);
   const scroll=(b.closest('.facts-pop,.modal-body')?.scrollTop||0);
   close?.();
   if(!issue){toast('这项已处理');return}
   const offsets=['.doc-scroll','.fg-body','.insp-body','.tl-scroll','.bin-list','#fs-scroll','#ag-body'].map(sel=>[sel,$(sel)?.scrollTop||0,$(sel)?.scrollLeft||0]);
   const snapshot=Object.fromEntries('stage ep shot pane asset filter grid pick picked agent ses sub reader src drawer'.split(' ').map(key=>[key,S[key]]));
   return43={snapshot,origin,k,offsets,scroll};
   if(issue.type==='compare'){compareOld(s);return}
   const ap=pendingApproval(k);
   go({stage:'shots',shot:k,filter:'all',pane:'image',grid:false,pick:false,picked:'',...(ap?{agent:true,ses:'approve',sub:null}:{})});
   if(ap){pulseEl('#appr-'+ap.id);return}
   requestAnimationFrame(()=>{
    if(LAYOUT.insp==='docked')setDrawer(true);
    const el=$(issue.type==='duration'?'.dur-seg .seg-btn':'#p-prompt');
    el?.focus();el?.scrollIntoView({block:'nearest'});
   });
 });
}
function compareOld(s){
 let navigating=false;
 const sc=modal(`<div class="modal-head"><div><h3>${idOf(s.k)} · 对比旧图</h3><p class="muted">${esc(s.title)} · 旧图仍在使用</p></div></div>
 <div class="modal-body compare43">${frameHTML(s)}<div>${s.before43?`<b>生成时的描述</b><p>${esc(s.before43)}</p>`:''}<b>当前描述</b><p>${esc(s.prompt)}</p></div></div>
 <div class="modal-foot"><button class="btn btn-ghost" data-back>返回</button><button class="btn btn-soft" data-keep>沿用旧图，保留新描述</button><button class="btn btn-primary" data-update>前往更新</button></div>`,(m,close)=>{
    $('[data-back]',m).onclick=close;
    $('[data-keep]',m).onclick=()=>{s.oldPrompt=true;s.stale=false;close()};
    $('[data-update]',m).onclick=()=>{navigating=true;close();locateTarget(s.k);if(LAYOUT.insp==='docked')setDrawer(true);$('#insp-main')?.focus()};
 });
 const observer=new MutationObserver(()=>{if(!sc.isConnected){observer.disconnect();if(!navigating)finishIssue()}});
 observer.observe(document.body,{childList:true});
}
