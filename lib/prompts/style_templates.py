"""内置画风按界面展示顺序排列。"""

_STYLES = {
    "live_cinematic_ancient": "精品古装真人短剧风格，专业打光，高质量电视剧质感",
    "live_zhang_yimou": "参考张艺谋电影风格，极致用色，强烈构图，仪式感叙事",
    "live_ancient_xianxia": "精品古装仙侠真人电视剧《临江仙》风格，美白滤镜，细腻真实的皮肤质感，精致打光，极致高清画质",
    "live_premium_drama": "真人电视剧风格，精品短剧画风，大师级构图",
    "live_cinema": "参考院线电影，真人电影风格，达芬奇专业调色，大师级构图，电影色调",
    "live_spartan": "斯巴达勇士风格，角斗士风格，古装史诗风格，史诗级大片质感，戏剧性的光线，浓重的明暗对比",
    "live_bladerunner": "银翼杀手2049风格，极简野蛮主义赛博朋克，只用一种颜色来统治画面，粗野主义巨物建筑，气象级的环境粒子，留白",
    "live_got": "参考《权力的游戏》电视剧画风，冷色史诗写实，中世纪权谋氛围，粗粝真实质感，低饱和电影调色",
    "live_breaking_bad": "参考绝命毒师电视剧画风，犯罪题材美学，南美风格滤镜，真实质感滤镜",
    "live_kdrama": "韩剧偶像剧风格，干净高级的商业影像，柔光美颜，偶像剧式浪漫氛围",
    "live_kurosawa": "黑泽明风格，高对比黑白质感，强烈自然元素（风雨尘），动态构图，戏剧化光影，人性史诗感",
    "live_nolan": "诺兰风格，IMAX大画幅质感，冷蓝灰色调，极其锐利的画面，深沉严肃的氛围，精密的光线控制",
    "live_tarantino": "昆汀风格，高对比度，暴力美学，大胆的构图",
    "live_lynch": "大卫林奇风格，在看似平淡无奇的日常表象下，隐藏着极度诡异、荒诞、令人毛骨悚然的超现实梦魇",
    "live_anderson": "韦斯安德森风格，糖果色马卡龙配色",
    "live_wong": "王家卫风格，慵懒暧昧的氛围，颗粒感胶片，东方都市孤独美学",
    "live_shaw": "参考港式武侠电视剧风格，邵氏电影风格，电影感",
    "live_cyberpunk": "参考真人赛博朋克电影，电影质感，极致高清画质",
    "anim_3d_cg": "3D、游戏CG，影视级、虚幻引擎渲染",
    "anim_cn_3d": "国风3D、影视级、虚幻引擎渲染",
    "anim_kyoto": "商业动画画风，柔和光影效果，轻柔的赛璐珞上色，柔和的漫射光线，清晰干净的细轮廓线条，参考京都动画作品，参考石立太一动画作品，2d动画",
    "anim_arcane": "油画三渲二画风：参考《双城之战》(Fortiche / Arcane Style)画风",
    "anim_us_3d": "美式3D动画电影风格、影视级、虚幻引擎渲染",
    "anim_ink_wushan": "硬核传统2D水墨，视觉特点：保留生猛的毛笔枯笔笔触，张力拉满。参考《雾山五行》风格",
    "anim_ink_papercut": "硬核传统2D水墨/剪纸，视觉特点：保留生猛的毛笔枯笔笔触，色彩借鉴中国传统重彩，战斗动作如中国武术般行云流水，张力拉满。参考《雾山五行》风格",
    "anim_felt": "羊毛毡风格，定格动画，真实光影，极致细节，氛围感，故事感，大师级构图",
    "anim_clay": "黏土动画风格，定格动画，真实光影，大师级构图",
    "anim_jp_horror": "低饱和度色调，日式惊悚动画美学",
    "anim_kr_webtoon": "韩国网络漫画风格，半写实动漫风格，简洁柔和的线条画工，流畅的渐变阴影处理，肌肤呈现光泽感，采用柔色调色彩方案，营造浪漫光影效果，采用特写构图手法，营造浓郁的情感氛围，角色细节刻画精细",
    "anim_zzz": "次世代高精三渲二 (Next-Gen Cel-Shading 3D) Zenless Zone Zero style，极致干净的赛璐璐线条，结合3D的平滑运镜。面部阴影经过极其严格的法线调整，保证任何角度都唯美",
    "anim_ghibli": "参考吉卜力动画电影风格，宫崎骏动画风格",
    "anim_demon_slayer": "参考《鬼灭之刃》与 Ufotable（飞碟社）画风，粗描边",
    "anim_cyberpunk": "参考动画赛博朋克电影，电影质感，极致高清画质",
    "anim_bloodborne": "参考血源诅咒画风，克苏鲁风格、哥特、写实阴暗、阴冷雾气、低饱和冷色调、虚幻引擎渲染",
    "anim_itojunji": "惊悚诡异风、线条锐利，参考伊藤润二动画，数字漫画笔触、轻微颗粒感、哑光质感，惊悚压抑、悬疑感",
    "anim_90s_retro": "参考渡边信一郎作品风格，参考神山健治作品，90年代日本复古动漫风格，上世纪九十年代日漫风格的动漫，层次感，线条清晰，迷人氛围",
}
_CATEGORIES = ("live", "anim")


def list_template_ids() -> list[str]:
    return list(_STYLES)


def resolve_template_prompt(template_id: str) -> str:
    return _STYLES[template_id]


def is_known_template(template_id: str) -> bool:
    return template_id in _STYLES


def list_templates_by_category() -> dict[str, list[dict]]:
    """按 category 分组，返回列表保持定义顺序。
    每项形如 {'id': 'live_xxx', 'prompt': '...'}。"""
    grouped: dict[str, list[dict]] = {category: [] for category in _CATEGORIES}
    for template_id in list_template_ids():
        category = template_id.split("_", 1)[0]
        grouped[category].append({"id": template_id, "prompt": resolve_template_prompt(template_id)})
    return grouped
