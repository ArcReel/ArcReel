/* =====================================================================
   数据：《掌声寄存处》第 1 集「暗号」· 9 分镜 · 9:16
   画面素材只有一张定稿分镜图与一张封面，其余分镜在原型里用同一底片的不同裁切来模拟不同景别。
   ===================================================================== */
const IMG = { shot: '__IMG_SHOT__', cover: '__IMG_COVER__', guard: '__IMG_GUARD__', conductor: '__IMG_CONDUCTOR__' };

/* 真实 ArcReel logo：静态版走 <use href="#arclogo">；动态版（SMIL）每处内联一份，id 前缀唯一 */
const LOGO_ANIM = `__LOGO_ANIM__`;
let logoSeq = 0;
const logoAnim = (cls = '') => `<span class="lg ${cls}">${LOGO_ANIM.replace(/__P__/g, 'la' + (++logoSeq) + '-')}</span>`;
const logoStatic = (cls = '') => `<svg class="lg ${cls}" viewBox="0 0 512 512" aria-hidden="true"><use href="#arclogo"/></svg>`;
const LOGO_LIGHT_BASE = '#0E8F9C', LOGO_LIGHT_REC = 4;
const LOGO_DARK = [
  { hex: '#4FCBD6', n: '原提亮版', note: '对白色 A 1.94:1，小尺寸下与 A 粘连' },
  { hex: '#3FBCC8', n: 'D1', note: '对白 2.27:1' },
  { hex: '#36B2BF', n: 'D2', note: '对白 2.54:1' },
  { hex: '#2EA8B5', n: 'D3 · 推荐', note: '对白 2.84:1 · 对深色岛 6.2:1，仍读作青' },
  { hex: '#279DAA', n: 'D4', note: '对白 3.24:1（过 3:1）· 对深色岛 5.5:1，略闷' }
];
const COVER_IDEA = { bg: 'linear-gradient(165deg,#2B3A4A 0%,#476077 55%,#D7A86E 100%)', fg: '#F7EBDD' };

const CHAR = {
  guard: { name: '洛安', img: IMG.guard },
  conductor: { name: '闻铎', img: IMG.conductor },
  waiter: { name: '阿岑', img: null }
};

/* st: video = 视频已生成 / image = 仅分镜图 / run = 生成中 / fail = 失败 / todo = 待生成
   stale = 画面描述在当前分镜图生成后被修改（描述已改）
   q = 已排队等待执行（排队中，可取消） */
let SHOTS = [
  { k: 's1', title: '金廊 · 散场', size: '中景', angle: '平视', move: '缓推', dur: 5, st: 'video', ver: 3, crop: null,
    chars: ['guard', 'waiter'], scene: '琥珀宫长廊', props: ['值夜配枪'],
    lines: [{ who: '画外音', t: '琥珀宫散场半小时了。' }],
    prompt: '竖幅中景。琥珀宫的夜班刚开始，水晶吊灯照亮一小段红毯。洛安站在右侧，深灰夹克敞着，黑色高领贴住下颌，配枪垂在身侧。左边的白衣侍者阿岑正要合拢金门，缝里还剩一线天光。',
    vprompt: '镜头沿红毯缓缓向前。第一声掌声响起，阿岑的手停在门上，洛安回头。' },
  { k: 's2', title: '洛安 · 辨声', size: '近景', angle: '略仰', move: '固定', dur: 4, st: 'video', ver: 2, crop: { o: '76% 36%', s: 2.7 },
    chars: ['guard'], scene: '琥珀宫长廊', props: [],
    lines: [{ who: '洛安', t: '等等。再听一遍。' }],
    prompt: '洛安侧耳，视线越过镜头。金色门板在他身后化成大片柔光，画面左边留出一小块空位，像是还有人站在那里。',
    vprompt: '保持近景。洛安屏住呼吸，眼睛慢慢转向上方。' },
  { k: 's3', title: '两短一长', size: '特写', angle: '仰拍', move: '缓摇', dur: 3, st: 'image', stale: true, ver: 1, crop: { o: '50% 6%', s: 2.2 },
    before43: '仰望吊灯。最下层的一颗水晶亮起琥珀色微光，旁边的坠子都暗着。',
    chars: [], scene: '琥珀宫长廊', props: ['水晶吊灯'],
    lines: [{ who: '画外音', t: '两短，一长。' }],
    prompt: '仰望吊灯。最下层的一颗水晶亮起冰蓝色微光，旁边的坠子都暗着。',
    vprompt: '沿着灯圈缓慢摇镜。那颗水晶随掌声闪两下，第三下亮了很久。' },
  { k: 's4', title: '阿岑 · 留门', size: '中近景', angle: '平视', move: '跟拍', dur: 4, st: 'image', ver: 1, crop: { o: '26% 62%', s: 1.9 },
    chars: ['waiter'], scene: '琥珀宫长廊', props: [],
    lines: [{ who: '阿岑', t: '有人寄了掌声给你。' }],
    prompt: '阿岑背向镜头，白色制服的袖口映着金门的反光。两扇门只隔一掌宽，门缝正好落在画面中线。',
    vprompt: '贴着阿岑的肩膀跟进。他把门往回让了一点，压低声音说话。' },
  { k: 's5', title: '空席前的指挥', size: '全景', angle: '平视', move: '缓推', dur: 5, st: 'run', progress: 62, ver: 0, demo: { img: 'cover', o: '72% 40%', s: 1.15 },
    chars: ['conductor'], scene: '宴会大厅', props: [],
    lines: [],
    prompt: '宴会大厅空无一客。黑西装的指挥家闻铎正对成排的空椅谢幕。他脚边散落着金色纸屑，座席间留着一道窄窄的灯光。',
    vprompt: '越过最后一排椅背，缓慢推向闻铎。他鞠躬，等掌声落尽才直起身。' },
  { k: 's6', title: '闻铎 · 停拍', size: '中景', angle: '平视', move: '固定', dur: 5, st: 'fail', ver: 0, demo: { img: 'conductor', o: '50% 30%', s: 1.0 },
    fail: '画面审核未通过，节目单上的乐团徽记缺少授权。未扣费。',
    chars: ['conductor', 'guard'], scene: '宴会大厅', props: [],
    lines: [{ who: '闻铎', t: '听出来了？你妹妹的掌声。' }],
    prompt: '闻铎穿着黑色西装，举手示意休止。洛安的肩膀挡住左下角，前排椅背挂着印有乐团徽记的节目单。',
    vprompt: '闻铎收住最后一拍，轻轻偏过头，等洛安开口。' },
  { k: 's7', q: true, title: '空椅两侧', size: '全景', angle: '侧拍', move: '固定', dur: 6, st: 'todo', ver: 0, demo: { img: 'cover', o: '20% 50%', s: 1.0 },
    chars: ['guard', 'conductor'], scene: '宴会大厅', props: [],
    lines: [{ who: '洛安', t: '她失踪一年了。' }, { who: '闻铎', t: '她把掌声寄在明晚的谢幕里，叫我赶在天黑以前送来给你。' }],
    prompt: '侧面全景，洛安和闻铎中间空着一把小椅子。灯光只照到椅面，两个人的影子在那里叠到一起。',
    vprompt: '两人隔着椅子说话。洛安俯身看向椅面，闻铎的影子先退开。' },
  { k: 's8', q: true, title: '明天的取声券', size: '特写', angle: '俯拍', move: '固定', dur: 4, st: 'todo', ver: 0, demo: { img: 'shot', o: '70% 84%', s: 2.6 },
    chars: ['conductor'], scene: '宴会大厅', props: ['取声券'],
    lines: [{ who: '画外音', t: '取声券上，日期是明天。' }],
    prompt: '俯拍椅面。闻铎摊开一张取声券，银色日期戳下露出签名的末笔。',
    vprompt: '纸角慢慢放平，闻铎松开手，银字闪了一下。' },
  { k: 's9', q: true, title: '签收人', size: '中景', angle: '平视', move: '后拉', dur: 5, st: 'todo', ver: 0, demo: { img: 'shot', o: '55% 45%', s: 1.35 },
    chars: ['guard'], scene: '琥珀宫长廊', props: ['取声券'],
    lines: [{ who: '洛安', t: '这张券……我已经签过了？' }],
    prompt: '洛安退回金门外，手中纸券白得发亮。镜面门框里映出他的侧脸，头顶的水晶重新暗下去。',
    vprompt: '镜头沿走廊后退。洛安用拇指描了一遍自己的签名，门里又响了两声。' }
];

const EPISODES = [
  { n: 1, t: '暗号', st: 'run', meta: '9 分镜 · 41s · 制作中' },
  { n: 2, t: '取声窗', st: 'ok', meta: '11 分镜 · 脚本就绪' },
  { n: 3, t: '空椅排练', st: 'idle', meta: '脚本草稿 · 待确认分镜' },
  { n: 4, t: '哑场', st: 'none', meta: '待写草稿' },
  { n: 5, t: '蓝色袖口', st: 'none', meta: '待写草稿' },
  { n: 6, t: '还你一拍', st: 'none', meta: '待写草稿' }
];

const SOURCE = [
  '琥珀宫散场半小时了。夜巡员洛安踏上红毯，正赶上侍者阿岑关最后一道门。头顶忽然响起掌声。',
  '“等等。再听一遍。”洛安抬头。吊灯上有一颗水晶在眨眼。两短，一长。小时候，妹妹总这样隔着墙叫他。',
  '“有人寄了掌声给你。”阿岑给他留了道门缝。宴会大厅里，指挥家闻铎穿着一身黑，正给一排排空椅子鞠躬。',
  '闻铎抬手，满厅静了。“听出来了？你妹妹的掌声。”洛安扶住身边最小的那把椅子。“她失踪一年了。”',
  '“她把掌声寄在明晚的谢幕里，叫我赶在天黑以前送来给你。”闻铎在椅面摊开一张取声券。银戳上印的是明天的日期。',
  '洛安捏着券，退回走廊。签收人一栏已经填好了。他认得那个歪歪扭扭的安字，末笔总要拖到格子外头去。'
];

const ASSETS = {
  character: [
    { k: 'guard', name: '洛安', role: '主角 · 琥珀宫夜巡员', img: IMG.guard, st: 'locked', eps: 'E1–E6', uses: 31, voice: '沉稳男声 · 低频', ver: 4,
      desc: '短发，深灰夹克内搭黑色高领，穿一双旧皮靴。听人说话时习惯把左耳略微偏过去。', derivs: [{ n: '旧演出服', st: 'todo' }, { n: '蓝色袖口（第 5 集）', st: 'todo' }] },
    { k: 'conductor', name: '闻铎', role: '琥珀宫指挥家', img: IMG.conductor, st: 'locked', eps: 'E1–E3, E6', uses: 14, voice: '温和男声 · 中频', ver: 2,
      desc: '头发向后梳起，黑西装配同色衬衣。即使在交谈中，右手也不自觉地打着拍子。', derivs: [] },
    { k: 'waiter', name: '阿岑', role: '配角 · 宫廷侍者', img: null, st: 'todo', eps: 'E1', uses: 2, voice: '—', ver: 0,
      desc: '白色立领制服，短鬓。守着通往寄存处的门，知道哪颗水晶装着谁的掌声。', derivs: [] }
  ],
  scene: [
    { k: 'hall', name: '琥珀宫长廊', role: '宫内 · 黄昏', img: IMG.cover, o: '50% 50%', s: 1, st: 'locked', eps: 'E1, E6', uses: 6, ver: 2, desc: '红毯尽头是两扇雕花金门。吊灯的水晶能替人保管声音，每一颗只存一段。' },
    { k: 'banquet', name: '宴会大厅', role: '宫内 · 散场后', img: null, st: 'run', progress: 40, eps: 'E1, E3', uses: 5, ver: 0, desc: '空椅正对小舞台，镶金的墙上嵌着一排排寄存格。' },
    { k: 'booth', name: '取声窗口', role: '侧厅 · 清晨', img: null, st: 'todo', inEp: false, eps: 'E2, E4', uses: 7, ver: 0, desc: '一块毛玻璃，一只盛着空白纸券的瓷碟。' }
  ],
  prop: [
    { k: 'uniform', name: '值夜配枪', role: '洛安 · 值夜装束', img: IMG.shot, o: '64% 86%', s: 3.4, st: 'locked', eps: 'E1–E6', uses: 9, ver: 1, desc: '随深色值夜服出镜，作为身份标志。' },
    { k: 'chand', name: '水晶吊灯', role: '琥珀宫长廊陈设', img: IMG.shot, o: '50% 6%', s: 2.2, st: 'locked', eps: 'E1', uses: 2, ver: 1, desc: '三层垂坠的水晶环，存有声音的坠子会随节拍发光。' },
    { k: 'voucher', name: '取声券', role: '关键道具', img: null, st: 'todo', eps: 'E1, E2', uses: 3, ver: 0, desc: '象牙白纸券，边缘一排小齿孔，银戳下有洛安的签名。' }
  ]
};

const PROJECTS = [
  { t: '掌声寄存处', g: '奇幻 · 剧情演绎', st: 'active', ratio: '9:16', ep: '第 1 集 / 共 6 集', shots: 9, p: 44, up: '12 分钟前', cover: IMG.cover, next: '3 个分镜待出图 · 1 个失败', goal: 'previs', run: true },
  { t: '雾港来信', g: '悬疑 · 广告/短片', st: 'active', ratio: '16:9', ep: '单集', shots: 28, p: 71, up: '昨天 21:40', art: { bg: 'linear-gradient(180deg,#A9BAC3 0%,#7E95A2 48%,#3F5563 100%)', fg: '#F3F6F8', sub: 'LETTERS FROM THE FOG' }, next: '剪辑中', goal: 'film' },
  { t: '第七夜班', g: '都市 · 剧情演绎', st: 'active', ratio: '9:16', ep: '第 3 集 / 共 12 集', shots: 64, p: 23, up: '2 天前', art: { bg: 'linear-gradient(165deg,#1C2029 0%,#2B2F3A 45%,#8C5A2B 82%,#D29A4E 100%)', fg: '#F6E6CF', sub: 'THE SEVENTH NIGHT SHIFT' }, next: '2 个失败', warn: true, goal: 'film' },
  { t: '盐湖之下', g: '纪实 · 旁白/解说', st: 'done', ratio: '16:9', ep: '单集', shots: 16, p: 100, up: '11 月 28 日', art: { bg: 'linear-gradient(180deg,#F1F4F6 0%,#E3E9EE 52%,#9DB2C1 53%,#C9D5DD 100%)', fg: '#2C3E4C', sub: 'BENEATH THE SALT LAKE' }, next: '已导出成片', goal: 'film' },
  { t: '纸鹤快递', g: '奇幻 · 旁白/解说', st: 'draft', ratio: '1:1', ep: '脚本草稿', shots: 0, p: 6, up: '11 月 20 日', art: { bg: 'linear-gradient(150deg,#EFE6D6 0%,#E6D7BE 60%,#D9C4A2 100%)', fg: '#A63D2A', sub: 'PAPER CRANE EXPRESS' }, next: '脚本草稿', goal: 'stills' },
  { t: '零点以后的列车', g: '爱情 · 剧情演绎', st: 'draft', ratio: '9:16', ep: '待导入', shots: 0, p: 0, up: '11 月 12 日', art: { bg: 'linear-gradient(170deg,#141B27 0%,#1E2A3D 55%,#2C4766 100%)', fg: '#DCE7F3', sub: 'TRAINS AFTER MIDNIGHT' }, next: '待导入原文', goal: 'previs' },
  { t: '北纬三十度', g: '纪实 · 广告/短片', st: 'done', ratio: '16:9', ep: '单集', shots: 12, p: 100, up: '10 月 30 日', art: { bg: 'linear-gradient(175deg,#2F3B2B 0%,#4F6142 50%,#C9B98C 100%)', fg: '#F3EEDC', sub: '30° NORTH' }, next: '已导出分镜表', goal: 'stills' }
];


const ENGINES = {
  cc: { n: 'Claude Code', d: 'Anthropic 官方 CLI', mono: 'CC', tint: '#C96B4A', meth: { oauth: 'Claude 订阅（Pro / Max）', provider: 'Anthropic 协议的供应商模型' }, no: { acp: 'Claude Code 不经 ACP 接入' } },
  codex: { n: 'Codex', d: 'OpenAI 官方 CLI', mono: 'CX', tint: '#3C3F46', meth: { oauth: 'ChatGPT 订阅（Plus / Pro）', provider: 'OpenAI Responses 协议的供应商模型' }, no: { acp: 'Codex 不经 ACP 接入' } },
  pi: { n: 'Pi', d: '开源通用引擎', mono: 'Pi', tint: '#5B6CD9', meth: { provider: 'Chat Completions / Gemini 协议的供应商模型' }, no: { oauth: 'Pi 没有官方订阅登录', acp: 'Pi 不经 ACP 接入' } },
  acp: { n: 'ACP', d: '共享 ACP 驱动 · Antigravity 与自定义命令', mono: 'AC', tint: '#2E8B57', meth: { oauth: 'Antigravity 订阅登录', acp: '本地 ACP 命令' }, no: { provider: 'API 模型请用对应协议的引擎' } }
};
const METHODS = { oauth: { t: 'OAuth 订阅登录', d: '用你已有的订阅账号登录，不另外计 API 费用', ic: 'user' }, provider: { t: '供应商 API 模型', d: '使用「供应商」里已配置的模型', ic: 'plug' }, acp: { t: '本地 ACP 命令', d: '在这台机器上启动一个支持 ACP 的命令', ic: 'cpu' } };
/* st: ok 已登录/可用 · expired 登录失效 · none 未登录 */
const CONNS = [
  { id: 'cc-sub', eng: 'cc', meth: 'oauth', name: 'Claude 订阅', acct: '个人账号 · Max', st: 'ok', models: ['Claude Opus 5.5', 'Claude Sonnet 5.5'], def: 'Claude Sonnet 5.5', effort: '中', isDefault: true },
  { id: 'cx-sub', eng: 'codex', meth: 'oauth', name: 'ChatGPT 订阅', acct: '个人账号 · Plus', st: 'expired', models: ['GPT-5.2', 'GPT-5.2 mini'], def: 'GPT-5.2', effort: '中' },
  { id: 'cc-api', eng: 'cc', meth: 'provider', name: 'Anthropic API', channel:'anthropic', prov: 'Anthropic · 内置供应商', st: 'ok', models: ['Claude Sonnet 5.5', 'Claude Haiku 5.5'], def: 'Claude Sonnet 5.5', effort: '中' },
  { id: 'pi-ds', eng: 'pi', meth: 'provider', name:'DeepSeek', channel:'deepseek', prov:'DeepSeek · 标准 API', st: 'ok', models: ['DeepSeek Flash'], def: 'DeepSeek Flash', effort: '—' },
  { id: 'acp-local', eng: 'acp', meth: 'acp', name: '本地 ACP', cmd: 'storyteller-agent --acp', st: 'ok', models: ['由命令决定'], def: '由命令决定', effort: '—' }
];
const connBy = id => CONNS.find(c => c.id === id);
const connLabel = c => `${ENGINES[c.eng].n} · ${c.name}`;

const COST = { image: 0.20, video: 1.80, asset: 0.20 };
