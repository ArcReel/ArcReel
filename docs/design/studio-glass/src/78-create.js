/* =====================================================================
   从一句灵感开始（#45）：项目内还没有原文和分集。
   中区是「故事稿」：Agent 写的设定、人物、分集大纲逐段出现，可以边写边改；
   大纲等你确认后，正文存为项目原文，之后按原文拆分集——和导入小说走同一条路。
   ===================================================================== */
const IDEA_PROJ = { t: '送信到未来的快递员', cover: null };
const IDEA = {
  stream: 0,
  parts: [
    { h: '故事设定', body: '近未来的小城，邮局地下室有一台只能往前寄信的旧分拣机。信会在写信人指定的那天出现在收件人门口，不早也不晚。' },
    { h: '人物', body: '林迟：二十六岁的夜班快递员，唯一知道分拣机秘密的人，替别人把话送到「来得及」的那天。\n老周：退休的邮局局长，分拣机的上一任看管人，留下一封还没到日子的信。' },
    { h: '分集大纲（待你确认）', body: '第 1 集 · 第一封信：林迟误把一封寄往十年后的信提前送达。\n第 2 集 · 收件人：信里的人还没出生，林迟开始追查写信的人。\n第 3 集 · 老周的信：分拣机卡住了，唯一卡住的是老周那封。', confirm: true }
  ]
};
const initialIdea=structuredClone(SESSIONS.idea);
function resetStory41(){
 IDEA.accepted=false;IDEA.stream=0;IDEA.generation=(IDEA.generation||0)+1;
 IDEA_PROJ.t=NP.title.trim()||'送信到未来的快递员';
 SESSIONS.idea=structuredClone(initialIdea);
 if(NP.idea.trim())SESSIONS.idea.items[0].text=NP.idea;
 AG.qa={step:0,ans:[]};
}
function ideaStage() {
  const n = IDEA.stream;
  const parts = IDEA.parts.slice(0, n);
  return {
    center: `<section class="island doc idea" id="idea">
      <header class="doc-head"><div class="dh-l"><h1>故事稿</h1><div class="dh-meta"><span>体验示例项目 · ${['9:16','16:9','1:1'][NP.ratio]}</span><span>${NP.mode==='reference'?'参考生视频':'分镜图生视频'}</span>${n < IDEA.parts.length && SESSIONS.idea.status === 'running' ? `<span class="gen-live"><i class="breath"></i>Agent 正在写「${IDEA.parts[n].h}」</span>` : ''}</div></div></header>
      <div class="doc-scroll scroll"><div class="doc-body">
        <div class="idea-seed"><span class="eyebrow">你的灵感</span><b>${esc(SESSIONS.idea.items[0].text)}</b>${SESSIONS.idea.items.length && AG.qa.ans.length ? `<span class="idea-ans">${AG.qa.ans.map(a => `<span class="tag">${esc(a)}</span>`).join('')}</span>` : ''}</div>
        ${parts.map(p => `<article class="idea-part"><h3>${p.confirm&&IDEA.accepted?'分集大纲 · 已确认':p.h}</h3>${p.body.split('\n').slice(0,p.confirm&&/^1\s*集/.test(AG.qa.ans[2])?1:undefined).map(l => `<p contenteditable="true" spellcheck="false">${esc(l)}</p>`).join('')}${p.confirm && IDEA.accepted?'<div class="idea-confirm" id="writing41"><b>正在写第 1 集正文</b><span class="faint">示例到此结束，不会实际生成。</span></div>':p.confirm ? `<div class="idea-confirm"><button class="btn btn-sm btn-primary" id="idea-ok">${ic('check', 'i-xs')}大纲可以，开始写第 1 集正文</button><button class="btn btn-sm btn-ghost" id="idea-redo">告诉 Agent 怎么改</button></div>` : ''}</article>`).join('')}
        ${n < IDEA.parts.length ? Array.from({ length: IDEA.parts.length - n }, (_, i) => `<article class="idea-part skel"><span class="sk w30"></span><span class="sk w90"></span><span class="sk w70"></span>${i === 0 && !SESSIONS.idea.items.some(x => x.t === 'text' && /收到/.test(x.html)) ? '<em class="sk-note">回答 Agent 的 3 个问题后开始写</em>' : ''}</article>`).join('') : ''}
      </div></div>
    </section>`,
    insp: null
  };
}
function mountIdea() {
  const ok=$('#idea-ok');if(ok)ok.onclick=()=>{
   if(IDEA.accepted)return;IDEA.accepted=true;ok.disabled=true;
   const s=SESSIONS.idea;s.todo[2][1]='done';s.todo[3][1]='run';s.todoDone='3/4';s.status='running';
   s.items.push({t:'user',text:'大纲可以，开始写第 1 集正文。'});
   renderMain(false);renderSide();$('#writing41')?.scrollIntoView({block:'center'});
  };
  const rd=$('#idea-redo');if(rd)rd.onclick=()=>{const s=SESSIONS.idea;s.outline=true;s.ref={kind:'故事稿',label:'分集大纲'};s.draft='';s.omit=false;openSession('idea');$('#ag-in')?.focus()};
}
function startIdeaStream() {
  const generation=IDEA.generation;
  const step = () => { if(generation!==IDEA.generation||IDEA.accepted)return;
    if (IDEA.stream >= IDEA.parts.length) { const s = SESSIONS.idea; s.status = 'waiting'; s.todo[1][1] = 'done'; s.todo[2][1] = 'run'; s.todoDone = '2/4'; s.items.push({ t: 'text', html: '大纲写好了。<button class="link" data-story="outline">查看分集大纲</button> 确认后我再写第 1 集正文。' }); renderAgent(); renderSide(); refreshTop(); return; }
    IDEA.stream++;
    if (S.view === 'wb' && S.proj === 'idea') { $('#center').innerHTML = ideaStage().center; mountIdea(); }
    setTimeout(step, 1100);
  };
  setTimeout(step, 700);
}
