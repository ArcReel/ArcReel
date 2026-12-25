"""Idempotent zero-cost onboarding sample project seeder (4 locales, collision-safe)."""

from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from lib.artifacts.version_manager import VersionManager
from lib.episode.episode_source_commands import SourceEdit, read_episode_source, set_episode_source_text
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import ProjectManager
from lib.prompts.style_templates import resolve_template_prompt
from lib.script.script_document import finish_script_document
from server.services.currency.upload_finalize import (
    commit_manual_storyboard_upload,
    install_manual_asset_sheet_upload,
    stage_uploaded_bytes,
)

ONBOARDING_SAMPLE_PREFIX = "arcreel-sample"
_SAMPLE_TEMPLATE_ID = "anim_cyberpunk"
_REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True, slots=True)
class SampleProjectResult:
    name: str
    created: bool


@dataclass(frozen=True, slots=True)
class _SampleCopy:
    title: str
    episode_title: str
    source_text: str
    character_name: str
    character_desc: str
    scene_name: str
    scene_desc: str
    shots: tuple[dict[str, Any], ...]


def _normalize_locale(locale: str | None) -> str:
    raw = (locale or "en").strip().lower()
    for prefix in ("zh", "en", "ru", "vi"):
        if raw.startswith(prefix):
            return prefix
    return "en"


def _sample_copy(locale: str) -> _SampleCopy:
    lang = _normalize_locale(locale)
    if lang == "zh":
        character = "林晚"
        scene = "雨夜站台"
        return _SampleCopy(
            title="雨夜站台（示例）",
            episode_title="末班车前",
            source_text=(
                "霓虹在湿漉漉的站台地面拖出细长倒影。林晚站在检票口旁，手里攥着一张已经泛白的车票。\n\n"
                "广播响起，末班列车还有三分钟进站。她抬头看向雨幕尽头，轻声自语：「这次，我不会再迟到了。」\n\n"
                "远处的轨道亮起两束暖白车灯，雨丝在光束中化作银线，列车缓缓停靠在站台边缘。"
            ),
            character_name=character,
            character_desc="二十四岁年轻女性，短黑发配深青色风衣，眼神沉静坚定，手握旧车票。",
            scene_name=scene,
            scene_desc="深夜细雨中的老式城郊站台，暖黄站灯与青色霓虹交错，湿润石板映出倒影。",
            shots=(
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 4,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "中景，林晚站在雨夜站台灯下，低头凝视掌心旧车票。",
                    "source_text": "霓虹在湿漉漉的站台地面拖出细长倒影。林晚站在检票口旁，手里攥着一张已经泛白的车票。",
                    "utterances": [{"kind": "dialogue", "speaker": character, "text": "车票还在，时间也刚好。"}],
                    "image_prompt": "动画电影质感，雨夜老式站台，短黑发穿深青风衣的年轻女性林晚低头看车票，湿润地面映出暖灯与青色霓虹",
                    "video_prompt": "细雨轻轻斜落，镜头缓慢推近林晚手中的车票，站台暖灯在雨雾中微微闪烁",
                },
                {
                    "scene_id": "E1S02",
                    "duration_seconds": 5,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "近景特写，林晚抬眼望向轨道尽头，雨丝掠过侧脸，神色坚定。",
                    "source_text": "广播响起，末班列车还有三分钟进站。她抬头看向雨幕尽头，轻声自语：「这次，我不会再迟到了。」",
                    "utterances": [{"kind": "dialogue", "speaker": character, "text": "这次，我不会再迟到了。"}],
                    "image_prompt": "近景动画特写，林晚抬头望向雨幕深处，眼神清澈坚定，背景虚化的站台灯火与青色霓虹光斑",
                    "video_prompt": "林晚缓缓抬起头，微风吹动发梢，开口说出对白，远方灯光逐渐点亮她的瞳孔",
                },
                {
                    "scene_id": "E1S03",
                    "duration_seconds": 5,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "广角远景，末班列车顶灯刺破雨幕驶入站台，林晚迈步迎向车门。",
                    "source_text": "远处的轨道亮起两束暖白车灯，雨丝在光束中化作银线，列车缓缓停靠在站台边缘。",
                    "utterances": [{"kind": "dialogue", "speaker": character, "text": "欢迎回来，末班车。"}],
                    "image_prompt": "电影感广角构图，雨夜站台尽头暖白列车头灯照亮银色雨丝，林晚站在站台边缘准备登车",
                    "video_prompt": "镜头横向缓慢摇移，列车带着暖白车灯平滑滑入画面并减速停靠，水雾在站台边扩散",
                },
            ),
        )
    if lang == "ru":
        character = "Линь Вань"
        scene = "Ночная платформа"
        return _SampleCopy(
            title="Ночная платформа (пример)",
            episode_title="Перед последним поездом",
            source_text=(
                "Неоновый свет тянется по мокрому камню платформы. Линь Вань держит в ладони потёртый билет.\n\n"
                "Объявление сообщает, что последний поезд прибудет через три минуты. Она смотрит в дождь: «На этот раз я не опоздаю.»\n\n"
                "Вдали вспыхивают тёплые фары поезда, и состав плавно останавливается у края платформы."
            ),
            character_name=character,
            character_desc="Молодая женщина с короткими тёмными волосами в тёмно-бирюзовом плаще, спокойный решительный взгляд.",
            scene_name=scene,
            scene_desc="Старая пригородная платформа под ночным дождём с тёплыми фонарями и отражениями на мокром камне.",
            shots=(
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 4,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "Средний план: Линь Вань под фонарём смотрит на старый билет.",
                    "source_text": "Неоновый свет тянется по мокрому камню платформы. Линь Вань держит в ладони потёртый билет.",
                    "utterances": [
                        {"kind": "dialogue", "speaker": character, "text": "Билет при мне, и времени как раз хватает."}
                    ],
                    "image_prompt": "Кинематографичное аниме, дождливая ночная платформа, молодая женщина в бирюзовом плаще смотрит на билет",
                    "video_prompt": "Камера мягко приближается к билету в руках под мелким дождём и тёплым светом фонарей",
                },
                {
                    "scene_id": "E1S02",
                    "duration_seconds": 5,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "Крупный план: Линь Вань поднимает взгляд к рельсам сквозь дождь.",
                    "source_text": "Объявление сообщает, что последний поезд прибудет через три минуты. Она смотрит в дождь: «На этот раз я не опоздаю.»",
                    "utterances": [{"kind": "dialogue", "speaker": character, "text": "На этот раз я не опоздаю."}],
                    "image_prompt": "Крупный план в стиле аниме, Линь Вань смотрит в дождь с твёрдым взглядом, мягкое боке фонарей",
                    "video_prompt": "Линь Вань поднимает глаза, ветер колышет волосы, вдалеке загораются фары поезда",
                },
                {
                    "scene_id": "E1S03",
                    "duration_seconds": 5,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "Общий план: тёплые фары последнего поезда прорезают дождь у края платформы.",
                    "source_text": "Вдали вспыхивают тёплые фары поезда, и состав плавно останавливается у края платформы.",
                    "utterances": [{"kind": "dialogue", "speaker": character, "text": "Вовремя."}],
                    "image_prompt": "Широкий кинематографичный кадр, поезд с тёплыми фарами прибывает на дождливую ночную платформу",
                    "video_prompt": "Плавная панорама вслед за прибывающим поездом в лёгком тумане",
                },
            ),
        )
    if lang == "vi":
        character = "Lâm Vãn"
        scene = "Sân ga đêm mưa"
        return _SampleCopy(
            title="Sân ga đêm mưa (mẫu)",
            episode_title="Trước chuyến tàu cuối",
            source_text=(
                "Ánh đèn neon trải dài trên nền đá ướt của sân ga. Lâm Vãn nắm chặt tấm vé cũ trong tay.\n\n"
                "Loa thông báo chuyến tàu cuối sẽ vào ga sau ba phút. Cô ngước nhìn màn mưa: «Lần này mình sẽ không trễ nữa.»\n\n"
                "Hai luồng đèn pha ấm áp rọi qua làn mưa bạc khi đoàn tàu từ từ dừng lại bên mép sân ga."
            ),
            character_name=character,
            character_desc="Cô gái trẻ tóc ngắn đen, mặc áo khoác xanh cổ vịt trầm, ánh mắt điềm tĩnh và kiên định.",
            scene_name=scene,
            scene_desc="Sân ga ngoại ô cổ dưới cơn mưa đêm, đèn vàng ấm hòa cùng ánh neon phản chiếu trên mặt đá ướt.",
            shots=(
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 4,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "Trung cảnh: Lâm Vãn đứng dưới đèn sân ga, cúi nhìn tấm vé cũ.",
                    "source_text": "Ánh đèn neon trải dài trên nền đá ướt của sân ga. Lâm Vãn nắm chặt tấm vé cũ trong tay.",
                    "utterances": [{"kind": "dialogue", "speaker": character, "text": "Tấm vé vẫn còn, vừa kịp giờ."}],
                    "image_prompt": "Phong cách anime điện ảnh, sân ga đêm mưa, cô gái mặc áo khoác xanh đậm nhìn tấm vé dưới đèn vàng",
                    "video_prompt": "Mưa nhẹ rơi chéo, máy quay tiến chậm vào tấm vé trên tay Lâm Vãn dưới ánh đèn sân ga",
                },
                {
                    "scene_id": "E1S02",
                    "duration_seconds": 5,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "Cận cảnh: Lâm Vãn ngước mắt nhìn về phía đường ray qua làn mưa.",
                    "source_text": "Loa thông báo chuyến tàu cuối sẽ vào ga sau ba phút. Cô ngước nhìn màn mưa: «Lần này mình sẽ không trễ nữa.»",
                    "utterances": [
                        {"kind": "dialogue", "speaker": character, "text": "Lần này mình sẽ không trễ nữa."}
                    ],
                    "image_prompt": "Cận cảnh anime điện ảnh, Lâm Vãn ngước nhìn màn mưa với ánh mắt kiên định, ánh đèn ga mờ ảo phía sau",
                    "video_prompt": "Lâm Vãn chậm rãi ngẩng đầu, gió khẽ lay tóc, ánh đèn tàu từ xa rọi sáng đôi mắt",
                },
                {
                    "scene_id": "E1S03",
                    "duration_seconds": 5,
                    "characters_in_scene": [character],
                    "scenes": [scene],
                    "props": [],
                    "scene_description": "Toàn cảnh: chuyến tàu cuối tiến vào sân ga trong ánh đèn pha ấm.",
                    "source_text": "Hai luồng đèn pha ấm áp rọi qua làn mưa bạc khi đoàn tàu từ từ dừng lại bên mép sân ga.",
                    "utterances": [{"kind": "dialogue", "speaker": character, "text": "Đúng giờ rồi."}],
                    "image_prompt": "Góc rộng điện ảnh, đèn pha tàu ấm áp chiếu sáng làn mưa bạc khi tàu tiến vào sân ga đêm",
                    "video_prompt": "Máy quay lia ngang mượt theo đoàn tàu chậm dần và dừng bên sân ga trong làn sương nhẹ",
                },
            ),
        )
    character = "Lin Wan"
    scene = "Rainy Platform"
    return _SampleCopy(
        title="Rainy Platform (Sample)",
        episode_title="Before the Last Train",
        source_text=(
            "Neon light stretches across the wet stone platform. Lin Wan holds a faded paper ticket by the gate.\n\n"
            'An announcement calls the last train in three minutes. She looks down the tracks: "This time, I will not be late."\n\n'
            "Twin warm headlights pierce the rain as the midnight train glides smoothly to a stop."
        ),
        character_name=character,
        character_desc="Young woman in her mid-twenties with short dark hair and a deep teal coat, calm resolute gaze.",
        scene_name=scene,
        scene_desc="Quiet suburban train platform at midnight in light rain, warm station lamps reflecting on wet stone.",
        shots=(
            {
                "scene_id": "E1S01",
                "duration_seconds": 4,
                "characters_in_scene": [character],
                "scenes": [scene],
                "props": [],
                "scene_description": "Medium shot: Lin Wan stands under a warm station lamp looking down at her ticket.",
                "source_text": "Neon light stretches across the wet stone platform. Lin Wan holds a faded paper ticket by the gate.",
                "utterances": [
                    {"kind": "dialogue", "speaker": character, "text": "The ticket is still here, right on time."}
                ],
                "image_prompt": "Cinematic anime style, rainy midnight train platform, young woman in deep teal coat looking at a paper ticket under warm station lights",
                "video_prompt": "Gentle rain falls diagonally while the camera slowly pushes in on the ticket in Lin Wan's hand",
            },
            {
                "scene_id": "E1S02",
                "duration_seconds": 5,
                "characters_in_scene": [character],
                "scenes": [scene],
                "props": [],
                "scene_description": "Close-up: Lin Wan lifts her gaze toward the tracks through drifting rain.",
                "source_text": 'An announcement calls the last train in three minutes. She looks down the tracks: "This time, I will not be late."',
                "utterances": [{"kind": "dialogue", "speaker": character, "text": "This time, I will not be late."}],
                "image_prompt": "Cinematic anime close-up of Lin Wan looking into the rain with quiet resolve, soft station light bokeh behind her",
                "video_prompt": "Lin Wan raises her eyes as a cool breeze moves her hair and distant headlights brighten her gaze",
            },
            {
                "scene_id": "E1S03",
                "duration_seconds": 5,
                "characters_in_scene": [character],
                "scenes": [scene],
                "props": [],
                "scene_description": "Wide establishing shot: the midnight train glides into the rain-lit platform.",
                "source_text": "Twin warm headlights pierce the rain as the midnight train glides smoothly to a stop.",
                "utterances": [{"kind": "dialogue", "speaker": character, "text": "Right on schedule."}],
                "image_prompt": "Wide cinematic anime shot, twin warm train headlights illuminating silver rain streaks as the train enters a quiet station",
                "video_prompt": "Smooth lateral pan following the arriving train as it slows beside the platform amid soft mist",
            },
        ),
    )


def _load_bundled_art(
    filename: str, crop_box: tuple[float, float, float, float] | None, fallback_rgb: tuple[int, int, int]
) -> bytes:
    for root in (
        _REPO_ROOT / "frontend" / "public" / "style-thumbnails",
        _REPO_ROOT / "frontend" / "dist" / "style-thumbnails",
    ):
        candidate = root / filename
        if candidate.is_file():
            if crop_box is None:
                return candidate.read_bytes()
            with Image.open(candidate) as img:
                w, h = img.size
                left, top, right, bottom = (
                    int(w * crop_box[0]),
                    int(h * crop_box[1]),
                    int(w * crop_box[2]),
                    int(h * crop_box[3]),
                )
                buf = BytesIO()
                img.crop((left, top, right, bottom)).save(buf, format="PNG")
                return buf.getvalue()
    img = Image.new("RGB", (640, 360), fallback_rgb)
    draw = ImageDraw.Draw(img)
    r, g, b = fallback_rgb
    for y in range(360):
        ratio = y / 359
        color = (
            max(0, min(255, int(r * (1 - 0.35 * ratio) + 18 * ratio))),
            max(0, min(255, int(g * (1 - 0.25 * ratio) + 34 * ratio))),
            max(0, min(255, int(b * (1 - 0.15 * ratio) + 46 * ratio))),
        )
        draw.line([(0, y), (640, y)], fill=color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def is_onboarding_sample_project(manager: ProjectManager, name: str) -> bool:
    with suppress(FileNotFoundError, ValueError, OSError):
        return manager.load_project(name).get("is_onboarding_sample") is True
    return False


def find_live_sample_projects(manager: ProjectManager) -> list[str]:
    if not manager.projects_dir.exists():
        return []
    return [name for name in manager.list_projects() if is_onboarding_sample_project(manager, name)]


def _allocate_sample_name(manager: ProjectManager) -> str:
    name = ONBOARDING_SAMPLE_PREFIX
    index = 1
    while (manager.projects_dir / name).exists():
        index += 1
        name = f"{ONBOARDING_SAMPLE_PREFIX}-{index}"
    return name


async def ensure_onboarding_sample_project(
    manager: ProjectManager,
    *,
    locale: str | None = None,
) -> SampleProjectResult:
    """Create the editable bundled sample project once, or reuse it if still live."""

    def _find_existing() -> str | None:
        samples = find_live_sample_projects(manager)
        return samples[0] if samples else None

    existing = await run_sync_transaction(_find_existing)
    if existing is not None:
        return SampleProjectResult(name=existing, created=False)

    copy = _sample_copy(locale or "en")

    def _seed_core() -> tuple[str, Path, bool, tuple[tuple[str, bytes, str], ...]]:
        manager.projects_dir.mkdir(parents=True, exist_ok=True)
        with manager.file_lock(manager.projects_dir / "onboarding-sample"):
            live = find_live_sample_projects(manager)
            if live:
                return live[0], manager.get_project_path(live[0]), False, ()
            project_name = _allocate_sample_name(manager)
            # Reuse one cohesive illustration with distinct framings so character & mood stay visually consistent.
            char_png = _load_bundled_art("anim_cyberpunk.png", (0.12, 0.04, 0.88, 0.80), (18, 72, 86))
            scene_png = _load_bundled_art("anim_cyberpunk.png", None, (24, 48, 68))
            shot_pngs = (
                (
                    "E1S01",
                    _load_bundled_art("anim_cyberpunk.png", (0.0, 0.06, 1.0, 0.94), (18, 72, 86)),
                    "sample_e1s01.png",
                ),
                (
                    "E1S02",
                    _load_bundled_art("anim_cyberpunk.png", (0.16, 0.08, 0.84, 0.72), (28, 66, 84)),
                    "sample_e1s02.png",
                ),
                (
                    "E1S03",
                    _load_bundled_art("anim_cyberpunk.png", (0.04, 0.14, 0.96, 0.98), (20, 44, 64)),
                    "sample_e1s03.png",
                ),
            )
            style_prompt = resolve_template_prompt(_SAMPLE_TEMPLATE_ID)
            with (
                manager.creating_project(project_name, content_mode="drama", publish=False),
                project_change_source("webui"),
            ):
                project = manager.create_project_metadata(
                    project_name,
                    copy.title,
                    style_prompt,
                    "drama",
                    aspect_ratio="16:9",
                    style_template_id=_SAMPLE_TEMPLATE_ID,
                    extras={"generation_mode": "storyboard", "is_onboarding_sample": True},
                )
                manager.add_character(project_name, copy.character_name, copy.character_desc)
                manager.add_project_scene(project_name, copy.scene_name, copy.scene_desc)
                script = finish_script_document(
                    {
                        "episode": 1,
                        "title": copy.episode_title,
                        "scenes": [dict(shot) for shot in copy.shots],
                    },
                    project=project,
                    episode=1,
                    generator="onboarding_sample",
                )
                manager.save_script(project_name, script, "episode_1.json")
                current_source = read_episode_source(manager, project_name, 1)
                set_episode_source_text(
                    manager,
                    project_name,
                    1,
                    SourceEdit(text=copy.source_text, revision=current_source.revision, source_kind="screenplay"),
                )
                install_manual_asset_sheet_upload(
                    project_manager=manager,
                    project_name=project_name,
                    asset_type="character",
                    name=copy.character_name,
                    sheet_path=f"characters/{copy.character_name}.png",
                    content=char_png,
                    original_filename="sample_character.png",
                )
                install_manual_asset_sheet_upload(
                    project_manager=manager,
                    project_name=project_name,
                    asset_type="scene",
                    name=copy.scene_name,
                    sheet_path=f"scenes/{copy.scene_name}.png",
                    content=scene_png,
                    original_filename="sample_scene.png",
                )
            return project_name, manager.get_project_path(project_name), True, shot_pngs

    project_name, project_dir, created, shot_pngs = await run_sync_transaction(_seed_core)
    if not created:
        return SampleProjectResult(name=project_name, created=False)

    versions = VersionManager(project_dir)
    with project_change_source("webui"):
        for shot_id, png_bytes, orig_name in shot_pngs:
            rel_path = f"storyboards/scene_{shot_id}.png"
            current_image = project_dir / rel_path
            staged = await run_sync_transaction(stage_uploaded_bytes, png_bytes, current_image)
            await commit_manual_storyboard_upload(
                project_name=project_name,
                script_file="episode_1.json",
                shot_id=shot_id,
                asset_path=rel_path,
                staged_image=staged,
                current_image=current_image,
                versions=versions,
                original_filename=orig_name,
            )

    return SampleProjectResult(name=project_name, created=True)
