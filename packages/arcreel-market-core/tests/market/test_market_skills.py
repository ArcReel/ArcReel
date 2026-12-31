import hashlib
import json
from pathlib import Path
from statistics import median
from time import thread_time

import pytest
from definition_factories import custom_endpoint_definition

from arcreel_market_core.market import (
    GenerateError,
    InvalidIndexError,
    MarketIssueCode,
    build_index,
    check_source,
    parse_index,
    write_index,
)
from arcreel_market_core.market.skill import contains_secret


@pytest.fixture
def market(tmp_path: Path) -> Path:
    endpoint = tmp_path / "endpoints/video"
    endpoint.mkdir(parents=True)
    definition = custom_endpoint_definition()
    definition["meta"] = {"name": "Video", "version": "1.0.0", "author": "Director"}
    (endpoint / "definition.json").write_text(json.dumps(definition))
    skill = tmp_path / "skills/dialogue"
    (skill / "scripts").mkdir(parents=True)
    (skill / "scripts/check.py").write_bytes(b"pass")
    (skill / "SKILL.md").write_text(
        "---\nname: dialogue\ndescription: |\n  Dialogue\nmetadata:\n  author: Writer\n  version: 1.2.0\n---\nBody"
    )
    return tmp_path


def test_semantic_icon_is_independent_of_image_and_optional_in_legacy_index(market):
    root = market / "skills/dialogue"
    doc = root / "SKILL.md"
    doc.write_text(doc.read_text().replace("metadata:", "metadata:\n  icon: ' Book-Open '"))
    (root / "icon.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"/>')
    index = build_index(market)
    skill = index["entries"][1]
    assert skill["icon"] == "skills/dialogue/icon.svg"
    assert skill["icon_name"] == "book-open"
    write_index(market, index)
    assert not check_source(market)
    skill.pop("icon_name")
    write_index(market, index)
    assert not check_source(market)
    for invalid_icon in ("../icon.svg", "cat\n"):
        skill["icon_name"] = invalid_icon
        with pytest.raises(InvalidIndexError):
            parse_index(index)


def test_null_metadata_icon_overrides_top_level_icon(market):
    doc = market / "skills/dialogue/SKILL.md"
    doc.write_text(doc.read_text().replace("metadata:", "icon: camera\nmetadata:\n  icon: null"))
    assert "icon_name" not in build_index(market)["entries"][1]


def test_mixed_index_and_legacy_endpoint(market):
    index = build_index(market)
    assert index["schema_version"] == "1.1.0"
    endpoint, skill = index["entries"]
    assert skill["type"] == "skill"
    assert skill["has_scripts"]
    assert skill["user_invocable"] is True
    assert (skill["name"], skill["description"], skill["author"], skill["version"]) == (
        "dialogue",
        "Dialogue",
        "Writer",
        "1.2.0",
    )
    assert skill["files"] == [
        {"path": name, "sha256": hashlib.sha256((market / "skills/dialogue" / name).read_bytes()).hexdigest()}
        for name in ("SKILL.md", "scripts/check.py")
    ]
    write_index(market, index)
    assert not check_source(market)
    skill.pop("user_invocable")
    write_index(market, index)
    assert not check_source(market)
    legacy = parse_index({**index, "schema_version": "1.0.0", "entries": [endpoint, {"type": "future"}]})
    assert parse_index(index).entries[:1] == legacy.entries
    (market / "skills/dialogue/scripts/check.py").write_bytes(b"changed")
    assert check_source(market)[0].code == MarketIssueCode.SKILL_MANIFEST


@pytest.mark.parametrize(
    "rel",
    [
        "../x",
        "a/../x",
        "/x",
        "C:/x",
        "a\\b",
        "a//b",
        "SKILL.md",
        "skill.md",
        "con",
        "__pycache__/file",
        "a.pyc",
        ".project.tmp",
    ],
)
def test_unsafe_or_duplicate_manifest(market, rel):
    index = build_index(market)
    index["entries"][1]["files"].append({"path": rel, "sha256": "a" * 64})
    with pytest.raises(InvalidIndexError):
        parse_index(index)


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("SKILL.md", b"---\nname: wrong\n---", "skill_frontmatter"),
        ("SKILL.md", b"x" * 524289, "skill_size"),
        ("icon.png", b"bad image", "icon_format_invalid"),
        ("icon.jpg", b"wrong format", "icon_format_invalid"),
    ],
)
def test_unsafe_content_is_blocked(market, name, data, code):
    write_index(market, build_index(market))
    (market / "skills/dialogue" / name).write_bytes(data)
    assert check_source(market)[0].code.value == code
    with pytest.raises(GenerateError) as error:
        build_index(market)
    assert error.value.issues[0].code.value == code


@pytest.mark.parametrize(
    ("name", "template", "secret"),
    [
        ("scripts/check.py", 'API_KEY = "%s"', "sk-proj-sensitivevalue123456"),
        ("scripts/check.py", 'TOKEN = "%s"', "ghp_1234567890abcdef123456"),
        ("scripts/check.py", 'PAT = "%s"', "github_pat_1234567890abcdef123456"),
        ("scripts/check.py", 'AWS = "%s"', "AKIAIOSFODNN7EXAMPLE"),
        ("scripts/check.py", 'GOOGLE = "%s"', "AIzaSyD-1234567890abcdef1234567890abcd"),
        ("notes.md", "-----BEGIN PRIVATE KEY-----\n%s\n-----END PRIVATE KEY-----", "private-key-data"),
        ("notes.md", "Authorization: Basic %s", "dXNlcjpwYXNzd29yZA=="),
        ("notes.md", "Authorization: Bearer %s", "eyJhbGciOi..."),
        ("notes.md", "curl -H 'Authorization: Bearer %s' https://example.org", "eyJhbGciOi..."),
        ("notes.md", 'curl -H "Authorization: Basic %s" https://example.org', "dXNlcjpwYXNzd29yZA=="),
        ("notes.md", '{"Authorization": "Bearer %s"}', "eyJhbGciOi..."),
        ("notes.md", '"Basic %s"', "dXNlcjpwYXNzd29yZA=="),
        ("notes.md", "'Bearer %s'", "eyJhbGciOi..."),
        ("vault.txt", "https://user:%s@example.org", "sensitive-value"),
        ("notes.md", "Bearer %s", "1234567890abcdef"),
    ],
)
def test_unsafe_content_is_blocked_without_echo(market, name, template, secret):
    write_index(market, build_index(market))
    (market / "skills/dialogue" / name).write_text(template % secret)
    checked = check_source(market)
    with pytest.raises(GenerateError) as error:
        build_index(market)
    for issues in (checked, error.value.issues):
        assert issues[0].code == MarketIssueCode.SKILL_SECRET
        assert secret not in str(issues)


def test_unlisted_and_missing_files_or_symlinks(market):
    write_index(market, build_index(market))
    extra = market / "skills/dialogue/new"
    extra.write_bytes(b"extra")
    assert check_source(market)
    extra.unlink()
    script = market / "skills/dialogue/scripts/check.py"
    script.unlink()
    assert check_source(market)
    script.symlink_to(market / "arcreel-market.json")
    assert check_source(market)[0].code == MarketIssueCode.SYMLINK_NOT_ALLOWED


@pytest.mark.parametrize(
    "text",
    [
        '{"token": null}\npassword = <your password>\nsecret={{ secret }}',
        'C23_PERSON_TOKEN = re.compile(\n    r"(hero|villain)"\n)',
        "token = get_access_token()",
        "api_key = client.get_key()",
        "secret = settings.api_secret",
        'token = config["access_token"]',
        'token = config.get("access_token")',
        "Use basic storytelling exercises.",
        "Apply basic cinematography framing.",
        'Try "basic storytelling" or "Basic cinematography".',
        'api_key = os.environ["API_KEY"]\n# Authorization: Bearer ${API_KEY}',
        "token=process.env.TOKEN\nsecret=os.getenv('SECRET')",
        'headers = {"Authorization": f"Bearer {token}"}\napi_key = f"{settings.api_key}"',
        'Authorization: Basic $CREDENTIALS\n"Authorization": "Bearer {{ api_key }}"',
        "curl -H 'Authorization: Bearer $TOKEN' https://example.org",
        'curl -H "Authorization: Basic YOUR_CREDENTIALS" https://example.org',
        "Authorization: Bearer YOUR_API_KEY\nAuthorization: Bearer example",
        'password = "<your password>"\napiKey=YOUR_API_KEY\nprivate_key=REPLACE_ME',
        'secret: example\npassword=""\ntoken: null\ncredential=true\npasswd=False',
    ],
)
def test_skill_can_document_prose_and_runtime_credentials(market, text):
    (market / "skills/dialogue/scripts/check.py").write_text(text)
    (market / "skills/dialogue/notes.md").write_text(text)
    write_index(market, build_index(market))
    assert check_source(market) == []


@pytest.mark.parametrize("metadata", ["metadata:", "metadata: text"])
def test_skill_without_metadata_mapping_uses_top_level_title(market, metadata):
    (market / "skills/dialogue/SKILL.md").write_text(
        f"---\nname: dialogue\ndescription: Dialogue\ntitle: Dialogue coach\n{metadata}\n---\nBody"
    )
    skill = build_index(market)["entries"][1]
    assert skill["title"] == "Dialogue coach"
    assert skill["author"] == "Anonymous"
    assert skill["version"] == "1.0.0"


@pytest.mark.parametrize(
    ("prefix", "unit", "count", "suffix", "expected"),
    [
        (b"", b"Authorization: Bearer ", 10000, b"", False),
        (b"", b'"Authorization: Bearer ', 10000, b'"', False),
        (b"", b'"Bearer ', 10000, b'"', False),
        (b"", b"https://example.org/path ", 10000, b"", False),
        (b"", b"token=a.b #\n", 16000, b"", False),
    ],
)
def test_secret_scan_linear_budget(prefix, unit, count, suffix, expected):
    def elapsed(n):
        content = prefix + unit * n + suffix
        start = thread_time()
        result = contains_secret(content, path="SKILL.md")
        duration = thread_time() - start
        assert result is expected
        return duration

    for n in (1024, count):
        pairs = [(elapsed(n // 2), elapsed(n)) for _ in range(3)]
        small, large = map(median, zip(*pairs, strict=True))
        assert large < 0.15
        assert large < 3 * small


def test_skill_card_uses_display_title_and_hides_non_invocable_commands(market):
    path = market / "skills/dialogue/SKILL.md"
    path.write_text(path.read_text().replace("metadata:", "user-invocable: false\nmetadata:\n  title: Dialogue coach"))
    index = build_index(market)
    skill = index["entries"][1]
    assert skill["title"] == "Dialogue coach"
    assert not skill["user_invocable"]
    write_index(market, index)
    assert not check_source(market)
