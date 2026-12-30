"""语音合成端点的静态音色与参数契约。"""

from dataclasses import dataclass

from lib.backends.voice_sources import PresetVoice, PromptDrivenAudio, ReferenceVoice, VoiceSource, VoiceSourceKind
from lib.infra.api_errors import UnprocessableError
from lib.speech.narration_config import parse_tts_speed


@dataclass(frozen=True)
class VoiceOption:
    """音色目录条目。``id`` 是合成请求携带的 ``voice`` 参数值，``label`` 是给人看的展示名。"""

    id: str
    label: str


_QWEN3_TTS_FLASH = "qwen3-tts-flash"
DASHSCOPE_VOICES: tuple[VoiceOption, ...] = (
    VoiceOption(id="Cherry", label="voice_label_dashscope_cherry"),
    VoiceOption(id="Serena", label="voice_label_dashscope_serena"),
    VoiceOption(id="Ethan", label="voice_label_dashscope_ethan"),
    VoiceOption(id="Chelsie", label="voice_label_dashscope_chelsie"),
    VoiceOption(id="Nofish", label="voice_label_dashscope_nofish"),
    VoiceOption(id="Jennifer", label="voice_label_dashscope_jennifer"),
    VoiceOption(id="Ryan", label="voice_label_dashscope_ryan"),
    VoiceOption(id="Bellona", label="voice_label_dashscope_bellona"),
    VoiceOption(id="Neil", label="voice_label_dashscope_neil"),
    VoiceOption(id="Elias", label="voice_label_dashscope_elias"),
    VoiceOption(id="Momo", label="voice_label_dashscope_momo"),
    VoiceOption(id="Vivian", label="voice_label_dashscope_vivian"),
    VoiceOption(id="Moon", label="voice_label_dashscope_moon"),
    VoiceOption(id="Maia", label="voice_label_dashscope_maia"),
    VoiceOption(id="Kai", label="voice_label_dashscope_kai"),
    VoiceOption(id="Katerina", label="voice_label_dashscope_katerina"),
    VoiceOption(id="Bella", label="voice_label_dashscope_bella"),
    VoiceOption(id="Eldric Sage", label="voice_label_dashscope_eldric_sage"),
    VoiceOption(id="Vincent", label="voice_label_dashscope_vincent"),
)


def _voices(*voice_ids: str) -> tuple[VoiceOption, ...]:
    return tuple(
        VoiceOption(id=voice_id, label=f"voice_label_dashscope_{voice_id.lower().replace('.', '_')}")
        for voice_id in voice_ids
    )


_V31_FLAGSHIP = ("longanhuan_v3.1", "longanlingxin_v3.1", "longanfengyue_v3.1", "xunanchuan_v3.1")
_DASHSCOPE_SPEECH_SYNTHESIZER_BY_MODEL: dict[str, tuple[VoiceOption, ...]] = {
    "qwen-audio-3.1-tts-plus": _voices(*_V31_FLAGSHIP),
    "qwen-audio-3.1-tts-flash": _voices(
        *_V31_FLAGSHIP,
        "yuxiaoyun_v3.1",
        "wenhuaiqing_v3.1",
        "xieshurou_v3.1",
        "anmingyuan_v3.1",
        "huozhuoshi_v3.1",
        "longshu_v3.1",
        "longze_v3.1",
        "longxiaocheng_v3.1",
        "longke_v3.1",
        "Emily_v3.1",
        "Eric_v3.1",
        "Ava_v3.1",
        "Brian_v3.1",
    ),
    "qwen-audio-3.0-tts-plus": _voices("longanlingxin", "longanlufeng"),
    "qwen-audio-3.0-tts-flash": _voices(
        "longanfengyue",
        "longanyuanfei",
        "longanlingxi",
        "longanxiaoxin",
        "longanhuan_v3.6",
        "longjielidou_v3.6",
        "longpaopao_v3.6",
        "longhuohuo_v3.6",
        "longchuanshu_v3.6",
        "loongmary",
        "loongeva_v3.6",
        "loongjohn",
    ),
}


def voices_for_model(model: str) -> tuple[VoiceOption, ...]:
    """该模型可用的音色子集；音色表没有收录这个型号名时为空，不借用其他型号的音色。"""
    return _DASHSCOPE_SPEECH_SYNTHESIZER_BY_MODEL.get(model, ())


GEMINI_VOICES: tuple[VoiceOption, ...] = tuple(
    VoiceOption(id=voice_id, label=voice_id)
    for voice_id in (
        "Zephyr",
        "Puck",
        "Charon",
        "Kore",
        "Fenrir",
        "Leda",
        "Orus",
        "Aoede",
        "Callirrhoe",
        "Autonoe",
        "Enceladus",
        "Iapetus",
        "Umbriel",
        "Algieba",
        "Despina",
        "Erinome",
        "Algenib",
        "Rasalgethi",
        "Laomedeia",
        "Achernar",
        "Alnilam",
        "Schedar",
        "Gacrux",
        "Pulcherrima",
        "Achird",
        "Zubenelgenubi",
        "Vindemiatrix",
        "Sadachbia",
        "Sadaltager",
        "Sulafat",
    )
)
_VOICE_MODELS = frozenset({"gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"})


GROK_VOICES: tuple[VoiceOption, ...] = tuple(
    VoiceOption(id=voice_id, label=voice_id.capitalize())
    for voice_id in (
        "eve",
        "ara",
        "rex",
        "sal",
        "leo",
        "carina",
        "zagan",
        "helix",
        "orion",
        "luna",
        "iris",
        "altair",
        "zenith",
        "perseus",
        "helios",
        "lux",
        "kepler",
        "rigel",
        "cosmo",
        "celeste",
        "ursa",
        "sirius",
        "lumen",
        "castor",
        "naksh",
        "atlas",
        "aurora",
        "liora",
    )
)


ARK_AGENT_PLAN_VOICES: tuple[VoiceOption, ...] = tuple(
    VoiceOption(id=f"zh_{voice}_uranus_bigtts", label=f"voice_label_ark_agent_plan_{voice.split('_', 1)[1]}")
    for voice in (
        "female_vv",
        "female_gaolengyujie",
        "male_cixingjieshuonan",
        "male_xuanyijieshuo",
        "female_wenroushunv",
        "male_ruyaqingnian",
        "male_baqiqingshu",
        "female_shaoergushi",
        "female_zhixingnv",
        "male_yuanboxiaoshu",
    )
)


MINIMAX_VOICES: tuple[VoiceOption, ...] = tuple(
    VoiceOption(id=voice_id, label=f"voice_label_minimax_{voice_id.replace('-', '_')}")
    for voice_id in (
        "male-qn-qingse",
        "male-qn-jingying",
        "male-qn-badao",
        "male-qn-daxuesheng",
        "female-shaonv",
        "female-yujie",
        "female-chengshu",
        "female-tianmei",
    )
)
_T2A_MODELS = frozenset(
    {
        "speech-2.8-hd",
        "speech-2.8-turbo",
        "speech-2.6-hd",
        "speech-2.6-turbo",
        "speech-02-hd",
        "speech-02-turbo",
        "speech-01-hd",
        "speech-01-turbo",
    }
)


OPENAI_VOICES: tuple[VoiceOption, ...] = tuple(
    VoiceOption(id=voice_id, label=voice_id)
    for voice_id in (
        "alloy",
        "ash",
        "ballad",
        "coral",
        "echo",
        "fable",
        "nova",
        "onyx",
        "sage",
        "shimmer",
        "verse",
        "marin",
        "cedar",
    )
)

_LEGACY_UNSUPPORTED_VOICE_IDS = frozenset({"ballad", "verse", "marin", "cedar"})
_OPENAI_BY_MODEL: dict[str, tuple[VoiceOption, ...]] = {
    "gpt-4o-mini-tts": OPENAI_VOICES,
    "gpt-4o-mini-tts-2025-12-15": OPENAI_VOICES,
    **dict.fromkeys(
        ("tts-1", "tts-1-hd"), tuple(v for v in OPENAI_VOICES if v.id not in _LEGACY_UNSUPPORTED_VOICE_IDS)
    ),
}


@dataclass(frozen=True)
class AudioCapabilities:
    supported_voice_sources: frozenset[VoiceSourceKind] = frozenset({VoiceSourceKind.PRESET})
    voices: tuple[VoiceOption, ...] = ()
    closed_voices: bool = False
    supports_dynamic_voices: bool = False
    supports_speed: bool = False
    speed_bounds: tuple[float, float] | None = None
    supports_direction: bool = False
    supports_paralinguistic_tags: bool = False
    max_reference_audio_count: int = 0
    reference_transcript_required: bool = False
    supports_narration_tts: bool = True

    @property
    def first_voice(self) -> str:
        return self.voices[0].id if self.voices else ""

    def accepts_voice(self, voice: str) -> bool:
        if not voice.strip():
            return VoiceSourceKind.PROMPT_ONLY in self.supported_voice_sources
        return VoiceSourceKind.PRESET in self.supported_voice_sources and (
            not self.closed_voices or any(item.id == voice.strip() for item in self.voices)
        )

    def validate(
        self, voice: str | None, speed: float | None, direction: str | None = None
    ) -> PresetVoice | PromptDrivenAudio:
        """将旁白配置解析为可合成的来源。角色设计与参考音频走独立的样例入口。"""
        if not self.supports_narration_tts:
            raise UnprocessableError("narration_tts_model_invalid")
        if not (voice or "").strip() and VoiceSourceKind.PROMPT_ONLY not in self.supported_voice_sources:
            raise UnprocessableError("narration_tts_voice_required")
        source = PresetVoice(voice) if voice and voice.strip() else PromptDrivenAudio()
        self.validate_source(source, speed, direction)
        return source

    def validate_source(self, source: VoiceSource, speed: float | None = None, direction: str | None = None) -> None:
        if source.kind not in self.supported_voice_sources:
            raise UnprocessableError("narration_tts_voice_invalid")
        if isinstance(source, PresetVoice) and not self.accepts_voice(source.voice_id):
            raise UnprocessableError("narration_tts_voice_invalid")
        if isinstance(source, ReferenceVoice) and (
            len(source.clips) > self.max_reference_audio_count
            or (
                self.reference_transcript_required and any(not (clip.transcript or "").strip() for clip in source.clips)
            )
        ):
            raise UnprocessableError("narration_tts_voice_invalid")
        if direction and direction.strip() and not self.supports_direction:
            raise UnprocessableError("narration_tts_direction_unsupported")
        if speed is not None:
            parsed = parse_tts_speed(speed)
            if parsed is None:
                raise UnprocessableError("narration_tts_speed_invalid")
            if self.speed_bounds:
                minimum, maximum = self.speed_bounds
                if not minimum <= parsed <= maximum:
                    raise UnprocessableError(
                        "narration_tts_speed_out_of_range", speed=parsed, minimum=minimum, maximum=maximum
                    )


def endpoint_profile(
    endpoint: str, model: str, *, official_host: bool = False, custom_provider: bool = False
) -> AudioCapabilities:
    match endpoint:
        case "dashscope-tts":
            return AudioCapabilities(voices=DASHSCOPE_VOICES if model == _QWEN3_TTS_FLASH else ())
        case "dashscope-speech-synthesizer":
            return AudioCapabilities(voices=voices_for_model(model), supports_speed=True, speed_bounds=(0.5, 2.0))
        case "breezeblue-tts":
            return AudioCapabilities(
                supported_voice_sources=frozenset(
                    {VoiceSourceKind.PRESET, VoiceSourceKind.DESIGN, VoiceSourceKind.REFERENCE}
                ),
                supports_dynamic_voices=True,
                supports_speed=True,
                speed_bounds=(0.5, 2.0),
                supports_direction=True,
                supports_paralinguistic_tags=True,
                max_reference_audio_count=1,
            )
        case "grok-tts":
            return AudioCapabilities(
                voices=GROK_VOICES,
                supports_dynamic_voices=True,
                supports_speed=True,
                speed_bounds=(0.7, 1.5),
                closed_voices=not custom_provider,
            )
        case "gemini-tts":
            voices = GEMINI_VOICES if model in _VOICE_MODELS else ()
            return AudioCapabilities(voices=voices, closed_voices=bool(voices) and not custom_provider)
        case "ark-agent-plan-tts":
            return AudioCapabilities(voices=ARK_AGENT_PLAN_VOICES, supports_speed=True, speed_bounds=(0.5, 2.0))
        case "minimax-tts":
            return AudioCapabilities(
                voices=MINIMAX_VOICES if model in _T2A_MODELS else (),
                supports_dynamic_voices=True,
                supports_speed=True,
                speed_bounds=(0.5, 2.0),
            )
        case "openai-tts":
            return AudioCapabilities(
                voices=_OPENAI_BY_MODEL.get(model, ()) if official_host else (),
                supports_speed=True,
                speed_bounds=(0.25, 4.0) if official_host else None,
            )
        case _:
            return AudioCapabilities()
