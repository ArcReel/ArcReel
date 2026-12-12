
let receiptNum=0;
const activeTask=(kind,k)=>TASKS.find(t=>t.kind===kind&&t.ref===k&&['queued','run'].includes(t.st));
let focusReceipt42=null;
function noteTask(t,prefix='已提交'){
 focusReceipt42=t.id;
 $$('.toast[data-scope=receipt]').forEach(el=>el.remove());
 toast(`${prefix} · ${esc(t.t)}`);
 const notice=$('.toasts .toast:last-child');if(notice)notice.dataset.scope='receipt';
 pulseEl('#sd-tasks');
 if(S.tc)focusTask42();
}
function focusTask42(){
 $$('.toast[data-scope=receipt]').forEach(el=>el.remove());
 if(!focusReceipt42)return;
 const row=$(`[data-task="${focusReceipt42}"]`);
 if(row){row.scrollIntoView({block:'center'});row.classList.add('highlight41');focusReceipt42=null}
}
function registerTask(kind,ref,title,cost,meta={},quiet=false){
 const t={ep:shotBy(meta.k)?.ep||S.ep,id:'r'+(++receiptNum),kind,ref,t:title,cost,st:'queued',p:0,when:'刚刚',...meta};
 TASKS.unshift(t);renderSide();renderTaskCenter();if(!quiet)noteTask(t);return t;
}
function videoTask(s,quiet=false){
 const old=activeTask('video',s.k);
 if(old){noteTask(old,'已有任务');return old}
 if(!S.vm)return needVideoModel();
 const q=quote([s],'video',true);
 if(!q.n){toast(q.rows[0].skip);return}
 const t=registerTask('video',s.k,idOf(s.k)+' · '+(s.st==='video'?'重新生成视频':'生成视频'),q.total,{k:s.k},quiet);
 s.vq=true;refreshShotsUI(s.k);
 setTimeout(()=>{if(t.st!=='queued')return;t.st='run';t.p=48;renderTaskCenter()},3500);
 setTimeout(()=>{if(t.st!=='run')return;s.vq=false;s.st='video';t.st='done';t.p=100;
  refreshShotsUI(s.k);renderSide();renderTaskCenter();},9500);
 return t;
}
function outputTask(name){
 const ref=name+JSON.stringify([ED.clips,ED.trans,ED.subs,ED.music,ED.voice,ED.clips.map(c=>[kindOf(c),shotBy(c.k).ver,shotBy(c.k).lines])]);
 const existing=activeTask('export',ref);if(existing)return noteTask(existing,'已有任务');
 const t=registerTask('export',ref,`${name} · 剪辑 v${1+ED.hist.length}`,0);
 setTimeout(()=>{if(t.st!=='queued')return;t.st='run';t.p=68;renderTaskCenter()},3500);
 setTimeout(()=>{if(t.st!=='run')return;t.st='done';renderSide();renderTaskCenter()},9500);
}
function deliveryQuote(){
 const shots=[...new Set(ED.clips.map(c=>c.k))].map(shotBy).filter(s=>s.st!=='video');
 const images=quote(shots,'image'), videos=quote(shots,'video');
 const wait=shots.filter(s=>s.st==='run'||s.q||s.vq);
 const fix=shots.map(issueFor).filter(Boolean);
 return {images,videos,wait,fix,total:images.total+videos.total};
}
function deliveryPreview(){
 const plan=deliveryQuote(),{images,videos,wait,fix,total}=plan,signature=JSON.stringify(plan);
 const line=(title,shots,cost)=>`<div class="breakdown"><b>${title} · ${shots.length} 镜</b><b class="mono">${cost==null?'本次不收费':yuan(cost)}</b><span>${shots.map(s=>idOf(s.k)).join('、')||'无'}</span></div>`;
 modal(`<div class="modal-head"><div><h3>成片还缺什么</h3><p class="muted">按镜头核对本次范围，处理完可回这里继续。</p></div></div>
 <div class="modal-body">${images.n?line('新生成分镜图',images.exec.map(x=>x.s),images.total):''}${videos.n?line('新生成视频',videos.exec.map(x=>x.s),videos.total):''}${wait.length?line('已在生成或排队，本次不重复提交',wait):''}${fix.map(row=>issueRow(row,'delivery')).join('')}
 <p class="cfg-note" ${needs('estimate-api')}>${total?'缺图的镜头要等图片就绪后再生成视频，后续生成另计费。':'当前没有可提交的任务。'}</p></div>
 <div class="modal-foot"><button data-x class="btn btn-ghost">返回</button><button class="btn btn-primary" data-submit-final ${total?'':'disabled'}>确认生成 · 约 ${yuan(total)}</button></div>`,(m,close)=>{
  bindIssues(m,close);
  $('[data-x]',m).onclick=()=>{close();exportModal()};
  $('[data-submit-final]',m).onclick=()=>{close();
   if(JSON.stringify(deliveryQuote())!==signature){deliveryPreview();toast('可执行清单已变，请重新核对');return}
   const tasks=[...images.exec.map(x=>runGen(x.s.k,null,true)),...videos.exec.map(x=>videoTask(x.s,true))];
   if(tasks[0])noteTask(tasks[0],`已提交 ${tasks.length} 项`);
  };
 });
}

