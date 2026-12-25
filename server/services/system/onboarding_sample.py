"""首次使用引导的示例项目归档。

归档由项目导出生成，导入时经过与备份导入相同的迁移与校验，项目结构随 schema 升级自动跟进。
"""

from pathlib import Path

SAMPLE_ARCHIVE_DIR = Path(__file__).with_name("onboarding_samples")


def sample_archive(locale: str) -> Path:
    return SAMPLE_ARCHIVE_DIR / ("zh.zip" if locale == "zh" else "en.zip")
