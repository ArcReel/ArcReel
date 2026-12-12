
/* 设置共用左侧对象、右侧详情。API 引用仅为界面投影。 */
const VENDORS=[
 ['火山方舟','方','#2368ae','ark','ark-agent-plan','ark-coding-plan'],
 ['Google','G','#5574cd','gemini-aistudio','gemini-vertex'],
 ['Anthropic','A','#bd6545','anthropic'],['DeepSeek','D','#3769eb','deepseek'],
 ['OpenAI','O','#157769','openai'],['可灵','K','#348a59','kling'],
 ['通义千问','千','#6550cb','dashscope'],['MiniMax','M','#de5263','minimax','minimax-coding-plan'],
 ['智谱','智','#375095','zhipu','zhipu-coding-plan'],['月之暗面','月','#345079','moonshot','kimi-code'],
 ['小米','米','#df712c','xiaomi','xiaomi-token-plan'],['Vidu','V','#8071b8','vidu'],['xAI','X','#5e657c','grok'],['Agnes','Ag','#286d69','agnes']
].map(([name,mono,tint,...channels])=>({name,mono,tint,channels}));
const PLAN_NAME={'ark-agent-plan':'Agent Plan','ark-coding-plan':'Coding Plan','gemini-aistudio':'AI Studio','gemini-vertex':'Vertex AI','kimi-code':'Kimi Code','minimax-coding-plan':'Coding Plan','zhipu-coding-plan':'Coding Plan','xiaomi-token-plan':'Token Plan'};
const PLAN=k=>PLAN_NAME[k]||'标准 API';
const vendorsFor=k=>VENDORS.find(v=>v.channels.includes(k))||VENDORS[0];
const KEYS=new Set(['ark','ark-agent-plan','gemini-aistudio','anthropic','deepseek']);
const configuredVendors=()=>VENDORS.filter(v=>v.channels.some(c=>KEYS.has(c))).length;
const billing={}, offModels=new Set();
const byPlan=k=>billing[k]??(/plan|kimi-code/.test(k));
const badge=(o)=>`<span class="cfg-mark" style="--t:${o.tint}">${o.mono}</span>`;
const selectCfg=(opts,value,id)=>`<select class="input" id="${id}">${opts.map(opt=>`<option ${value===opt?'selected':''}>${esc(opt)}</option>`).join('')}</select>`;
const field=(title,element)=>`<label class="cfg-field"><span>${title}</span>${element}</label>`;
const pair=(name,desc)=>`<span class="cfg-pair"><b>${esc(name)}</b><em>${esc(desc)}</em></span>`;
const cfgHeader=(name,note)=>`<header class="set-h"><h1>${name}</h1><p class="muted">${note}</p></header>`;
const redraw=()=>{writeHash();renderMain(false)};
let defaultPermission='auto';
function agentConnSection(){
 const c=connBy(S.conn)||CONNS[0];
 const group=(title,api)=>`<h4>${title}</h4>${sources42(api).map(t=>{
   const e=api?vendorsFor(t.channel):ENGINES[t.eng];
   return `<button class="cfg-option ${!S.cn && c===t?'on':''}" ${!S.cn&&c===t?'disabled aria-current="true"':''} data-conn="${t.id}">${logo42(t,'cfg-mark')}${pair(api?t.name:e.n,api?t.def:t.meth==='acp'?'本地命令':t.name)}
    ${t.isDefault?'<span class="tag41">默认</span>':(c!==t||S.cn)&&t.st==='expired'?'<span class="st err">失效</span>':''}</button>`}).join('')}`;
 return cfgHeader('Agent','为新会话选择默认模型和权限。正在进行的会话保留原设置。')+`
 <div class="island perm41" ${needs('approval-scope')}><b>新会话权限</b><div class="seg">${Object.entries(PERM).map(([k,p])=>`<button class="seg-btn ${defaultPermission===k?'on':''}" data-perm="${k}">${p.t}</button>`).join('')}</div><p class="muted">${PERM[defaultPermission].d}</p></div>
 <div class="cfg-cols"><nav class="cfg-nav island">${group('订阅与本地',false)}${group('供应商模型',true)}
 ${S.cn?'':`<button class="btn btn-soft" id="conn-new">${ic('plus','i-sm')}新建 Agent</button>`}</nav>
 <section class="cfg-detail island">${S.cn?agentForm():agentDetails(c)}</section></div>`;
}
function agentDetails(c){
 const e=ENGINES[c.eng],api=c.meth==='provider',acp=c.meth==='acp', [label,st]=connStatus(c);
 return `<header>${logo42(c,'cfg-mark')}${pair(api?c.name:e.n,api?'供应商模型 · 自动选择引擎':acp?'本地 ACP 命令':c.name)}${c.st==='expired'&&S.oa==='expired'?'':`<span class="st ${st}">${label}</span>`}</header>
 ${api?`<div class="cfg-row">${pair('API 密钥',c.prov)}</div>`:acp?field('启动命令',`<input class="input mono" id="local-command" value="${esc(c.cmd)}">`):c.st==='expired'?oauthFlowHTML(c.eng):`<div class="cfg-row">${pair('订阅账号','官方登录 · '+c.acct)}<span class="tag41">订阅包含</span></div>`}
 ${!api?`<div class="cfg-row">${pair('引擎状态',acp?'使用本机命令':'由 ArcReel 管理 · 自动检查更新')}<span class="st ok">就绪</span></div>`:''}
 <div class="cfg-fields">${field('默认模型',selectCfg(c.models,c.def,'cfg-default'))}${c.effort==='—'?'':field('推理强度',selectCfg(['低','中','高'],c.effort,'cfg-effort'))}</div>
 <p class="cfg-note">${api?'仅列出此方案中支持 Agent 的文本模型，密钥由供应商统一管理。':'切换模型只影响之后新建的会话。可在输入框下方单独选择。'}</p>
 <footer>${c.isDefault?'':'<button class="btn btn-line" id="make-default" '+(c.st!=='ok'?'disabled':'')+'>设为默认</button>'}<span class="sp"></span><button class="btn btn-primary" id="cfg-save" ${c.st!=='ok'?'disabled':''}>保存更改</button></footer>`;
}
function agentForm(){
 const eng=ENGINES[S.cn]||ENGINES.cc,method=eng.meth[S.cm]?S.cm:Object.keys(eng.meth)[0];
 const api=CONNS.filter(c=>c.eng===S.cn && c.meth==='provider'&&c.st==='ok');
 return `<header>${pair('新建 Agent','选择引擎支持的接入方式')}<button id="cfg-cancel" class="btn btn-sm btn-ghost">取消</button></header>
 <h4>1　引擎</h4><div class="seg">${Object.entries(ENGINES).map(([k,e])=>`<button class="seg-btn ${k===S.cn?'on':''}" data-eng="${k}">${e.n}</button>`).join('')}</div>
 <h4>2　接入方式</h4><div class="mode-options">${Object.keys(eng.meth).map(k=>`<button class="btn ${k===method?'btn-soft':'btn-line'}" data-meth="${k}">${ic(METHODS[k].ic,'i-xs')}${METHODS[k].t}</button>`).join('')}</div>
 <h4>3　配置</h4>
 ${method==='oauth'?oauthFlowHTML(S.cn):method==='acp'?field('本地 ACP 命令','<input class="input mono" id="new-cmd" value="storyteller-agent --acp">'):`<div class="cfg-row">${api.length?field('引用已配置的模型',`<select id="api-ref" class="input">${api.map(c=>c.models.map(m=>`<option value="${c.id}|${esc(m)}">${esc(c.name)} · ${esc(m)}</option>`).join('')).join('')}</select>`):'暂无兼容的供应商模型'}</div>`}
 <footer><span class="cfg-note">${method==='provider'?'按兼容协议筛选，不复制密钥。':eng.meth[method]}</span><button class="btn btn-primary" id="cfg-create" data-method="${method}" ${method==='oauth'&&S.oa!=='ok'||method==='provider'&&!api.length?'disabled':''}>${method==='provider'?'使用此模型':'保存'}</button></footer>`;
}
function mountAgents(){
 const c=connBy(S.conn)||CONNS[0];
 const change=(obj)=>{Object.assign(S,{cn:null,cm:null,oa:null},obj);redraw()};
 const on=(id,fn)=>{const b=$('#'+id);if(b)b.onclick=fn};
 $$('[data-conn]').forEach(b=>b.onclick=()=>change({conn:b.dataset.conn}));
 $$('[data-perm]').forEach(b=>b.onclick=()=>{defaultPermission=b.dataset.perm;redraw()});
 on('conn-new',()=>change({cn:'cc',cm:'oauth'}));on('cfg-cancel',()=>change({}));
 on('make-default',()=>{CONNS.forEach(x=>x.isDefault=x===c);redraw()});
 on('cfg-save',()=>{c.def=$('#cfg-default').value;c.effort=$('#cfg-effort')?.value||'—';if($('#local-command'))c.cmd=$('#local-command').value;redraw();toast('已保存，新会话使用新设置')});
 $$('[data-eng]').forEach(b=>b.onclick=()=>change({cn:b.dataset.eng,cm:Object.keys(ENGINES[b.dataset.eng].meth)[0]}));
 $$('[data-meth]').forEach(b=>b.onclick=()=>change({cn:S.cn,cm:b.dataset.meth}));
 $$('.cfg-detail [data-oa]').forEach(b=>b.onclick=()=>{
  S.oa=b.dataset.oa; const complete=()=>{S.oa='ok';if(!S.cn)c.st='ok';redraw()};
  if(S.oa==='ok')return complete();redraw();if(S.oa==='wait')setTimeout(()=>{if(S.oa==='wait'&&S.sec==='agent'&&S.view==='settings')complete()},1800)
 });
 on('cfg-create',e=>{
  const meth=e.currentTarget.dataset.method;
  if(meth==='provider'){const [id,model]=$('#api-ref').value.split('|');connBy(id).def=model;change({conn:id});return}
  const base=CONNS.find(x=>x.eng===S.cn&&x.meth===meth)||{name:'Antigravity',models:['由引擎决定'],def:'由引擎决定',effort:'—',acct:'个人账号'};
  const next={...base,eng:S.cn,meth,cmd:$('#new-cmd')?.value,st:'ok',id:'local-'+CONNS.length,isDefault:false,name:base.name+' '+(CONNS.filter(x=>x.eng===S.cn&&x.meth===meth).length+1)};
  CONNS.push(next);change({conn:next.id});
 });
}


const MEDIA41={text:'文本',image:'图像',video:'视频',audio:'音频'};
const METER41={uncached_input_tokens:'输入',output_tokens:'输出',cache_read_tokens:'缓存读取',output_images:'输出图片',input_images:'输入图片',video_tokens:'视频',characters:'字符',output_seconds:'时长',audio_output_tokens:'输出音频',image_output_tokens:'输出图片',cache_write_5m_tokens:'缓存写入 5 分钟',cache_write_1h_tokens:'缓存写入 1 小时',uncached_image_input_tokens:'输入图片',audio_input_tokens:'输入音频',image_cache_read_tokens:'图片缓存'};
const unit41=k=>k.endsWith('images')?'张':k==='characters'?'万字':k==='output_seconds'?'秒':'百万 tokens';
const money41=(p,v)=>(p.currency==='CNY'?'¥':'$')+v;
function price41(m){
 const p=m.price;if(!p)return '暂无目录价';
 const first=p.meters[0], prices=first.rows.map(x=>x.price);
 return (first.meter==='uncached_input_tokens'?'输入 ':'')+money41(p,Math.min(...prices))+(prices.length>1?' 起':'')+' / '+unit41(first.meter);
}
const enabled41=(k,m)=>!offModels.has(k+'/'+m.id)&&(S.vm||m.kind!=='video');
function providersSection(){
 const v=vendorsFor(S.prov), k=v.channels.includes(S.prov)?S.prov:v.channels[0], models=DIR[k], sub=byPlan(k), ready=KEYS.has(k);
 const list=VENDORS.map(o=>`<button class="cfg-option ${o===v?'on':''}" ${o===v?'disabled aria-current="true"':''} data-pv="${o.channels[0]}">${badge(o)}${pair(o.name,o.custom?'自定义':o.channels.length>1?o.channels.length+' 种方案':Array.from(new Set(DIR[o.channels[0]].map(m=>MEDIA41[m.kind]))).join(' · '))}${o!==v&&o.channels.some(c=>KEYS.has(c))?'<span class="st ok">已配置</span>':''}</button>`).join('');
 const vertex=k==='gemini-vertex';
 return cfgHeader('供应商','同一方案的模型共用一套凭证。不同方案分别配置，独立计费。')+`
 <div class="cfg-cols"><nav class="cfg-nav island"><label class="search sm">${ic('search','i-xs')}<input id="vendor-search" placeholder="查找供应商" aria-label="查找供应商"></label><div class="vendor-list scroll">${list}</div><button class="btn btn-soft" id="add-provider">${ic('plus','i-xs')}自定义供应商</button></nav>
 <section class="cfg-detail island"><header>${badge(v)}${pair(v.name,v.custom?'自定义供应商':'内置供应商')}</header>
 ${v.channels.length>1?`<div class="seg plan41">${v.channels.map(c=>`<button class="seg-btn ${k===c?'on':''}" data-channel="${c}">${PLAN(c)}${KEYS.has(c)?ic('check','i-xs'):''}</button>`).join('')}</div>`:''}
 <div class="credential41"><div class="cfg-row"><b>${vertex?'服务账号':'API 密钥'}</b><span class="faint">${v.channels.length>1?'':PLAN(k)}</span></div>
 <div class="cfg-row"><input class="input mono" autocomplete="off" type="password" id="pv-key" aria-label="方案凭证" placeholder="${ready?'••••••••••••　留空不变':vertex?'选择服务账号凭证（示意）':'示例密钥，请勿输入真实密钥'}"><button id="pv-test" class="btn btn-line btn-sm">测试连接</button><button id="pv-save" class="btn btn-primary btn-sm">保存</button></div>
 <p id="pv-res" class="cfg-note" role="status">${ready?(v.channels.length===1?'已配置':''):'配置后可使用下方模型'}${k==='gemini-vertex'?' · 服务账号暂不用于 Agent':''}</p></div>
 <div class="plan-bill"><div class="cfg-row"><b>计费方式</b><div class="seg">${['按量计费','套餐包含'].map((t,i)=>`<button class="seg-btn ${i===+sub?'on':''}" data-billing="${i}">${t}</button>`).join('')}</div></div>
 <p class="cfg-note">${sub?'套餐内调用只估算等价用量，不计入现金参考费用。':'根据模型价目和实际用量估算费用，以供应商账单为准。'}</p></div>
 <div class="models41"><div class="cfg-row"><b>模型 <small>${models.length}</small></b><span class="faint">${v.custom?'自定义':'官方目录'} · ${sub?'等价估算':'参考单价'}</span></div>
 ${models.map((m,i)=>`<div class="model41"><span class="cap41">${MEDIA41[m.kind]}</span><button data-price="${i}" data-tip="查看模型与价目" class="price41"><b>${esc(m.name)}</b><span>${price41(m)} ${ic('chev-r','i-xs')}</span></button>
 <button class="toggle41 ${enabled41(k,m)?'on':''}" aria-checked="${enabled41(k,m)}" role="switch" aria-label="启用 ${esc(m.name)}" data-enable="${i}" ${ready?'':'disabled'}></button></div>`).join('')}
 ${!S.vm&&models.some(m=>m.kind==='video')?'<p class="source-warn">尚未启用视频模型。打开视频行右侧的开关即可。 </p>':''}
 </div></section></div>`;
}
function modelDetails(m,k){
 const p=m.price;
 modal(`<div class="modal-head"><div><h3>${esc(m.name)}</h3><p class="muted">${esc(vendorsFor(k).name)} · ${PLAN(k)} · ${MEDIA41[m.kind]}</p></div><button class="btn btn-icon btn-ghost" data-x aria-label="关闭">${ic('x','i-sm')}</button></div>
 <div class="modal-body"><div class="rows">
 ${[['调用名称',m.id],['目录条目',m.entry||'未关联'],['调用端点',m.url],['计费方式',byPlan(k)?'套餐包含 · 以下仅作等价估算':'按量计费']].map(([l,d])=>`<div class="cfg-row"><span class="muted">${l}</span><b class="mono">${esc(d)}</b></div>`).join('')}</div>
 <div class="cost-list scroll">${p?p.meters.map(t=>t.rows.map(r=>`<div class="cfg-row"><span>${METER41[t.meter]||t.meter} ${Object.entries(r.when).map(([k,v])=>k==='input_video'?(v?'含视频输入':'不含视频输入'):v).join(' · ')}</span><b class="mono">${money41(p,r.price)} / ${unit41(t.meter)}</b></div>`).join('')).join(''):'暂无目录价，无法估算费用。'}</div></div>`,(m,close)=>$('[data-x]',m).onclick=close);
}
function mountProviders(){
 const k=DIR[S.prov]?S.prov:'ark', list=$('.vendor-list');
 list.scrollTop=mountProviders.y||0;
 const navigate=key=>{mountProviders.y=list.scrollTop;S.prov=key;redraw()};
 $$('[data-pv],[data-channel]').forEach(b=>b.onclick=()=>navigate(b.dataset.pv||b.dataset.channel));
 $('#vendor-search').oninput=e=>$$('[data-pv]').forEach(b=>b.hidden=!b.textContent.toLowerCase().includes(e.target.value.trim().toLowerCase()));
 $$('[data-billing]').forEach(b=>b.onclick=()=>{billing[k]=b.dataset.billing==='1';navigate(k)});
 $('#pv-test').onclick=()=>{$('#pv-res').textContent=$('#pv-key').value||KEYS.has(k)?'连接正常 · 286 ms（演示）':'请先填写凭证'};
 $('#pv-save').onclick=()=>{if(!$('#pv-key').value&&!KEYS.has(k)){$('#pv-key').focus();return}KEYS.add(k);syncApiModels(k);navigate(k);toast('已保存本方案设置 · 演示')};
 $$('[data-price]').forEach(b=>b.onclick=()=>modelDetails(DIR[k][+b.dataset.price],k));
 $$('[data-enable]').forEach(b=>b.onclick=()=>{const m=DIR[k][+b.dataset.enable],id=k+'/'+m.id;
   if(enabled41(k,m))offModels.add(id);else{offModels.delete(id);if(m.kind==='video')S.vm=true}
   if(m.kind==='video')S.vm=[...KEYS].some(key=>DIR[key].some(t=>t.kind==='video'&&!offModels.has(key+'/'+t.id)));
   syncApiModels(k);navigate(k);
 });
 $('#add-provider').onclick=()=>modal(`<div class="modal-head"><h3>添加自定义供应商</h3></div><div class="modal-body incoming">${field('供应商名称','<input class="input" id="custom-name" value="我的供应商">')}${field('服务地址','<input class="input" id="custom-url" placeholder="https://…">')}${field('调用端点',selectCfg(['OpenAI Chat Completions','OpenAI Responses','Anthropic Messages'],'','custom-route'))}${field('模型调用名称','<input class="input" id="custom-model" placeholder="输入模型 ID">')}<span class="faint">添加后，在供应商详情中配置密钥。</span></div><div class="modal-foot"><button data-x class="btn btn-ghost">取消</button><button class="btn btn-primary" id="custom-save">添加</button></div>`,(m,close)=>{
   $('[data-x]',m).onclick=close; $('#custom-save').onclick=()=>{const key='custom-'+VENDORS.length, name=$('#custom-name').value.trim(),id=$('#custom-model').value.trim(),addr=$('#custom-url').value.trim();
    if(!name||!id||!addr){toast('请填写名称、地址和模型');return}
    VENDORS.unshift({name,custom:true,addr,mono:'C',tint:'#285173',channels:[key]});DIR[key]=[{id,name:id,kind:'text',url:$('#custom-route').value}];close();list.scrollTop=0;navigate(key)};
 });
}
function syncApiModels(k){
 const v=vendorsFor(k);if(k==='gemini-vertex'||!KEYS.has(k))return;
 const models=DIR[k].filter(m=>m.kind==='text'&&enabled41(k,m)).map(m=>m.name);
 const active=CONNS.find(c=>c.channel===k);
 if(active){active.st=models.length?'ok':'none';active.models=models;if(!models.includes(active.def))active.def=models[0]||'无可用模型';return}
 if(!models.length)return;
 const url=DIR[k][0].url;
 const eng=k==='anthropic'||url==='Anthropic Messages'?'cc':k==='openai'||url==='OpenAI Responses'?'codex':'pi';
 CONNS.push({id:'api-'+k,channel:k,eng,meth:'provider',name:v.name+' · '+PLAN(k),prov:v.name+' · '+PLAN(k),st:'ok',models,def:models[0],effort:'—'});
}

