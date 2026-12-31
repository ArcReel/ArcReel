"""角色声音样例两步工具的声明：生成候选（Step 1）与确认采用（Step 2）严格分离。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.assets.voice_samples import (
    ConfirmCharacterVoiceSampleRequest,
    GenerateCharacterVoiceSampleRequest,
    confirm_character_voice_sample,
    confirm_character_voice_sample_summary,
    generate_character_voice_sample,
    generate_character_voice_sample_summary,
)

GENERATE_CHARACTER_VOICE_SAMPLE = ToolDeclaration(
    name="generate_character_voice_sample",
    risk=ToolRisk.GENERATE,
    description=(
        "两步角色声音样例第 1 步（生成候选，付费）：提交角色声音试听任务并返回 task_id。"
        "preset 使用 voice 和 text，可附 direction；design 用 voice_description 或角色 voice_style 朗读 text；"
        "reference 将有授权的项目音频 reference_audio_path 发给供应商克隆试听，不朗读指定台词。"
        "绝不自动绑定或修改角色 reference_audio；生成完成后可调用 confirm_character_voice_sample 采用。"
    ),
    request_model=GenerateCharacterVoiceSampleRequest,
    migration=BLOCKED,
    domain_key="character_voice_sample",
    handler=generate_character_voice_sample,
    summary=generate_character_voice_sample_summary,
)

CONFIRM_CHARACTER_VOICE_SAMPLE = ToolDeclaration(
    name="confirm_character_voice_sample",
    risk=ToolRisk.DESTRUCTIVE,
    description=(
        "两步角色声音样例第 2 步（确认采用）：凭已成功的同项目同角色 voice_sample 任务 task_id，"
        "将候选试听样本写入角色 reference_audio，替换已有参考音频。"
    ),
    request_model=ConfirmCharacterVoiceSampleRequest,
    migration=BLOCKED,
    domain_key="character_voice_sample_confirm",
    handler=confirm_character_voice_sample,
    summary=confirm_character_voice_sample_summary,
)

VOICE_SAMPLE_TOOLS = (
    GENERATE_CHARACTER_VOICE_SAMPLE,
    CONFIRM_CHARACTER_VOICE_SAMPLE,
)

__all__ = [
    "CONFIRM_CHARACTER_VOICE_SAMPLE",
    "GENERATE_CHARACTER_VOICE_SAMPLE",
    "VOICE_SAMPLE_TOOLS",
]
