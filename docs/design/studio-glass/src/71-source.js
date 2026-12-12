
/* 原文按文件管理。脚本只读取已关联段落。 */
function sourceReader(){
 const f=sourceFile();
 return {center:`<section class="island doc"><header class="doc-head"><div class="dh-l"><h1>项目原文</h1></div>${docNav()}</header>
 <div class="source-tools"><button class="btn btn-sm btn-line" id="source-kind">${kindName(f.kind)}${ic('chev-d','i-xs')}</button>
 <label class="search sm">${ic('search','i-xs')}<input id="find-source" placeholder="查找原文" aria-label="查找原文"></label>
 <button id="replace-source" class="btn btn-sm btn-ghost">替换文件</button></div>
 ${f.changed?`<div class="source-warn">原文已更新 · 请核对第 1 集脚本<button class="link" id="checked-source">已核对</button></div>`:''}
 <div class="doc-scroll scroll"><article class="paper"><h2>${esc(f.name.replace(/\.[^.]+$/,''))}</h2><p class="faint">${f.text.replace(/\s/g,'').length} 字 · ${paras().length} 段</p>
 <div id="paragraphs"></div></article></div>
 <div class="source-foot"><span id="find-count" class="faint"></span><button class="btn btn-soft btn-sm" id="ask-source">${ic('spark','i-xs')}${f.episodes?'让 Agent 核对脚本':'让 Agent 拆分集'}</button></div></section>`,
 insp:`<div class="outline scroll"><div class="pane-h"><b>原文文件</b><span class="faint">${SOURCES.length} 份</span></div>
 <div class="source-list">${SOURCES.map((s,i)=>`<button class="file-row ${srcIndex===i?'on':''}" data-file="${i}">${ic('book','i-sm')}<span><b>${esc(s.name)}</b><em>${srcIndex===i?'':kindName(s.kind)+' · '}${s.episodes||'尚未分集'}</em></span></button>`).join('')}</div>
 <div class="ol-sec"><div class="ol-h">关联分镜</div>${srcIndex===0&&!f.replaced?paras().map((p,i)=>`<div class="pass-ref"><button data-jump="${i}" class="link">段落 ${i+1}</button>${SHOTS.filter(s=>sourceMap[s.k]===i).map(s=>`<button class="chip plain sm" data-refshot="${s.k}">${idOf(s.k)}</button>`).join('')}</div>`).join(''):'<span class="faint">尚未关联段落</span>'}</div>
 <div class="ol-sec"><div class="ol-h">原文类型</div><p class="muted">${f.kind==='novel'?'从小说情节中提取动作、对白和场景。':'按剧本中的场次、动作和对白拆分镜头。'}类型只作用于这份文件。</p></div></div>`};
}
function jumpPara(i){
 const p=$(`[data-par="${i}"]`);if(!p)return;
 p.scrollIntoView({block:'center'});p.animate([{background:'var(--brand-soft)'},{background:'transparent'}],{duration:1400});
}
function mountReader(){
 const f=sourceFile();
 const paint=q=>{
  let n=0;
  $('#paragraphs').innerHTML=paras().map((p,i)=>{
    const parts=q?p.split(q):[p];n+=parts.length-1;
    return `<p data-par="${i}"><small class="mono">${pad(i+1)}</small>${parts.map(esc).join(`<mark>${esc(q)}</mark>`)}</p>`
  }).join('');
  if(!q)$('#find-count').textContent='';if(q){$('#find-count').textContent=`找到 ${n} 处`; $('#paragraphs mark')?.scrollIntoView({block:'center'})}
 };
 paint('');$('#find-source').oninput=e=>paint(e.target.value.trim());
 $$('[data-file]').forEach(b=>b.onclick=()=>{srcIndex=+b.dataset.file;go({reader:true})});
 $$('[data-jump]').forEach(b=>b.onclick=()=>jumpPara(+b.dataset.jump));
 $$('[data-refshot]').forEach(b=>b.onclick=()=>{go({shot:b.dataset.refshot,reader:false,src:true});$(`.sb[data-k="${S.shot}"]`)?.scrollIntoView({block:'center'})});
 $('#source-kind').onclick=e=>{
   const p=openPop(e.currentTarget,`<div class="pm-h">这份原文的类型</div>${['novel','screenplay'].map(k=>`<button class="mi" data-type="${k}">${kindName(k)} ${k===f.kind?ic('check','i-xs'):''}</button>`).join('')}`);
   $$('[data-type]',p).forEach(b=>b.onclick=()=>{closePops(); const kind=b.dataset.type;if(kind!==f.kind)sourceImpact(`把小说改为剧本`.replace('小说',kindName(f.kind)).replace(/为.+/,'为'+kindName(kind)),()=>{f.kind=kind})});
 };
 $('#replace-source').onclick=()=>importSource(true);
 $('#ask-source').onclick=()=>openSession('new',f.episodes?'请对照这份原文核对第 1 集的脚本，先列出差异。':'请按这份原文拆分新集，保留已有分集。');
 if($('#checked-source'))$('#checked-source').onclick=()=>{f.changed=false;renderMain(false)};
}
function sourceImpact(title,apply){
 const f=sourceFile(),commit=()=>{apply();f.changed=!!f.episodes;go({reader:true,src:false})};
 if(!f.episodes)return commit();
 modal(`<div class="modal-head"><div><h3>${title}</h3><p class="muted">${esc(f.name)}</p></div></div><div class="modal-body"><div class="admit warn">${ic('alert','i-sm')}<span><b>影响范围 · ${f.episodes}</b><em>已有脚本需要重新核对。不会自动重写脚本或重新生成素材。</em></span></div></div><div class="modal-foot"><button class="btn btn-ghost" data-x>取消</button><button class="btn btn-primary" id="apply-source">确认更改</button></div>`,(m,close)=>{$('[data-x]',m).onclick=close;$('#apply-source').onclick=()=>{close();commit()}});
}
function importSource(replace=false){
 const f=sourceFile();
 let kind=replace?f.kind:'novel', filename='', reading=0;
 modal(`<div class="modal-head"><div><h3>${replace?'替换原文':'导入原文'}</h3><p class="muted">${replace?'保留文件名和顺序 · '+esc(f.name):'添加到项目原文，已有分集保持不变。'}</p></div></div>
 <div class="modal-body incoming"><div class="seg no-thumb">${['novel','screenplay'].map((v,i)=>`<button data-ik="${v}" class="seg-btn ${v===kind?'on':''}">${['小说','剧本'][i]}</button>`).join('')}</div>
 <p class="muted" id="import-help"></p><label id="drop-source">${ic('upload','i-lg')}<b id="file-name">选择文件或拖到这里</b><span class="faint">TXT · MD · DOCX · EPUB · PDF</span><input hidden type="file" id="source-file" accept=".txt,.md,.docx,.epub,.pdf"></label>
 <textarea class="textarea" id="source-text" rows="6" placeholder="也可以直接粘贴文本…" aria-label="原文内容"></textarea>
 <p class="faint" id="import-status" role="status">仅在此页面内试读，刷新后清空。</p></div>
 <div class="modal-foot"><button data-x class="btn btn-ghost">取消</button><button class="btn btn-primary" id="commit-source" disabled>导入并阅读</button></div>`,(m,close)=>{
  const tx=$('#source-text'), ok=$('#commit-source'), st=$('#import-status'), drop=$('#drop-source');
  const update=()=>{ok.disabled=!tx.value.trim();ok.textContent=replace?'检查影响':'导入并阅读';
   $('#import-help').textContent=kind==='novel'?'按情节拆分，提取角色和场景。':'保留场次与对白结构，按场景拆分。'};
  $$('[data-ik]',m).forEach(b=>b.onclick=()=>{kind=b.dataset.ik;$$('[data-ik]',m).forEach(x=>x.classList.toggle('on',x===b));update()});
  $$('[data-x]',m).forEach(b=>b.onclick=close);update();
  tx.oninput=()=>{st.textContent=`${tx.value.trim().length} 字`; update()};
  const read=async file=>{
    if(!file)return;
    const token=++reading;filename=file.name; $('#file-name').textContent=filename;tx.value='';ok.disabled=true;
    if(!/\.(txt|md|pdf|epub|docx)$/i.test(filename)){st.textContent='请选择上面列出的格式。';return}
    if(!/\.(txt|md)$/i.test(filename)){st.textContent='原型未接入文档解析。请粘贴提取的正文继续。';return}
    try{const v=await file.text();if(token!==reading)return;tx.value=v;tx.oninput()}catch{st.textContent='读取失败，请重选文件或直接粘贴。'}
  };
  $('#source-file').onchange=e=>read(e.target.files[0]);drop.ondragover=e=>{e.preventDefault();drop.classList.add('over')};drop.ondragleave=()=>drop.classList.remove('over');drop.ondrop=e=>{e.preventDefault();drop.ondragleave();read(e.dataTransfer.files[0])};
  ok.onclick=()=>{const text=tx.value.trim();if(!text)return;close();
   if(replace){sourceImpact('替换原文并核对分集',()=>Object.assign(f,{kind,text,replaced:true}));return}
   let name=filename||`粘贴的${kindName(kind)} ${SOURCES.length}.txt`;
   if(SOURCES.some(s=>s.name===name))name=`${SOURCES.length+1} · ${name}`;
   srcIndex=SOURCES.push({name,kind,text})-1;go({reader:true,src:false});
  };
 });
}

