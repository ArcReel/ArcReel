// V7 截图矩阵 + 布局断言 + 真实输入的交互检查（无头 Chrome + CDP，直接打开 file://，不起服务器）
// 用法：node shoot.mjs [名称过滤]     输出：../_v7-shots/*.png 与 report.json
// 断言只是兜底，截图要逐张亲眼看。
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const FILE = 'file://' + resolve(here, '../arcreel-studio-glass-v7.html');
const OUT = resolve(here, process.env.V7_CAPTURE_DIR || '../_v7-shots');
mkdirSync(OUT, { recursive: true });
const filter = process.argv[2] || '';
const SIZES = { 1180: [1180, 800], 1280: [1280, 800], 1440: [1440, 900], 1920: [1920, 1080], 2560: [2560, 1440] };

function jobs() {
  const j = [];
  const add = (name, hash, w=1440, theme='light', extra={}) => j.push({ name: `${name}_${theme}_${w}`, hash: `${hash}&theme=${theme}`, w: SIZES[w][0], h: SIZES[w][1], ...extra });
  const I=(n,h,steps,w,t)=>add('ix-'+n,h,w,t,{steps});
  const c=(click,expect,shot,wait=200)=>({click,expect,shot,wait}),key=(key,expect,shot,wait=180)=>({key,expect,shot,wait});
  const b='v=wb&st=', sh=b+'shots&agent=1', ed=b+'edit&agent=1&ses=done', sc=b+'script&agent=1', pv='v=settings&sec=providers', ag='v=settings&sec=agent';
  for(const [w,t] of [[1440,'light'],[1180,'dark']])I('picker',sh,[
   {expect:'!D("#ag-ses,#ag-bubble,#side [data-sub],.sub-card") && txt("#cfg-perm").trim()==="智能放行" && !!D("#cfg-model svg")'},
   c('#cfg-model','hit("#find-model") && document.querySelectorAll("[data-pick-source]").length===6 && hit("#cfg-perm") && !!D("[data-effort=中] small") && !D("#picker-perm") && !txt(".picker42").includes("速度")','open'),
   c('[data-pick-source=fav]','document.querySelectorAll("[data-model]").length===2','stars'),
   c('[data-fav]','document.querySelectorAll("[data-model]").length===1'),
   c('[data-pick-source=acp-local]','D("[data-model]").disabled'),c('[data-pick-source=cx-sub]','D("[data-model]").disabled && txt(".result42").includes("登录失效")'),
   c('[data-pick-source=cc-sub]'),c('#find-model'),key('h'),key('a'),key('i','txt(".result42").includes("Haiku") && document.querySelectorAll("[data-model]").length===1','find'),
   c('[data-model]','txt("#cfg-model").includes("Haiku") && D("[data-pick-source=cc-api]").ariaPressed==="true"'),c('[data-effort=高]','D("[data-effort=高]").ariaPressed==="true"','applied'),
   c('#cfg-perm','!!D("[data-pm]") && !D(".picker42")'),c('[data-pm=approval-required]','txt("#cfg-perm").trim()==="每次审批" && txt("#cfg-model").includes("Haiku")'),
   c('#cfg-model','D("[data-effort=高]").ariaPressed==="true" && D("[data-pick-source=cc-api]").ariaPressed==="true"'),key('Escape','!D(".picker42") && hit("#cfg-perm")')
  ],w,t);
  I('account',sh,[
    c('#sd-user','!!D("[data-u=settings]") && D("#sd-user .avatar").getBoundingClientRect().left-D("#sd-user").getBoundingClientRect().left<12 && D("#sd-user").getBoundingClientRect().right-D("#sd-user .hide-col").getBoundingClientRect().right<12','menu'),
    c('[data-u=settings]','S.sec==="appearance" && !D("[data-gnav=settings]")','settings'),c('#set-back','S.agent && S.view==="wb"',null,450),
    c('#sd-psettings','S.view==="psettings"'),c('#sd-psettings','S.view==="wb"')
  ]);
  I('family',sh,[
    c('[data-sub=sub1]','S.sub==="sub1" && !!D("#ag-back") && !D("#ag-in") && !D("#side [data-ses=sub1]")','child',430),
    c('#ag-back','!S.sub && !!D("#ag-in") && D("#side [data-ses=run]").disabled','parent',400),
    c('[data-sub=sub1]',null,null,410),c('#ag-x','A.anchor.key==="run"',null,180),{wait:550,settle:true,expect:'!S.agent && !D(".morph-ghost") && hit("#side [data-ses=run]")',shot:'closed'}
  ],1440,'dark');
  I('lobby','v=lobby',[
    {expect:'D("[data-i]").dataset.i!=="0" && !D("#resume-ag,.pc-ag,.rs-agent")'},
    c('[data-lf=active]','!D(".resume") && !!D("[data-i]")','filtered'),c('[data-lf=all]'),c('#g-agent','!!D("[data-gs]")','activity'),key('Escape'),c('#new-proj','!D(".rec") && document.querySelectorAll(".np2 [data-x]").length===1','create')
  ]);
  I('unique',sh,[
   c('#next-btn','!D(".k-running")'),key('Escape'),c('#wb-top [data-stage=assets]'),c('#next-btn','!D(".k-asset") && !!D("#am-gen")'),key('Escape'),
   c('#wb-top [data-stage=edit]'),c('#next-btn','!D(".k-export") && !!D("#tl-export")'),key('Escape'),c('#pl-pe','!D("#pl-edit").hidden && !hit("[data-genv]")','description'),c('#pe-x'),
   c('.bin-item','!!D("#viewer")','source'),key('Escape','!D("#viewer")')
  ],1920);
  I('asset-detail',b+'assets&asset=waiter&agent=1',[c('[data-a=guard]','!!D(".dr-vers") && !D("[data-aact=ver],[data-aact=edit]")','versions')],1440,'dark');
  const fixedEpisodes='!D("[data-fold=eps],.sd-eps button.sd-h,.sd-eps .fold,#rail-ep") && document.querySelectorAll("#side [data-fold]").length===1 && D("#ep-list").offsetHeight>0';
  const pinned='D("#session-list").offsetHeight===0 && !D("#ag-bubble") && Math.abs(D(".sd-foot").getBoundingClientRect().top-D("[data-fold=ses]").getBoundingClientRect().bottom)<10';
  const neighbors='[S.ep-1,S.ep,S.ep+1].every(n=>{const r=D("[data-ep=\\""+n+"\\"]").getBoundingClientRect(),b=D("#ep-list").getBoundingClientRect();return r.top>=b.top-1 && r.bottom<=b.bottom+1 && b.bottom<=D(".sd-ses").getBoundingClientRect().top+1})';
  I('fold',sh,[
    c('[data-fold=ses]',fixedEpisodes+' && '+pinned,'collapsed',320),
    c('[data-fold=ses]',fixedEpisodes+' && D("#session-list").offsetHeight>0 && D("[data-fold=ses]").ariaExpanded==="true" && D(".sd-ses").getBoundingClientRect().top<D(".sd-foot").getBoundingClientRect().top-180','expanded',350),
    c('#sd-tog',fixedEpisodes+' && !!D(".rail-pin") && !D("#ag-bubble")','rail'),c('#sd-tog','!!D("#session-list")')
  ]);
  for (const [w,t,side] of [[1440,'light',''],[1180,'dark','&side=col']]){
    I('episodes',sc+'&demo=episodes&ep=27'+side,[
      {expect:fixedEpisodes+' && S.ep===27 && D("#ep-list").children.length===48 && D("#ep-list").scrollTop>0 && '+neighbors,shot:'current'},
      c('#ep-heading','S.ep===27 && '+fixedEpisodes),
      c('[data-ep="28"]','S.ep===28 && txt(".crumb b").includes("28") && txt(".cmp-ctx").includes("28") && '+neighbors,'next'),
      {expect:'(window.top42=D("#ep-list").scrollTop)>0 && !(window.sesTop42=D("#session-list").scrollTop)'},
      {wheel:'#ep-list',dy:197,wait:320,expect:'D("#ep-list").scrollTop>top42 && D("#session-list").scrollTop===sesTop42 && !D(".sd-body").scrollTop'},
      c('[data-fold=ses]',pinned+' && '+neighbors,'pinned',375),
      key('Enter','D("#session-list").offsetHeight>0 && '+neighbors,'reopened',400),
      c('#sd-tog',fixedEpisodes+' && '+neighbors,'toggle',350),
      c('#sd-tog','S.ep===28 && '+neighbors)
    ],w,t);
  }
  for(const w of [1180,1280,1440,1920,2560])for(const t of ['light','dark'])add('episodes',sc+'&ep=27&demo=episodes'+(w<1400?'&side=col':''),w,t);
  for(const [w,t,side,session] of [[1440,'light','','approve'],[1280,'dark','','run'],[1280,'light','&side=col','fail']]){
    const origin='#side [data-ses='+session+']';
    const mid='D(".morph-ghost")?.getBoundingClientRect().height>50 && D(".morph-ghost")?.dataset.session==="'+session+'" && A.anchor.key==="'+session+'"';
    I('morph',b+'shots&ses=run'+side,[
      {expect:`hit("${origin}") && !!(window.initial=D("${origin}").getBoundingClientRect())`,shot:'a-start'},
      c(origin,mid+' && Math.abs(A.anchor.y-initial.y)<1 && Math.abs(A.anchor.x-initial.x)<1','b-opening',145),
      {wait:420,expect:'S.agent && S.ses==="'+session+'" && !D(".morph-ghost")','shot':'c-open'},
      c('#ag-x',mid,'d-closing',176),
      {wait:440,expect:`!S.agent && hit("${origin}") && Math.abs(A.anchor.y-D("${origin}").getBoundingClientRect().top)<1 && Math.abs(A.anchor.x-initial.x)<1`,shot:'e-back'}
    ],w,t);
  }
  I('reduced',b+'shots&rm=1',[c('#side [data-ses=approve]','S.agent && !D(".morph-ghost")'),c('#ag-x','!S.agent && !D(".morph-ghost")')]);
  for(const t of ['light','dark'])I('drawer',ed,[
    c('#drawer-tog','hit("#tl-export") && hit("#pl-play") && hit("#drawer-close") && D("#center").getBoundingClientRect().right<=D("#pane-insp").getBoundingClientRect().left','open',370),
    c('#tl-export','!!D(".ex-opts")',t==='light'?'export':null),c('[data-c]','!D(".ex-opts")'),key('Escape','!D("#drawer-close").offsetWidth && hit("#tl-export")'),
    c('#drawer-tog','hit("#drawer-close")'),c('#drawer-close','hit("#drawer-tog") && hit("#tl-export")')
  ],1180,t);
  const cells=(...ids)=>ids.map(k=>c('#fg-list [data-k=s'+k+']'));
  I('grid',sh,[
    key('g','S.grid && !S.pick','grid',300),c('#fg-pick','!!D("#fg-list [role=checkbox]")'),...cells(1,2,3,4),
    {shot:'pick',expect:'S.picked==="s1,s2,s3,s4" && txt(".insp-head .insp-id")==="E1S01" && txt("#gen-scope")==="仅操作此镜" && txt("#agentcol .pick-scope").includes("E1S01")'},
    c('#fg-batch','D("[data-ok]").disabled && txt(".bill-stat").includes("跳过 4 镜")','skip'),
    c('[data-x]'),c('[data-redo="1"]'),c('#fg-batch','!D("[data-ok]").disabled && txt(".bill-stat").includes("重新生成 4 镜") && txt(".modal").includes("0.80")','redo'),
    c('[data-x]'),c('#fg-filter'),c('[data-fl=attn]','S.picked==="" && D("#insp-main").disabled && txt(".insp-head .insp-id")==="E1S01"'),
    c('#fg-zoom','!!D("#fs-grid-ov.enlarged")'),...cells(3,6),{shot:'filtered',expect:'S.picked==="s3,s6"'},
    c('#fg-agent','D("#ag-in").value.includes("重新生成") && D("#ag-in").value.startsWith("请只为 E1S03 重新生成分镜图。") && D("#ag-in").value.includes("E1S06 仅诊断，未经确认不生成") && !D(".cmp-ctx") && !S.grid && txt(".insp-head .insp-id")==="E1S01" && hit(".insp-id")','handoff',440)
  ]);
  I('all',sh+'&n=32',[
    c('#fs-grid'),c('#fg-pick'),c('#fg-all','S.picked.split(",").length===32'),c('#fg-batch','!D("[data-ok]").disabled && txt(".bill-stat").includes("重新生成 0 镜")','new'),
    c('[data-x]'),c('[data-redo="1"]'),c('#fg-batch','!D("[data-ok]").disabled && !txt(".bill-stat").includes("重新生成 0 镜")','mixed'),c('[data-x]'),key('Escape','!S.pick'),key('Escape','!S.grid')
  ],1180,'dark');
  I('filter',sh+'&n=32&shot=E1S32',[
    c('#fs-filter',null,'menu'),c('[data-size=lg]','!!D(".density-lg")'),c('#fs-filter'),c('[data-fl=attn]','txt(".insp-head .insp-id")==="E1S32" && txt("#gen-id").includes("不在筛选结果中") && D("#p-prompt").readOnly && D("#p-vprompt").readOnly && !D(".if-act").offsetWidth && D("#insp-main").disabled && !D("[data-act=gen]")','outside'),
    c('#select-visible','!D(".out41") && S.shot!=="p31"'),{drag:'#fs-list [data-k=s3]',to:'#fs-list [data-k=s6]',toX:.8,wait:220,expect:'A.order[2]==="s3"'}
  ],1280);
  I('timeline',sh,[
    {click:'#fs-list [data-k=s2]',mods:8,wait:220,expect:'S.shot==="s2" && !S.pick'},
    {drag:'#fs-list [data-k=s4]',to:'#fs-list [data-k=s2]',toX:.2,wait:260,expect:'A.order[1]==="s4" && A.timeline[1]==="s2"',shotMid:'drag'},
    c('#fs-grid','S.grid && !(D(".toasts")?.offsetWidth)','clear',290),c('#fg-x'),
    c('#wb-top [data-stage=edit]','!D("#order-diff").hidden && A.timeline[1]==="s2"','independent',350),
    c('#dismiss-order','D("#order-diff").hidden && hit(".clip.v[data-cid=c1] .hr") && hit("[data-tr=c2]")'),
    {drag:'.clip.v[data-cid=c1] .hr',by:[-14,0],wait:300,expect:'A.clips[0].dur<5 && !D(".pop")',shot:'trim'},
    c('#tl-undo','A.clips[0].dur===5'),c('[data-tr=c2]','!!D(".pop")','transition')
  ]);
  I('insert',sh,[c('#fs-add',null,'menu'),c('[data-add=before]','A.order[1]==="s1" && txt("#stage").includes("E1S10") && D("#insp-main").disabled','inserted'),c('#p-prompt'),key('a','!D("#insp-main").disabled')],1920,'dark');
  I('draft',sh,[
    c('#ag-in'),{type:'保留长廊的暖光',wait:110},c('#fs-list [data-k=s3]','S.shot==="s3" && txt(".cmp-ctx").includes("仍发给 01") && txt("#switch-ref").includes("改为当前 03") && D("#ag-in").value==="保留长廊的暖光"','frozen'),
    c('#switch-ref','!D("#switch-ref") && txt(".cmp-ctx").includes("E1S03") && D("#ag-in").value==="保留长廊的暖光"','rebound'),
    c('[data-qedit=q1]'),{type:'银戳发亮',wait:110},c('#side [data-ses=done]'),c('#side [data-ses=run]','D("[data-edit=q1]").value.includes("银戳发亮") && D("#ag-in").value==="保留长廊的暖光"','resume',420),
    c('[data-save-edit=q1]','!D("[data-edit=q1]") && txt("#agentcol").includes("银戳发亮")'),c('[data-qedit=q1]'),c('[data-cancel-edit=q1]','!!D("[data-qedit=q1]")'),
    c('[data-sub]','!!D("#ag-back")','child',390),c('#ag-back','!S.sub',null,380)
  ]);
  I('card',sh+'&ses=done&shot=E1S02',[c('[data-card=s1]','S.shot==="s2" && [...document.querySelectorAll(".msg.me")].at(-1).innerText.includes("E1S01") && ![...document.querySelectorAll(".msg.me")].at(-1).innerText.includes("E1S02")','bound')],1280,'dark');
  I('source',sc,[
    c('.sb[data-k=s1] .sb-line [contenteditable]'),key('End'),{type:'谁还在鼓掌？',wait:130},c('[data-src=compare]',null,'compare'),c('[data-src=script]','txt(".sb[data-k=s1] .sb-line").includes("谁还在鼓掌")'),
    c('[data-src=read]'),c('#source-kind'),c('[data-type=screenplay]','!!D("#apply-source")','impact'),c('#apply-source','txt("#source-kind").includes("剧本")'),
    c('#source-upload'),{file:'#source-file',wait:230,expect:'D("#source-text").value.includes("谢幕") && !D("#commit-source").disabled',shot:'upload'},
    c('#commit-source','txt(".source-list").includes("excerpt.txt") && txt("[data-par]").includes("谢幕")','import')
  ],1280);
  I('agent',ag,[
    c('#conn-new','!!D("[data-eng=pi]")','add'),c('[data-eng=pi]','S.cm==="provider"','api'),
    c('[data-eng=acp]'),c('[data-meth=acp]','!!D("#new-cmd")','local'),c('[data-sec=providers]','S.sec==="providers"'),
    c('[data-channel=ark-agent-plan]','!!D("[data-price]")','plan'),c('[data-price="0"]','!!D(".modal")','rates')
  ],1280,'dark');
  I('create','v=lobby',[
    c('#new-proj'),c('[data-st=idea]'),c('#np-idea'),{type:'回声',wait:100},c('[data-st=novel]'),c('[data-st=idea]','D("#np-idea").value.includes("回声")'),
    c('[data-ra="1"]'),c('[data-md=reference]','parseFloat(getComputedStyle(D("[data-md=reference] span")).fontSize)>=13','form'),c('[data-ok]','!!D(".qn-other") && D(".nx-action").offsetWidth>0',null,400),
    c('.qn-other'),{type:'公路片观众',wait:160,shot:'answer',expect:'!D("#answer-own").disabled'},c('#answer-own','!!D("[data-qprev]")'),
    c('[data-qprev]','D(".qn-other").value==="公路片观众"'),c('.qn-other'),key('Enter','!!D("[data-qprev]")'),c('[data-qa]'),c('[data-qa]','!D("#answer-own").disabled && !!D("[data-qa][aria-pressed=true]") && !D("#idea-redo")','last'),c('#answer-own','!!D("#idea-redo") && !txt("#agentcol").includes("公路片观众") && txt(".idea-ans").includes("公路片观众")','outline',4400),
    c('#idea-redo','D("#ag-in").value===""','revise'),c('#idea-ok','!D("#idea-ok") && !!D("#writing41")','confirmed')
  ],1280);
  I('fresh',sh,[
    c('#sd-new-ses',null,null,380),c('#ag-in'),key('a'),c('#side [data-ses=run]',null,null,380),
    c('#sd-new-ses','D("#ag-in").value===""',null,380),c('#side [data-ses^=local]','D("#ag-in").value==="a"',null,380),
    c('[data-dur="4"]','txt("#insp-main").includes("1.44")')
  ]);
  I('next',sh,[c('#next-btn','D(".nx-action").offsetWidth>0 && hit("#next-btn") && !!D(".pop")','actions')],1280);
  I('receipt',sh,[c('#insp-main','D("#insp-main").disabled && txt("#insp-main").includes("已有任务")'),c('#sd-tasks','!!D(".highlight41") && !D(".toast .btn")','task')]);
  I('assets',b+'assets&agent=1&asset=waiter',[c('#add-sug'),c('#am-gen','document.querySelectorAll("[data-assetpay]").length===2'),c('[data-assetpay=waiter]','txt("#asset-total").includes("0.20")','quote')]);
  I('insert-price',sh,[
    {expect:'txt(".insp-head .insp-id")==="E1S01" && txt("#gen-scope")==="生成" && txt("[data-gen=img]").trim()==="重做分镜图 ¥0.20" && txt("[data-gen=vid]").trim()==="重新生成视频 ¥1.80" && D("[data-gen=img] .cost").offsetWidth>0 && D("[data-gen=vid] .cost").offsetWidth>0 && hit("[data-gen=img]") && hit("[data-gen=vid]")'},
    c('[data-pane=video]','!!D("#vplay") && !D(".run-card") && !D("#insp-main").disabled','video'),
    c('[data-gen=img]','!!D(".run-card") && D("#insp-main").disabled')
  ],1180);
  I('cut-permission',ed,[c('.clip.v[data-cid=c6]','D("[data-geni]").disabled && txt("[data-geni]").includes("等待审批")'),c('#pl-pe','D("#pe-go").disabled && txt("#pe-go").includes("等待审批")','locked'),c('#pe-x')],1920,'dark');
  I('manual',b+'script',[
    c('[data-ep="4"]','!S.agent && S.ep===4 && D("#wb-top [data-stage=shots]").disabled && txt(".lock43").includes("先建至少一镜") && D("#draft-agent").disabled','start'),
    c('.ep-draft42'),{type:'取声窗里探出一只手。',wait:120},c('#draft-add','A.order.length===1 && txt(".sb-text").includes("取声窗") && !D("#wb-top [data-stage=shots]").disabled','first'),
    c('#draft-add','A.order.length===2'),{type:'洛晴无声地拍手。',wait:195,expect:'txt(".sb[data-k=ep4s2] .sb-text").includes("拍手")',shot:'second'},
    c('#wb-top [data-stage=shots]','!S.agent && A.order.length===2 && S.shot==="ep4s2" && D("#p-prompt").value.includes("拍手") && txt(".insp-head .insp-id")==="E4S02" && !D("#insp-main").disabled','board'),
    c('#wb-top [data-stage=edit]','A.timeline.join()==="ep4s1,ep4s2" && D("#order-diff").hidden','timeline'),c('#tl-export','txt(".modal").includes("第 4 集") && txt(".modal").includes("2 张图")'),c('[data-c]'),c('[data-ep="1"]','A.order.length===9 && A.timeline.length===9')
  ],1280,'dark');
  I('selection',sc+'&ep=4',[
    c('.ep-draft42'),{type:'洛晴站在取声窗前。\n她拍了一下手，四周静得出奇。',wait:135},{selectLine:true,wait:140,expect:'txt("#draft-add").includes("用选段建镜")',shot:'selected'},
    c('#draft-add','txt(".sb-text")==="她拍了一下手，四周静得出奇。" && D(".ep-draft42").value.startsWith("洛晴站在")','clip'),
    c('#draft-agent','D("#ag-in").value.includes("第 4 集") && D("#ag-in").value.includes("洛晴站在") && D("#ag-in").value.includes("保留已有镜头")','split',440)
  ],1180);
  I('dialogue',sc,[
    c('.sb[data-k=s7] .sb-hint span','!!D("[data-extend]") && txt(".sb[data-k=s7]").includes("延长到 8 秒")'),{wheel:'.doc-scroll',dy:126,wait:360,expect:'hit("[data-extend]")',shot:'before'},
    c('.sb[data-k=s7] [data-extend]','txt(".sb[data-k=s7] .sb-lang").includes("8s") && !D(".sb[data-k=s7] .sb-hint") && txt(".dh-meta").includes("43s")','after')
  ],1440,'dark');
  I('unsupported',sc+'&vm=0',[c('.sb[data-k=s7] .sb-text','!D("[data-extend]") && txt(".sb[data-k=s7] .sb-hint").includes("未配置视频模型")'),c('[data-split=s7]','D("#ag-in").value.includes("E1S07")')],1280);
  I('permission',b+'shots&shot=E1S06',[
    {expect:'hit(".fail-card [data-fix=s6]") && !S.agent',shot:'failure'},
    c('.fail-card [data-fix=s6]','S.ses==="approve" && txt("#appr-a6").includes("生成前仍会询问") && txt("#appr-a6").includes("休止符") && !hit(".fail-card [data-fix=s6]")','edit',420),
    c('[data-ap=allow_session]','hit("#appr-a6g [data-ap=allow_once]") && D("#p-prompt").value.includes("休止符") && !D("#appr-a6g [data-ap=allow_session]") && !D(".run-card") && txt("#appr-a6g").includes("0.20") && D("#insp-main").disabled','paid',390),
    c('#appr-a6g [data-ap=deny]','!S.agent && S.shot==="s6" && !D(".run-card") && !!D(".todo-card") && !D("#insp-main").disabled','declined')
  ],1440);
  I('changed',sh+'&shot=E1S06&ses=approve',[c('[data-ap=allow_once]'),c('#p-prompt'),key('a'),c('#appr-a6g [data-ap=allow_once]','!D(".run-card") && txt("#ag-body").includes("描述已变，未生成") && !D("#insp-main").disabled')],1440);
  I('approved',sh+'&shot=E1S06&ses=approve',[c('[data-ap=allow_once]','!D(".run-card") && !!D("#appr-a6g")'),c('#appr-a6g [data-ap=allow_once]','!!D(".run-card") && D("#insp-main").disabled','task',320)],1180,'dark');
  I('issues',sh,[
    c('#next-btn','txt(".nx-k").includes("3") && !!D(".facts [data-fix=s3]") && !!D(".facts [data-fix=s6]")','list'),
    c('.facts [data-fix=s3]','txt(".compare43").includes("冰蓝色微光") && txt(".compare43").includes("琥珀色微光")','compare'),
    c('[data-keep]','!!D(".facts") && !D(".facts [data-fix=s3]") && txt(".nx-k").includes("2")','returned'),
    key('Escape'),c('#wb-top [data-stage=assets]','txt(".nx-k").includes("2")'),c('#wb-top [data-stage=script]','txt(".nx-k").includes("2") && txt(".crumb b").includes("第 1 集 · 暗号")'),c('#wb-top [data-stage=edit]','txt(".nx-k").includes("2")')
  ]);
  I('resolve',ed,[
    c('#tl-export','txt("[data-ex=final]").includes("还缺 7 段，本次可生成 1 段 · ¥1.44") && txt("[data-ex=final]").includes("其余 6 段后续另计")','quote'),
    c('[data-vid]','txt(".modal").includes("已在生成或排队，本次不重复提交") && !!D("[data-fix=s6]")','details'),
    c('.modal [data-fix=s6]','S.shot==="s6" && !!D("#appr-a6") && !!D("#back-issue")','review',360),
    c('#back-issue','S.stage==="edit" && !!D(".modal [data-fix=s6]") && S.ses==="done"'),
    c('[data-fix=s3]'),c('[data-update]','S.shot==="s3" && !!D("#back-issue") && txt("#insp-main").includes("更新分镜图")'),
    c('#back-issue','S.stage==="edit" && !!D(".modal [data-fix=s3]")'),c('[data-submit-final]','!D(".modal") && !!D(".toast")')
  ],1280,'dark');
  I('resume',sh,[c('#fs-filter'),c('[data-fl=attn]','D("#p-prompt").readOnly && D("#m-img").disabled && D("[data-dur]").disabled && D("#ver-btn").disabled','readonly'),c('#resume-target','S.filter==="all" && S.shot==="s1" && !D("#p-prompt").readOnly && hit("#insp-main")')],1180,'dark');
  I('handoff',sh+'&n=32',[c('#fs-grid'),c('#fg-pick'),c('#fg-filter'),c('[data-fl=attn]'),c('[data-redo="1"]'),c('#fg-all','S.picked.split(",").length===4','scope'),c('#fg-agent','D("#ag-in").value.startsWith("请只为 E1S03、E1S15 重新生成分镜图。") && D("#ag-in").value.includes("E1S06、E1S21 仅诊断，未经确认不生成") && D("#ag-in").value.includes("等待审批") && !D(".cmp-ctx")','message',420)],1440,'dark');
  I('delivery',ed,[c('#tl-export','txt(".modal").includes("1.44")','entry'),c('[data-vid]','txt(".modal").includes("1.44")','details'),c('[data-x]'),c('[data-go]'),c('#sd-tasks','!!D(".highlight41") && !D(".toast .btn")')]);
  for (const w of Object.keys(SIZES).map(Number)) for (const t of ['light','dark']){
    for(const [n,h] of Object.entries({shots:sh,script:sc,reader:sc+'&reader=1',assets:b+'assets&asset=waiter&agent=1',edit:ed,project:'v=psettings&agent=1',lobby:'v=lobby',agent:ag,providers:pv}))add(n,h,w,t);
  }
  for(const [n,h,w,t] of [
    ['wide',sh+'&ar=16',1440],['wide',sh+'&ar=16&n=32',2560,'dark'],['strip',sh+'&n=32&shot=E1S20',2560],['wide-manual',sh+'&ar=16&side=exp',1440,'dark'],
    ['stale',sh+'&shot=E1S03',1180],['approve',sh+'&ses=approve&shot=E1S06',1180,'dark'],['compare',sh+'&vw=cmp&ar=16',1440,'dark'],['compare',sh+'&vw=cmp',1280],
    ['perm',sh+'&demo=perm',1440],['model',sh+'&demo=model',1440,'dark'],['empty',sh+'&vm=0&demo=facts',1180],['usage','v=settings&sec=usage',1440],
    ['review',sc+'&review=1&ann=1',1920,'dark'],['grid',sh+'&grid=1&n=32',1920,'dark'],['grid',sh+'&demo=pick',1180],['account','v=lobby&demo=user',1280,'dark']
  ])add(n,h,w,t);
  for(const n of ['script','assets','shots','edit'])add('closed-'+n,b+n+'&agent=0'+(n==='assets'?'&asset=waiter':''));
  for(const n of ['about','general','appearance'])add(n,'v=settings&sec='+n);
  for(const n of ['style','models','voice','memory'])add('project-'+n,'v=psettings&agent=1&psec='+n);
  for(const [n,h] of Object.entries({setup:sh+'&ses=setup',new:sh+'&ses=new','provider-api':ag+'&conn=cc-api','task-center':sh+'&tc=1','missing':sh+'&shot=E1S08'}))add(n,h);
  add('project-closed','v=psettings&agent=0');
  add('source-compare',sc+'&src=1',1440);
  add('idle',sh+'&ses=idle',1440,'dark');
  add('closed-reader',sc.replace('agent=1','agent=0')+'&reader=1');
  add('settings-expired',ag+'&conn=cx-sub&oa=expired',1440,'dark');
  add('no-video',sh+'&vm=0');
  I('track',ed,[c('[data-tab=audio]','!D("[data-tab=text],[data-tab=trans]")','audio'),c('.track.tt .clip','txt("#clip-insp").includes("样式")','subtitles')],1920,'dark');
  return j;
}


const port = 9300 + Math.floor(Math.random() * 500);
const prof = '/tmp/arcreel-v7-chrome-' + port;
const chrome = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', [
  '--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${prof}`, '--no-first-run', '--no-default-browser-check',
  '--hide-scrollbars', '--force-color-profile=srgb', '--allow-file-access-from-files', 'about:blank'
], { stdio: 'ignore' });
const sleep = ms => new Promise(r => setTimeout(r, ms));
let wsUrl;
for (let i = 0; i < 60 && !wsUrl; i++) { await sleep(150); try { const r = await fetch(`http://127.0.0.1:${port}/json/list`); const l = await r.json(); wsUrl = l.find(t => t.type === 'page')?.webSocketDebuggerUrl; } catch {} }
if (!wsUrl) { console.error('no chrome'); process.exit(1); }
const ws = new WebSocket(wsUrl);
await new Promise(r => ws.onopen = r);
let id = 0; const pend = new Map(); const errors = [];
ws.onmessage = e => { const m = JSON.parse(e.data); if (m.id && pend.has(m.id)) { pend.get(m.id)(m); pend.delete(m.id); } else if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text); else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push(m.params.args.map(a => a.value).join(' ')); };
const send = (method, params = {}) => new Promise(r => { const i = ++id; pend.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
await send('Runtime.enable'); await send('Page.enable');
const evaluate = async expr => { const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }); if (r.result?.exceptionDetails) return { __err: r.result.exceptionDetails.exception?.description || r.result.exceptionDetails.text }; return r.result?.result?.value; };

const CHECK = `(() => {
  const vw = innerWidth, vh = innerHeight, de = document.documentElement;
  const vis = el => { if (!el || el.hidden || !(el.getBoundingClientRect().width > 0) || getComputedStyle(el).visibility === 'hidden') return false; for (let e = el; e && e !== document.body; e = e.parentElement) if (+getComputedStyle(e).opacity < .05) return false; return true; };
  const nm = el => el.id ? '#' + el.id : '.' + el.className.toString().split(' ').filter(Boolean).slice(0, 2).join('.');
  const out = [];
  document.querySelectorAll('#side, #agentcol.open, .wb-top, #pane-insp, .modal, .pop, .wb-body > *, .settings > *, .dock, .stage-cap, .stage-frame, .pl-frame, .rv-panel, #fs-grid-ov').forEach(el => {
    if (!vis(el)) return; const r = el.getBoundingClientRect();
    if (r.right > vw + 1 || r.bottom > vh + 1 || r.left < -1 || r.top < -1) out.push(nm(el) + ' ' + [r.left, r.top, r.right, r.bottom].map(Math.round).join(','));
  });
  // 竖排断字：有自身文字、很窄、却排了 3 行以上
  const vert = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode());) {
    const s = n.textContent.trim(); if (s.length < 3) continue;
    const el = n.parentElement; if (!el || !vis(el) || el.closest('svg, .tip, script, style, .sketch')) continue;
    const fs = parseFloat(getComputedStyle(el).fontSize) || 12;
    const rg = document.createRange(); rg.selectNodeContents(n);
    const rs = [...rg.getClientRects()].filter(r => r.width > 0); if (!rs.length) continue;
    const tops = new Set(rs.map(r => Math.round(r.top / 2)));
    const w = Math.max(...rs.map(r => r.width));
    if (tops.size >= 3 && w < fs * 3.2) vert.push(s.slice(0, 10) + '@' + nm(el));
    if (vert.length > 6) break;
  }
  // 文本被硬裁切
  const clipped = [];
  document.querySelectorAll('.btn, .seg-btn, .chip, .next, h1, h2, h3, .fs-filter').forEach(el => { if (!vis(el)) return; if (el.scrollWidth > el.clientWidth + 2 && getComputedStyle(el).textOverflow !== 'ellipsis' && getComputedStyle(el).overflow !== 'visible') clipped.push((el.textContent || '').trim().slice(0, 14)); });
  // Agent 不遮挡舞台与主按钮
  const occ = [];
  const ag = document.querySelector('#agentcol.open');
  if (vis(ag)) {
    const a = ag.getBoundingClientRect();
    document.querySelectorAll('.stage-frame, .pl-frame, #insp-main, #next-btn, .dock, .stage-cap, #center, #pane-insp').forEach(el => {
      if (!vis(el)) return; const r = el.getBoundingClientRect();
      const ix = Math.min(a.right, r.right) - Math.max(a.left, r.left), iy = Math.min(a.bottom, r.bottom) - Math.max(a.top, r.top);
      if (ix > 1 && iy > 1) occ.push(nm(el));
    });
  }
  // 检查器主按钮可见且未被盖住
  let inspBtn = null; const ib = document.querySelector('#insp-main');
  if (vis(ib) && !ib.disabled && !document.querySelector('#viewer, .scrim')) { const r = ib.getBoundingClientRect(); const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); inspBtn = r.bottom <= vh + 1 && hit && ib.contains(hit) ? 'ok' : 'HIDDEN'; }
  const pf = document.querySelector('.stage-frame, .pl-frame');
  const plan = window.__v7?.plan;
  const tl=document.querySelector('.timeline'),last=document.querySelector('.track.tm');
  if(vis(tl)&&vis(last)&&last.getBoundingClientRect().bottom>tl.getBoundingClientRect().bottom+1)out.push('track-overflow');
  const inspector=document.querySelector('#inspector');
  if(vis(inspector)){
    const tag=inspector.querySelector('.insp-head .insp-id'),id=window.__v7.shotId;
    const r=tag?.getBoundingClientRect(),head=inspector.querySelector('.insp-head')?.getBoundingClientRect();
    if(!vis(tag)||tag.innerText.trim()!==id||!/^E[1-9][0-9]*S[0-9]+$/.test(id)||tag.scrollWidth>tag.clientWidth+1||
       r.left<head.left||r.right>Math.min(vw,head.right,inspector.querySelector('.insp-title').getBoundingClientRect().left)+1||
       r.top<0||r.bottom>vh||r.height<10||r.width<30)out.push('inspector-shot-id');
    if(inspector.querySelector('#gen-id')?.textContent.includes(id))out.push('duplicate-shot-id');
  }
  const title=document.querySelector('#ep-title');
  if(title&&(!vis(title)||!title.innerText.trim()||getComputedStyle(title).fontSize!==getComputedStyle(title.parentElement).fontSize||title.getBoundingClientRect().right>title.parentElement.getBoundingClientRect().right+1))out.push('title-hidden');
  const nx=document.querySelector('#next-btn .nx-action');
  if(nx && (!vis(nx)||nx.scrollWidth>nx.clientWidth+2&&nx.clientWidth>0))out.push('next-cut');
  const ctr = document.querySelector('#center');
  const dock = document.querySelector('.dock.seq');
  const sc = document.querySelector('#fs-scroll');
  // 胶片单元尺寸异常（曾因 .viewer 撞类名，查看浮层里的单元变成 position:fixed 铺满一行）
  const badCell = [...document.querySelectorAll('.fs-cell')].filter(c => vis(c) && (getComputedStyle(c).position === 'fixed' || c.getBoundingClientRect().height > 420)).length;
  // 查看浮层未缩放时，画面必须完整落在半区里（曾因 16:9 规则被裁成 2:1）
  const vwClip = [...document.querySelectorAll('.vw-stage:not(.zoomed) .vw-pane')].filter(p => { const f = p.querySelector('.vw-fit'); if (!f) return false; const a = p.getBoundingClientRect(), b = f.getBoundingClientRect(); return b.width > a.width + 2 || b.height > a.height + 2; }).length;
  const ep=document.querySelector('#ep-list [aria-current]');
  if(ep){
    if(document.querySelector('[data-fold=eps],.sd-eps button.sd-h,.sd-eps .fold,#rail-ep'))out.push('episodes-foldable');
    const list=ep.parentElement,r=list.getBoundingClientRect();
    for(const e of [ep.previousElementSibling,ep,ep.nextElementSibling].filter(Boolean)){
      const b=e.getBoundingClientRect();
      if(b.top<r.top-1||b.bottom>r.bottom+1||b.bottom>document.querySelector('.sd-ses').getBoundingClientRect().top+1)out.push('episode-hidden '+e.dataset.ep);
    }
  }
  if(document.querySelector('#ag-body')?.innerText.match(/E\\d+S00\\b/))out.push('missing-stable-number');
  if(document.querySelector('#rv-open.rv-only small')?.textContent!=='V7' || !document.title.includes('V7'))out.push('review-version');
  if(!window.__v7?.S)out.push('missing-v7-api');
  if(vis(document.querySelector('#cfg-perm'))&&document.querySelector('#cfg-perm').textContent.trim().length>6)out.push('permission-chip-long');
  if(vis(document.querySelector('.picker42'))&&(!vis(document.querySelector('#cfg-perm'))||!vis(document.querySelector('#cfg-model'))||document.querySelector('#picker-perm')||document.querySelectorAll('[data-effort] small').length!==1))out.push('picker-controls');
  for(const el of document.querySelectorAll('#inspector [data-gen]:not(:disabled)')){
    if(!vis(el))continue;
    if(!vis(el.querySelector('.cost'))||!el.innerText.includes('¥')||!el.innerText.match(/生成|重做|更新/)||el.scrollWidth>el.clientWidth+2||el.getBoundingClientRect().right>vw+1)out.push('unpriced '+nm(el));
  }
  const actions=[...document.querySelectorAll('[data-fix]')].filter(vis).map(el=>el.dataset.fix);
  if(new Set(actions).size!==actions.length)out.push('duplicate issue');
  const banned='#ag-ses,#ag-bubble,#side [data-parent],.sub-card,#resume-ag,.pc-ag,.rs-agent,.acard-more,[data-miss],[data-ask],[data-goscript],#pl-subs,#ci-tr,[data-refine],#cd-prov,#cn-goprov,[data-ik=outline],.np-mode .rec,.stage-frame [data-act=gen],.stage-frame [data-act=regen],.stage-frame [data-act=retry]';
  document.querySelectorAll(banned).forEach(el=>out.push('duplicate '+nm(el)));
  for(const selector of ['[data-ses]','[data-sub]','#sd-new-ses','#sd-tasks,#g-tasks','#rv-open']){
    const keys=[...document.querySelectorAll(selector)].filter(el=>!el.closest('#review-panel')).map(e=>e.dataset.ses||e.dataset.sub||selector);
    if(new Set(keys).size<keys.length)out.push('duplicate '+selector);
  }
  return { vw, vh, rootFs: getComputedStyle(de).fontSize, badCell, vwClip, hscroll: de.scrollWidth > vw + 1, out, vert, clipped: clipped.slice(0, 6), occ, inspBtn,
    frame: pf && vis(pf) ? [Math.round(pf.getBoundingClientRect().width), Math.round(pf.getBoundingClientRect().height)] : null,
    center: ctr ? Math.round(ctr.getBoundingClientRect().width) : null, min: plan?.min ?? null, steps: plan?.steps?.join('>') || '', side: plan?.side, agent: plan?.agPx, insp: plan?.inspPx,
    dockH: dock ? Math.round(dock.getBoundingClientRect().height) : null, stripVis: sc ? Math.floor(sc.clientWidth / ((document.querySelector('#fs-list .fs-cell')?.getBoundingClientRect().width || 1) + 4)) : null };
})()`;

async function center(sel, fx = .5, fy = .5) {
  return evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (!el) return null; el.scrollIntoView({ block: 'nearest', inline: 'nearest' }); const r = el.getBoundingClientRect(); return [r.left + r.width * ${fx}, r.top + r.height * ${fy}]; })()`);
}
const mouse = (type, x, y, extra = {}) => send('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1, ...extra });
async function step(s, j, log) {
  if (s.click) {
    const sels = s.click.split(',').map(x => x.trim()); let p = null;
    for (const sel of sels) { p = await center(sel); if (p) break; }
    if (!p) { if (!s.optional) log.push('MISSING ' + s.click); }
    else { await mouse('mouseMoved', p[0], p[1], { buttons: 0 }); await mouse('mousePressed', p[0], p[1], { modifiers: s.mods || 0 }); await mouse('mouseReleased', p[0], p[1], { modifiers: s.mods || 0 }); }
  }
  if(s.selectLine){
    await send('Input.dispatchKeyEvent',{type:'keyDown',key:'Home',code:'Home',modifiers:8,commands:['moveToBeginningOfLineAndModifySelection']});
    await send('Input.dispatchKeyEvent',{type:'keyUp',key:'Home',code:'Home'});
  }
  if (s.key) {
    const code = s.key.length === 1 ? 'Key' + s.key.toUpperCase() : s.key;
    await send('Input.dispatchKeyEvent', { type: 'keyDown', key: s.key, code, windowsVirtualKeyCode: { Enter:13, Escape: 27, ArrowRight: 39, ArrowLeft: 37, End: 35 }[s.key] || s.key.toUpperCase().charCodeAt(0), text: s.key==='Enter'?'\r':s.key.length === 1 ? s.key : undefined });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', key: s.key, code });
  }
  if (s.wheel) { const p = await center(s.wheel); if (p) await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: p[0] + (s.dx || 0), y: p[1], deltaX: 0, deltaY: s.dy }); else log.push('MISSING ' + s.wheel); }
  if (s.drag) {
    const a = await center(s.drag);
    const b = s.to ? await center(s.to, s.toX ?? .5) : a && [a[0] + s.by[0], a[1] + s.by[1]];
    if (!a || !b) log.push('MISSING ' + s.drag + ' / ' + s.to);
    else {
      await mouse('mouseMoved', a[0], a[1], { buttons: 0 }); await mouse('mousePressed', a[0], a[1]);
      for (let i = 1; i <= 12; i++) { await mouse('mouseMoved', a[0] + (b[0] - a[0]) * i / 12, a[1] + (b[1] - a[1]) * i / 12); await sleep(16); }
      if (s.shotMid) { await sleep(60); await capture(`${j.name}_${s.shotMid}`); }
      await mouse('mouseReleased', b[0], b[1]);
    }
  }
  if (s.type) await send('Input.insertText',{text:s.type});
  if(s.file){
    const file=prof+'/excerpt.txt';writeFileSync(file,'谢幕后，闻铎把取声券放回寄存格。\n\n洛安又听见那两声短拍。');
    const {result:{root}}=await send('DOM.getDocument');
    const {result:{nodeId}}=await send('DOM.querySelector',{nodeId:root.nodeId,selector:s.file});
    if(nodeId)await send('DOM.setFileInputFiles',{nodeId,files:[file]});else log.push('MISSING '+s.file);
  }
  if (s.wait) await sleep(s.wait);
  if(s.settle || s.shot==='c-open' || s.shot==='e-back') {
    for(let i=0;i<36 && await evaluate('!!document.querySelector(".morph-ghost")');i++)await sleep(35);
  }
  // 在中间帧取样时检查原行与浮层。PNG 编码耗时可能超过动画剩余时长。
  const checkStep=async()=>{
    if (s.expect) { const ok = await evaluate(`(() => { const A=window.__v7,S=A.S,D=sel=>document.querySelector(sel),txt=sel=>D(sel)?.textContent||'',hit=sel=>{const e=D(sel),r=e?.getBoundingClientRect();return !!r && e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}; return !!(${s.expect}); })()`); if (ok !== true) log.push(`EXPECT✗ ${s.expect} → ${JSON.stringify(ok)}`); else log.push(`✓ ${s.expect}`); }
  };
  const moving=s.shot?.endsWith('opening')||s.shot?.endsWith('closing');
  if(moving)await checkStep();
  if(s.shot){
    if(!moving){
      await mouse('mouseMoved',1,1,{buttons:0});await sleep(115);
    }
    await capture(`${j.name}__${s.shot}`);
  }
  if(!moving)await checkStep();

}
const inventory={};
function inventoryForPage(){
 const seen={};
 for (const el of document.querySelectorAll('button, input, textarea, select, summary,[contenteditable], [tabindex="0"],[role=button],[data-rz],[data-ex],[data-cid],.hr,.hl,#drop-source,.drop,.ruler,.playhead')){
   if(el.id==='pl-frame'||!el.getClientRects().length||el.closest('#review-cap,.rv-panel,#tokens,.morph-ghost')||getComputedStyle(el).visibility==='hidden')continue;
   const group=el.closest('.modal,.pop,#task-center,#side,#agentcol,#wb-top,.g-top,#pane-insp,#center,.set-nav,.set-main,.lobby');
   const key=group?.id||(group?.matches('.set-nav')?'set-nav':group?.classList[0])||'other';
   const name=el.getAttribute('aria-label')||el.dataset.tip||el.getAttribute('title')||el.placeholder||el.innerText||el.id||el.closest('label')?.innerText||el.classList[0];
   const obj=el.id||Object.entries(el.dataset).filter(([k])=>!['tip','tipSide','needs'].includes(k)).map(([k,v])=>k+'='+v).join(' ')||el.classList[0]||el.tagName;
   (seen[key]??=[]).push([obj,(name||'').replace(/<[^>]*>/g,'').replace(/\s+/g,' ').trim().slice(0,60),el.disabled?'disabled':el.ariaPressed==='true'||el.classList.contains('on')?'selected':'']);
 }
 return seen;
}
async function capture(name) { inventory[name]=await evaluate('('+inventoryForPage.toString()+')()'); const shot = await send('Page.captureScreenshot', { format: 'png' }); writeFileSync(`${OUT}/${name}.png`, Buffer.from(shot.result.data, 'base64')); }

const report = []; let bad = 0;
for (const j of jobs()) {
  if (filter && !filter.split(",").some(f=>j.name.includes(f))) continue;
  errors.length = 0;
  await send('Emulation.setDeviceMetricsOverride', { width: j.w, height: j.h, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: 'about:blank' }); await sleep(60);
  await send('Page.navigate', { url: FILE + '#' + j.hash });
  await sleep(j.wait || (j.hash.includes('demo=') ? 680:420));
  const log = [];
  if (j.steps) { for (const s of j.steps) await step(s, j, log); }
  const m = await evaluate(CHECK);
  if (!j.steps) await capture(j.name);
  const fails = [];
  if(m.clipped.length) fails.push('CLIP:'+m.clipped.join('/'));
  if(j.hash.includes('agent=1') && (j.hash.startsWith('v=wb') || j.hash.startsWith('v=psettings')) && !j.steps && !m.agent)fails.push('AGENT-CLOSED');
  if (m.hscroll) fails.push('HSCROLL');
  if (m.out.length) fails.push('OUT:' + m.out.join(' | '));
  if (m.vert.length) fails.push('VERT:' + m.vert.join(' / '));
  if (m.occ.length) fails.push('OCCLUDES:' + m.occ.join(','));
  if (m.inspBtn === 'HIDDEN') fails.push('INSP-BTN-HIDDEN');
  if (m.center != null && m.min != null && m.center < m.min - 1 && !j.name.includes('morph')) fails.push(`STAGE<${m.min}`);
  if (m.frame && m.frame[1] < 240) fails.push('FRAME-SMALL');
  if (m.badCell) fails.push('FS-CELL-BROKEN:' + m.badCell);
  if (m.vwClip) fails.push('VIEWER-FRAME-CLIPPED:' + m.vwClip);
  if (errors.length) fails.push('ERR:' + errors.join(' | '));
  if (log.some(l => !l.startsWith('✓'))) fails.push(...log.filter(l => !l.startsWith('✓')));
  if (fails.length) bad++;
  report.push({ name: j.name, ...m, fails, log });
  console.log(`${fails.length ? '✗' : '✓'} ${j.name.padEnd(34)} fs${m.rootFs} c=${m.center ?? '-'}/${m.min ?? '-'} [${m.side ?? ''} ag${m.agent ?? ''} in${m.insp ?? ''}] ${m.steps ? 'steps=' + m.steps : ''} frame=${m.frame ? m.frame.join('x') : '-'} dock=${m.dockH ?? '-'} strip≈${m.stripVis ?? '-'}${m.clipped.length ? ' clip:' + m.clipped.join('/') : ''} ${fails.join(' ')}${j.steps ? ' ' + log.filter(l => l.startsWith('✓')).length + '/' + log.length + ' checks' : ''}`);
}
writeFileSync(`${OUT}/controls.json`, JSON.stringify(inventory, null, 2));
writeFileSync(`${OUT}/report.json`, JSON.stringify(report, null, 2));
console.log(`\n${report.length} jobs, ${bad} with failures`);
ws.close(); chrome.kill(); await sleep(200); rmSync(prof, { recursive: true, force: true });

process.exitCode=bad?1:0;
