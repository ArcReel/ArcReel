"""项目级资产类型规格（character / scene / prop / product）的单一事实源。

``AssetSpec`` 描述每类资产的 bucket、sheet 字段、子目录、显示标签、引用字段与扩展字段，
供 ProjectManager 统一资产 API、名称空间校验和 server/routers/_asset_router_factory 共享。
兼容常量 ASSET_TYPES / BUCKET_KEY / SHEET_KEY 均从 ASSET_SPECS 派生。

面向用户的显示名不落在 spec 里：``localize_asset_type`` 以注入的 translate 把类型标识
映射到 ``lib/i18n`` 的 ``asset_type_*`` key，本模块因而不反向依赖 i18n。
"""

import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AssetSpec:
    """单一资产类型的所有结构性属性。

    ``extra_string_fields`` 是 schema 维度——validator 据此校验「这些字段若存在须为
    string」、`_build_asset_entry` 据此初始化默认空串、REST PATCH 据此扩展可更新字段集；
    ``extra_list_fields`` 是 schema 维度的列表变体——字段若存在须为「字符串列表」，
    `_build_asset_entry` 初始化默认空列表，REST PATCH 同样据此扩展；
    ``agent_editable_extra_fields`` 是权限维度——Agent 写入路径的字段白名单
    （:attr:`agent_writable_fields`）由它构造，**不复用 schema 维度**。两者解耦的原因：``reference_image`` /
    ``reference_images`` 是用户上传或系统生成的文件路径，是 schema 维度字段但不是
    ``agent_editable_extra_fields``（agent 不该覆写用户上传的路径，更新走专用 API，
    与 sheet_field 同性质）。

    ``original_image_fields`` 列出该类型登记用户原图的字段（单值或列表均可）。参考生视频
    执行期按「有资产图用资产图，否则用全部原图」展开参考图，该顺序即字段声明顺序；未登记
    原图字段的类型（场景 / 道具）没有资产图时就不产生参考图候选。

    ``in_global_library`` 控制该类型是否进入跨项目全局资产库（assets 表）：库的
    单图列模型只兼容「一资产一图」的类型，多图列表型资产（product）暂不进入。

    ``supports_derivatives`` 是可选能力维度：开启后该类型的每个条目在 ``DERIVATIVES_FIELD``
    下持有一张衍生表（衍生名 → ``{description, <sheet_field>}``），衍生共享本体的名字与
    身份，只在所属条目内唯一，引用写作 ``本体名/衍生名``。机制按资产类型通用建模，当前
    character 和 scene 开启（见 ADR 0006）；未开启的类型条目里不出现该字段。

    ``label_zh`` 服务 logger 与 agent 侧字符串（两者按 i18n 规范豁免翻译）；
    面向用户的资产类型显示名走 ``lib/i18n`` 的 ``asset_type_*`` key，不复用此字段。
    """

    asset_type: str
    bucket_key: str
    sheet_field: str
    subdir: str
    label_zh: str
    namespace_priority: int
    reference_list_fields: tuple[str, ...]
    original_image_fields: tuple[str, ...] = ()
    extra_string_fields: tuple[str, ...] = ()
    extra_list_fields: tuple[str, ...] = ()
    agent_editable_extra_fields: tuple[str, ...] = ()
    in_global_library: bool = True
    supports_derivatives: bool = False
    primary_canvas_ratio: str = "16:9"
    view_slots: tuple[str, ...] = ()

    @property
    def agent_writable_fields(self) -> frozenset[str]:
        """Agent 写入路径（`upsert_assets` 与资产抽取的原子提交）的字段白名单。

        `description` 是所有类型共有的基底（可为空，只在生成资产图时必需），
        `agent_editable_extra_fields` 是各类型的字符串扩展，开启衍生能力的类型另收嵌套的
        ``DERIVATIVES_FIELD``（它不是字符串字段，故不列进那个 tuple）。两条 Agent 入口取同一份，
        新增可写字段只改这里。
        """
        fields = {"description", *self.agent_editable_extra_fields}
        if self.supports_derivatives:
            fields.add(DERIVATIVES_FIELD)
        return frozenset(fields)


ALIASES_FIELD = "aliases"
ASSET_NAME_MAX_LENGTH = 255

ASSET_SPECS: dict[str, AssetSpec] = {
    "character": AssetSpec(
        asset_type="character",
        bucket_key="characters",
        sheet_field="character_sheet",
        subdir="characters",
        label_zh="角色",
        namespace_priority=0,
        reference_list_fields=("characters_in_segment", "characters_in_scene", "characters_in_shot"),
        original_image_fields=("reference_image",),
        extra_string_fields=("voice_style", "reference_image", "reference_audio", "voice_notice_dismissed_at"),
        extra_list_fields=(ALIASES_FIELD,),
        agent_editable_extra_fields=("voice_style", ALIASES_FIELD),
        supports_derivatives=True,
        primary_canvas_ratio="3:4",
        view_slots=("closeup", "side", "back"),
    ),
    "scene": AssetSpec(
        asset_type="scene",
        bucket_key="scenes",
        sheet_field="scene_sheet",
        subdir="scenes",
        label_zh="场景",
        namespace_priority=1,
        reference_list_fields=("scenes",),
        extra_string_fields=(),
        extra_list_fields=(ALIASES_FIELD,),
        agent_editable_extra_fields=(ALIASES_FIELD,),
        supports_derivatives=True,
    ),
    "prop": AssetSpec(
        asset_type="prop",
        bucket_key="props",
        sheet_field="prop_sheet",
        subdir="props",
        label_zh="道具",
        namespace_priority=2,
        reference_list_fields=("props",),
        extra_string_fields=(),
        extra_list_fields=(ALIASES_FIELD,),
        agent_editable_extra_fields=(ALIASES_FIELD,),
    ),
    "product": AssetSpec(
        asset_type="product",
        bucket_key="products",
        sheet_field="product_sheet",
        subdir="products",
        label_zh="商品",
        namespace_priority=3,
        reference_list_fields=("products_in_shot",),
        original_image_fields=("reference_images",),
        extra_string_fields=("brand",),
        extra_list_fields=("reference_images", "selling_points"),
        agent_editable_extra_fields=("selling_points",),
        in_global_library=False,
    ),
}


ASSET_TYPES: frozenset[str] = frozenset(ASSET_SPECS.keys())
DERIVATIVE_ASSET_TYPES: frozenset[str] = frozenset(t for t, spec in ASSET_SPECS.items() if spec.supports_derivatives)

BUCKET_KEY: dict[str, str] = {t: s.bucket_key for t, s in ASSET_SPECS.items()}

_BUCKET_TO_ASSET_TYPE: dict[str, str] = {s.bucket_key: t for t, s in ASSET_SPECS.items()}


def resolve_asset_type(table: str) -> str:
    """bucket_key → 资产类型；未知表名抛 ValueError（message 列出合法取值）。"""
    asset_type = _BUCKET_TO_ASSET_TYPE.get(table)
    if asset_type is None:
        raise ValueError(f"未知资产表: {table!r}，须是 {sorted(_BUCKET_TO_ASSET_TYPE)} 之一")
    return asset_type


SHEET_KEY: dict[str, str] = {t: s.sheet_field for t, s in ASSET_SPECS.items()}

GLOBAL_LIBRARY_ASSET_TYPES: frozenset[str] = frozenset(t for t, s in ASSET_SPECS.items() if s.in_global_library)

DERIVATIVES_FIELD = "derivatives"


@dataclass(frozen=True)
class ProjectAssetNameMatch:
    """项目共享资产名称空间中的一个已有条目。"""

    asset_type: str
    bucket_key: str
    name: str

    def is_entry(self, asset_type: str, name: str) -> bool:
        """命中的是否就是 *asset_type* 表里的 *name* 本身（判等键相同），而非与它只差大小写的另一个资产。"""
        return self.asset_type == asset_type and asset_name_comparison_key(self.name) == asset_name_comparison_key(name)


class ProjectAssetNameConflictError(ValueError):
    """项目内的资产名与另一资产冲突。"""

    def __init__(self, name: str, existing: ProjectAssetNameMatch, requested_asset_type: str | None = None):
        self.name = name
        self.existing = existing
        self.requested_asset_type = requested_asset_type
        requested = (
            f"新增/改名后的{ASSET_SPECS[requested_asset_type].label_zh}"
            if requested_asset_type in ASSET_SPECS
            else "待写入资产"
        )
        super().__init__(
            f"{requested}名称 {name!r} 与项目内已有{ASSET_SPECS[existing.asset_type].label_zh} "
            f"{existing.name!r} 冲突（按 strip + Unicode NFC、不区分大小写判定）"
        )


ILLEGAL_ASSET_NAME_CHARS: tuple[str, ...] = ("/", "\\", "\0", ":", "*", "?", '"', "<", ">", "|", "]")

WINDOWS_RESERVED_BASENAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)


def localize_asset_type(value: str, translate: Callable[..., str]) -> str:
    """把资产类型内部标识（如 ``"product"``）替换为当前语言显示名。

    未登记的类型值（不在 ``ASSET_SPECS`` 中）原样透传，不做语义映射。
    """
    if value not in ASSET_SPECS:
        return value
    return translate(f"asset_type_{value}")


def normalize_asset_name(name: str) -> str:
    """把资产名归一到比对坐标系（Unicode NFC）——资产名判等/判成员的坐标系定义点。

    同一个名字有两种等价编码：NFC（合成形式，网页表单与 project.json 登记侧的主形态）与
    NFD（分解形式，macOS 文件名系统与部分输入法产出）。两者屏幕显示完全相同、字节不同，
    ``==`` 与 ``in`` 判不相等；组合附加符高发的语种（如产品三语中的 vi）尤其容易同时出现
    两种形式。逐字比对因此必须先落到同一形式，否则用户对着两个肉眼一致的名字无从排查。

    约束：资产名判等和成员测试前必须归一化。文本名称调用本函数，资产表 key 调用
    :func:`normalize_asset_bucket`。归一放在读取与解析的入口、不逐个比对点补；不得直接比较
    未归一化的名称。

    归一只做编码形式收敛，不改字、不改长度语义，对纯 ASCII 名是恒等变换。
    """
    return unicodedata.normalize("NFC", name)


def asset_name_comparison_key(name: str) -> str:
    """项目级资产名判等键：去除两端空白后收敛到 Unicode NFC，不做 case-fold。

    判定两个名字是不是同一个资产、同一处引用，也是产物清单身份与生成依据里资产名的形态；
    改动它的返回值会让存量产物的清单键与依据摘要整体变化。判断新名字能否登记用
    :func:`asset_name_namespace_key`。
    """
    return normalize_asset_name(name.strip())


def asset_name_namespace_key(name: str) -> str:
    """项目共享名称空间的判重键：判等键再 case-fold，只差大小写的名字视为重名。

    资产名直接用作资产图文件名（``characters/{name}.png``）；macOS、Windows 默认的文件系统
    不区分大小写，``Alice`` 与 ``alice`` 落到同一个文件，产物清单的路径唯一性校验也按
    NFC + case-fold 比对。只用于新增、改名与旧形态规整的判重；资产名本身保留用户写下的大小写。
    """
    return asset_name_comparison_key(name).casefold()


def build_asset_entry(asset_type: str, description: str, source: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """按 ASSET_SPECS 构造新条目：description + sheet 字段为空 + extra 字段从 source 取或默认。

    source 为 None 时只写入 spec 中声明的 extra 字段默认值（字符串字段空串、列表字段空列表）；
    source 提供时同时允许覆盖 sheet 字段。source 中的非法类型不在此处修正，由落盘前的结构校验
    fail-loud。开启 ``supports_derivatives`` 的类型一律初始化为空衍生表。
    """
    spec = ASSET_SPECS[asset_type]
    data = source or {}
    entry: dict[str, Any] = {"description": description, spec.sheet_field: data.get(spec.sheet_field, "")}
    for field in spec.extra_string_fields:
        entry[field] = data.get(field, "")
    for field in spec.extra_list_fields:
        value = data.get(field)
        if isinstance(value, list):
            entry[field] = list(value)
        elif value is None:
            entry[field] = []
        else:
            entry[field] = value
    if spec.supports_derivatives:
        entry[DERIVATIVES_FIELD] = {}
    return entry


def record_asset_aliases(entry: dict[str, Any], aliases: Iterable[str], *, asset_name: str) -> None:
    """把称呼并入资产条目的别名列表：按判等键去重，与资产名相同的称呼不记，资产名本身移出别名。

    已有的非字符串元素原样保留，交给落盘前的结构校验报出。
    """
    name_key = asset_name_comparison_key(asset_name)
    raw = entry.get(ALIASES_FIELD)
    current = list(raw) if isinstance(raw, list) else []
    kept = [item for item in current if not isinstance(item, str) or asset_name_comparison_key(item) != name_key]
    seen = {asset_name_comparison_key(item) for item in kept if isinstance(item, str)}
    for alias in aliases:
        key = asset_name_comparison_key(alias)
        if not key or key == name_key or key in seen:
            continue
        seen.add(key)
        kept.append(key)
    if kept or ALIASES_FIELD in entry:
        entry[ALIASES_FIELD] = kept


def find_project_asset_name(
    project: object,
    name: str,
    *,
    exclude_asset_type: str | None = None,
    exclude_name: str | None = None,
) -> ProjectAssetNameMatch | None:
    """在 ``ASSET_SPECS`` 驱动的四类项目资产中查找与 *name* 重名的条目（按 :func:`asset_name_namespace_key`）。

    命中的可能是同名条目本身，也可能是只差大小写的另一个资产；用 :meth:`ProjectAssetNameMatch.is_entry`
    区分。判等键相同的条目优先于只差大小写的条目：旧版登记出的只差大小写的资产仍各自可被就地更新。
    ``exclude_*`` 只排除一个确切落盘条目，供 rename 检查目标名时忽略自身。
    畸形 bucket 按空处理，其结构错误由 DataValidator 另行报告。
    """
    if not isinstance(project, dict):
        return None
    target = asset_name_namespace_key(name)
    identity = asset_name_comparison_key(name)
    case_variant: ProjectAssetNameMatch | None = None
    for spec in sorted(ASSET_SPECS.values(), key=lambda item: item.namespace_priority):
        asset_type = spec.asset_type
        bucket = project.get(spec.bucket_key)
        if not isinstance(bucket, dict):
            continue
        for raw_name in bucket:
            if not isinstance(raw_name, str):
                continue
            if asset_type == exclude_asset_type and raw_name == exclude_name:
                continue
            if asset_name_namespace_key(raw_name) != target:
                continue
            match = ProjectAssetNameMatch(asset_type=asset_type, bucket_key=spec.bucket_key, name=raw_name)
            if asset_name_comparison_key(raw_name) == identity:
                return match
            if case_variant is None:
                case_variant = match
    return case_variant


def ensure_project_asset_name_available(
    project: object,
    name: str,
    *,
    requested_asset_type: str | None = None,
    exclude_asset_type: str | None = None,
    exclude_name: str | None = None,
) -> None:
    """断言项目共享名称空间中 *name* 可用，否则给出结构化冲突诊断。"""
    existing = find_project_asset_name(
        project,
        name,
        exclude_asset_type=exclude_asset_type,
        exclude_name=exclude_name,
    )
    if existing is not None:
        raise ProjectAssetNameConflictError(name, existing, requested_asset_type)


def project_asset_name_conflicts(project: object) -> list[tuple[ProjectAssetNameMatch, ProjectAssetNameMatch]]:
    """返回项目共享名称空间里的所有重名对，顺序稳定可复现。

    这是写盘前的整项目守卫，按判等键（区分大小写）比对：旧版可以登记出只差大小写的资产，已在当前
    schema 的这类项目不做迁移，按 case-fold 比对会让它们的任何写入都被拒。
    新登记的名字由 :func:`ensure_project_asset_name_available` 按 case-fold 拦下。
    """
    if not isinstance(project, dict):
        return []
    first_by_key: dict[str, ProjectAssetNameMatch] = {}
    conflicts: list[tuple[ProjectAssetNameMatch, ProjectAssetNameMatch]] = []
    specs = sorted(ASSET_SPECS.values(), key=lambda spec: spec.namespace_priority)
    for spec in specs:
        bucket = project.get(spec.bucket_key)
        if not isinstance(bucket, dict):
            continue
        for raw_name in bucket:
            if not isinstance(raw_name, str):
                continue
            current = ProjectAssetNameMatch(spec.asset_type, spec.bucket_key, raw_name)
            key = asset_name_comparison_key(raw_name)
            first = first_by_key.setdefault(key, current)
            if first is not current:
                conflicts.append((first, current))
    return conflicts


def ensure_project_asset_namespace(project: object) -> None:
    """断言项目四类资产全局唯一，报告第一个稳定冲突。"""
    conflicts = project_asset_name_conflicts(project)
    if conflicts:
        first, current = conflicts[0]
        raise ProjectAssetNameConflictError(current.name, first, current.asset_type)


def normalize_asset_bucket(bucket: object) -> dict[str, Any]:
    """把资产桶读成 key 已归一到比对坐标系的字典；非 dict 的畸形值按空桶处理。

    资产名的比对总是「文本里的名字 × 资产表的 key」，两侧都要在同一坐标系里才判得准。
    读取处归一一次即可覆盖存量数据——落盘的 key 可能是任一形式，而调用点只该关心比对结果。

    同名不同形式的 key 归一后会合并（后写入的胜出）：它们本就指同一个资产名，资产表不应
    同时存在两条，合并即修复而非丢数据。
    """
    if not isinstance(bucket, dict):
        return {}
    return {normalize_asset_name(str(name)): item for name, item in bucket.items()}


def resolve_asset_key(bucket: object, name: str) -> str | None:
    """在资产桶中按比对坐标系（NFC）解析 *name* 对应的真实落盘 key；未命中返回 None。

    写入侧已统一落 NFC（:func:`validate_asset_name`），但存量数据的 key 可能是任一
    编码形式且无需迁移：按 key 就地更新/删除/冲突判定时不能拿归一后的名字直接下标，
    须先解析出真实 key 再操作，否则会对同一个视觉名字新建第二条资产或漏判冲突。

    同名多形式的存量 key 之间后写入的胜出，与 :func:`normalize_asset_bucket` 的合并
    方向一致。非 dict 的畸形桶按空桶处理。
    """
    if not isinstance(bucket, dict):
        return None
    target = normalize_asset_name(name)
    # K、希腊问号和希腊重音符分别会 NFC 归一成 K、分号和反引号；这些名字仍须倒序查找。
    if target.isascii() and "K" not in target and ";" not in target and "`" not in target:
        return target if target in bucket else None
    for key in reversed(bucket):
        if not isinstance(key, str):
            continue
        if key == target:
            return key
        if key.isascii():
            continue
        if normalize_asset_name(key) == target:
            return key
    return None


def rekey_equivalent_entries[T](bucket: dict[str, T], old_name: str, new_name: str) -> T | None:
    """把桶中与 *old_name* 视觉等价的全部 key 一并改成 *new_name*，返回改名后该 key 的值。

    改名要收编整簇等价 key（NFC / NFD 并存）：只改 :func:`resolve_asset_key` 选中的那一条，
    另一条等价 key 会顶着旧名带着失效的路径字段留在桶里，之后还可能被重建的同名资产接上。
    合并方向与读侧一致——后写入的值胜出，即读侧解析到的那一条。桶里没有等价 key 时返回
    ``None`` 且不改动桶。

    原地重建而非 pop + 赋值，保留条目在桶中的原位置：JSON 里资产的排列顺序是用户可见的。
    """
    if resolve_asset_key(bucket, old_name) is None:
        return None
    target = normalize_asset_name(old_name)
    rekeyed = {(new_name if normalize_asset_name(key) == target else key): value for key, value in bucket.items()}
    bucket.clear()
    bucket.update(rekeyed)
    return rekeyed[new_name]


def validate_asset_name(name: object, *, enforce_max_length: bool = True) -> str:
    """校验并规范化（strip + NFC）资产名，非法时抛 ValueError，合法时返回规范化后的名字。

    这是登记路径的规范化闸口：所有新登记/新写入的资产名经此落到 NFC 坐标系
    （见 :func:`normalize_asset_name`），NFD 输入不再以另一种编码形式落盘产生
    视觉同名的重复资产。

    资产名全链路被当作单段路径组件使用：文件名（``characters/{name}.png``、
    ``versions/{type}/{name}_v{n}_{ts}.png``）与 REST 路由的单段路径参数。含路径
    分隔符、控制字符或 ``..`` 的名字会产生嵌套路径与无法匹配的 URL；Windows 还会
    拒绝 ``: * ? " < > |``、尾随点与保留设备名（CON / COM1 等，按首个点段判定，
    ``CON.backup`` 同样保留）。项目目录须可跨平台迁移，这些约束在所有平台统一执行，
    并在创建入口拒绝。

    ``]`` 一并拒绝：正文里的引用写作 ``@[名称]``，解析以首个 ``]`` 收尾
    （见 :func:`lib.script.reference_video.text_parser._iter_mentions`），名字含 ``]`` 时写出的
    引用会在中途截断。``[`` 不致坏——名为 ``[甲`` 时 ``@[[甲]`` 仍解析回完整的 ``[甲``——不拦。
    """
    if not isinstance(name, str):
        raise ValueError(f"资产名称必须是字符串，当前为 {type(name).__name__}")
    cleaned = normalize_asset_name(name.strip())
    if not cleaned:
        raise ValueError("资产名称不能为空或仅含空白字符")
    if enforce_max_length and len(cleaned) > ASSET_NAME_MAX_LENGTH:
        raise ValueError(f"资产名称过长（{len(cleaned)} 字符，上限 {ASSET_NAME_MAX_LENGTH}）")
    if (
        ".." in cleaned
        or any(c in cleaned for c in ILLEGAL_ASSET_NAME_CHARS)
        or any(ord(c) < 32 or ord(c) == 127 for c in cleaned)
    ):
        raise ValueError(
            f"资产名称 {cleaned!r} 含非法字符：不允许路径分隔符（/ \\）、"
            f'Windows 保留字符（: * ? " < > |）、引用定界符（]）、控制字符或 ..'
        )
    if cleaned.endswith("."):
        raise ValueError(f"资产名称 {cleaned!r} 不能以点结尾（Windows 文件名约束）")
    if cleaned.split(".", 1)[0].upper() in WINDOWS_RESERVED_BASENAMES:
        raise ValueError(f"资产名称 {cleaned!r} 是 Windows 保留设备名（CON/PRN/AUX/NUL/COM1-9/LPT1-9）")
    return cleaned
