/* =====================================================================
   启动 + 演示态（demo=…）：评审与截图矩阵直接用链接还原到某个瞬间
   ===================================================================== */
function applyDemo() {
  const d = S.demo; if (!d) return;
  if (d === 'outline' || d === 'asked') {
    AG.qa.step = 3; AG.qa.ans = ['竖屏短剧观众', '温情治愈', '3 集'];
    const s = SESSIONS.idea; s.todo[0][1] = 'done';
    s.items.push({ t: 'text', html: `收到：${AG.qa.ans.join(' · ')}。我先写故事设定和人物，<button class="link" data-story="draft">查看故事稿</button>` });
    if (d === 'outline') { IDEA.stream = 3; s.todo[1][1] = 'done'; s.todo[2][1] = 'run'; s.todoDone = '2/4'; s.status = 'waiting'; s.items.push({ t: 'text', html: '大纲写好了。<button class="link" data-story="outline">查看分集大纲</button> 确认后我再写第 1 集正文。' }); }
    else { IDEA.stream = 1; s.todo[1][1] = 'run'; s.todoDone = '1/4'; s.status = 'running'; }
  }
  if (d === 'install') { SESSIONS.setup.setup = 'install'; AG.inst = 62; }
  if (d === 'open') { AG.open.todo = true; AG.open['已检查 4 项run'] = true; AG.open.subrun = true; AG.open.r8 = true; }
  if (d === 'fb') { AG.fb = 'a6'; }
  if (d === 'toast') { const s5 = SHOTS.find(x => x.k === 's5'); s5.st = 'image'; s5.ver = 1; delete s5.progress; }
  if (d === 'stop') { const s = SESSIONS.run; s.status = 'interrupted'; s.items.push({ t: 'text', html: '<span class="faint">已停止，这一轮的回复没有完成。已提交的生成任务照常执行。</span>' }); s.todoDone = null; }
}
function applyDemoAfter() {
  const d = S.demo; if (!d) return;
  const later = fn => setTimeout(fn, 350);
  if (d === 'toast') later(() => toast('E1S05 分镜图已生成 · v1', { label: '查看 E1S05', fn: () => locateTarget('s5') }, 600000));
  if (d === 'toast-clip') later(() => toast('E1S02 视频已生成，已替换时间线里的预演', { label: '在时间线查看', fn: () => locateTarget('s2', 'c2') }, 600000));
  if (d === 'locate') later(() => locateTarget(S.stage === 'edit' ? 's2' : 's5', S.stage === 'edit' ? 'c2' : null));
  if (d === 'facts') later(() => factsPop($('#next-btn')));
  if (d === 'model') later(() => modelMenu($('#cfg-model'), curSession()));
  if (d === 'user') later(() => userMenu($('#sd-user') || $('#g-user')));
  if (d === 'gagent') later(() => $('#g-agent')?.click());
  if (d === 'pick') later(() => { S.grid=true; S.pick = true; S.picked = SHOTS.filter(s => !hasImg(s) || s.stale).map(s => s.k).join(','); writeHash(); renderMain(false); });
  if (d === 'morph') later(() => { S.agent = false; applyPlan(planLayout({ agent: false })); renderAgentCol(); renderSide(); morphAgent(true, { pauseAt: S.mt ?? .4 }); });
  if (d === 'morph-close') later(() => { morphAgent(false, { pauseAt: S.mt ?? .4 }); });
  if (d === 'perm') later(() => permMenu($('#cfg-perm'), SESSIONS[S.ses]));
  if (d === 'export') later(() => exportModal());
  if (d === 'batch') later(() => batchDialog(SHOTS.filter(s=>s.stale&&hasImg(s)),'image',true));
  if (d === 'pe') later(() => { seek(startOf('c3') + .5); togglePE(true); });
  if (d === 'buf') later(() => { ED.buf.delete('c2'); seek(startOf('c2') + .3); ED.loading = 'c2'; renderPlayer(true); });
  if (d === 'apmore') later(() => $('[data-apmore]')?.click());
}
/* 评审开关 n=32：把第 1 集补到 n 个镜头，看胶片条滚动、当前镜居中和网格 */
const PAD_TITLES = '券背的齿孔 左耳贴门 无声的短拍 影子先动 防尘罩 蓝光落在袖口 阿岑摇头 门环回响 半枚票根 回廊尽头 空座号牌 旧戏单的徽记 翻过戏单 留白的曲目 观众席亮灯 第七排空位 扶手下的纸条 歪斜的安字 洛安屏息 掌心的光 长灯渐暗 余响未散 再来一拍'.split(' ');
function padShots(n) {
  if (S.ep!==1||!n || n <= SHOTS.length) return;
  const crops = [['shot', '30% 30%', 1.8], ['cover', '60% 40%', 1.3], ['shot', '62% 55%', 2.2], ['cover', '25% 70%', 1.6], ['shot', '48% 22%', 1.5]];
  const sizes = ['中景', '近景', '全景', '特写', '中近景'];
  for (let i = SHOTS.length; i < n; i++) {
    const j = i - 9, cr = crops[j % crops.length];
    const st = j < 8 ? 'image' : j === 11 ? 'fail' : 'todo';
    SHOTS.push({ k: 'p' + i, title: PAD_TITLES[j % PAD_TITLES.length], size: sizes[j % 5], angle: '平视', move: '固定', dur: [3, 4, 5, 4, 6][j % 5], st, ver: st === 'image' ? 1 : 0,
      stale: j === 5, fail: st === 'fail' ? '供应商审核未通过：画面里出现了可识别的品牌标志' : null,
      demo: { img: cr[0], o: cr[1], s: cr[2] }, chars: j===6?['waiter']:['guard'], scene: j>=10&&j<=16?'宴会大厅':'琥珀宫长廊', props: j===0||j===17?['取声券']:[], lines: [],
      prompt: '竖幅，'+PAD_TITLES[j % PAD_TITLES.length]+'。'+(j===6?'阿岑轻轻摇头，手还扶着金门。':j===11?'椅背上露出一枚旧乐团徽记。':'洛安循着妹妹的节拍，寻找声音的去向。'), vprompt: j===6?'白色袖口掠过门缝。':'镜头跟随掌声的节拍轻移。' });
  }
}
function boot() {
  numberShots(); // 从其他集深链进入时，主会话仍引用首集的固定镜号。
  readHash();
  padShots(S.n); numberShots();
  if(S.n&&S.ep===1)ED=episodes43[1].timeline=initTimeline();
  S.shot = resolveShotParam(S.shot);
  if (S.proj === 'idea') S.stage = 'script';
  applyDemo();
  applyTheme();
  renderSide(); renderMain(false); renderTokens();
  applyDemoAfter();
  addEventListener('hashchange', () => { readHash(); padShots(S.n); numberShots(); S.shot = resolveShotParam(S.shot); applyTheme(); renderSide(); renderMain(false); renderTokens(); });
  document.fonts?.ready.then(() => { syncSegs(); layout(); fitEpisodeList(); });
}
/* 供截图脚本读取布局方案与状态（只读） */
window.__v7 = { get shotId(){return idOf(S.shot)}, get anchor(){return MORPH.anchor}, get timeline(){return ED.clips.map(c=>c.k)},get clips(){return ED.clips}, get plan() { return LAYOUT.plan; }, get S() { return S; }, get order() { return SHOTS.map(s => s.k); } };
boot();
