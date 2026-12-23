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
    skill["icon_name"] = "../icon.svg"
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
    index["entries"][1]["files"][1]["path"] = rel
    with pytest.raises(InvalidIndexError):
        parse_index(index)


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("SKILL.md", b"---\nname: wrong\n---", "skill_frontmatter"),
        ("SKILL.md", b"x" * 524289, "skill_size"),
        ("scripts/check.py", b'API_KEY = "sensitive-value"', "skill_secret"),
        ("scripts/check.py", b'token = "get_access_token()"', "skill_secret"),
        ("scripts/check.py", b'token = config.get("token", "my-real-secret-1234")', "skill_secret"),
        ("scripts/check.py", b'token = get("supersecretvalue1")', "skill_secret"),
        ("scripts/check.py", b'api_key = _validated_token("my-real-secret-1234", "source")', "skill_secret"),
        ("scripts/check.py", b'token = decode(f"my-real-secret-1234{x}")', "skill_secret"),
        ("scripts/check.py", b'token = f"my-real-secret-1234{x}"', "skill_secret"),
        ("scripts/check.py", b"password = f\"{''}mysecret1234\"", "skill_secret"),
        ("scripts/check.py", b"password = f\"{'my-real-secret-1234'}\"", "skill_secret"),
        ("scripts/check.py", b"token = f\"{os.getenv('TOKEN', 'my-real-secret-1234')}\"", "skill_secret"),
        ("scripts/check.py", b'token = f"{x}my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" + "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" \\\n    "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" + \\\n    "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" or "my-real\\-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" if a else "my-real-secret-1234\\n"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" if a == "#" else "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" if a else"my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" or b or "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" and "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" + b + "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" + ("my-real-secret-1234")', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}" or """my-real-secret-1234"""', "skill_secret"),
        ("scripts/check.py", b'token = (f"{get_token()}" +\n"my-real-secret-1234")', "skill_secret"),
        ("scripts/check.py", b'token = f"{get_token()}", "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f"{a}" if a else "my-real-secret-1234"', "skill_secret"),
        ("notes.md", b'Use `api_key = f"{k}" if k else "my-real-secret-1234"` here', "skill_secret"),
        ("scripts/check.py", b'token = f"{a}" or "my-real-secret-1234"', "skill_secret"),
        ("notes.md", b'token=Bearer {{password: {{"my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'{"Authorization": f"Key {key}", "password": "my-real-secret-1234"}', "skill_secret"),
        ("notes.md", b'{{"credential": {{"value": "my-real-secret-1234", "scope": {{"a": 1}}}}}}', "skill_secret"),
        ("notes.md", b'<C credential={{ value: "my-real-secret-1234", meta: {a: 1}}} />', "skill_secret"),
        (
            "notes.md",
            b'credential={{ value: "my-real-secret-1234", note: "' + b"x" * 300 + b'" }}',
            "skill_secret",
        ),
        ("notes.md", b'password=<"my-real-secret-1234" ' + b"x" * 300 + b">", "skill_secret"),
        ("notes.md", b'password=<"my-real-secret-1234" <x>', "skill_secret"),
        ("notes.md", b'password = f"my demo passphrase {x}"', "skill_secret"),
        ("notes.md", b'token = f"{{my-real-secret-1234}}"', "skill_secret"),
        ("notes.md", b"token = f\"{x:{'my-real-secret-1234'}}\"", "skill_secret"),
        ("notes.md", b'token = f"{x}:{y"', "skill_secret"),
        ("notes.md", b"token={{ token={{ password=my-real-secret-1234", "skill_secret"),
        ("scripts/check.py", b'token = b"my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = f("my-real-secret-1234")', "skill_secret"),
        ("scripts/check.py", b'{"Authorization": build(f"Bearer my-real-secret-1234{x}")}', "skill_secret"),
        ("scripts/check.py", b'{"Authorization": f"Bearer my-real-secret-1234{x}"}', "skill_secret"),
        ("scripts/check.py", ("token = f(" + ", ".join(['f"{a}{b}"'] * 24) + ") x").encode(), "skill_secret"),
        ("scripts/check.py", b'token = get_access_token() or "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = os.getenv("TOKEN") # password = "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token = settings.token # password = "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b'token=settings.token//password="my-real-secret-1234"', "skill_secret"),
        ("notes.md", b'token = os.getenv("TOKEN") # password = "my-real-secret-1234"', "skill_secret"),
        ("notes.md", b'token=env.X#password="my-real-secret-1234"', "skill_secret"),
        ("notes.md", b"password=${PASSWORD-mysecret1234}", "skill_secret"),
        ("notes.md", b'password="${PASSWORD:-mysecret1234}"', "skill_secret"),
        ("scripts/check.py", b'token = os.getenv("TOKEN"), "my-real-secret-1234"', "skill_secret"),
        ("scripts/check.py", b"password = hunter2abc(def", "skill_secret"),
        ("scripts/check.py", b'secret = os.getenv("SECRET", "my-real-secret-1234")', "skill_secret"),
        ("notes.md", b'secret = os.getenv("SECRET", "my-real-secret-1234")', "skill_secret"),
        ("scripts/check.py", b'password = "my demo passphrase"', "skill_secret"),
        (".env", b"API_KEY=my_real_secret_token_12345", "skill_secret"),
        (".env", b"API_KEY=abc.def.ghi", "skill_secret"),
        ("notes.md", b'password = "my demo passphrase"', "skill_secret"),
        ("notes.md", b"passwd: 'a long secret'", "skill_secret"),
        ("notes.md", b'{"private_key": "my secret key"}', "skill_secret"),
        ("notes.md", b'password = "env is a word"', "skill_secret"),
        ("notes.md", b"access_token=literal-value", "skill_secret"),
        ("notes.md", b"Authorization: Basic dXNlcjpwYXNzd29yZA==", "skill_secret"),
        ("notes.md", b"Authorization: Bearer eyJhbGciOi...", "skill_secret"),
        ("notes.md", b'"Basic dXNlcjpwYXNzd29yZA=="', "skill_secret"),
        ("notes.md", b"'Bearer eyJhbGciOi...'", "skill_secret"),
        ("vault.txt", b"https://user:literal-value@example.org", "skill_secret"),
        ("notes.md", b"Bearer 1234567890abcdef", "skill_secret"),
        ("icon.png", b"bad image", "icon_format_invalid"),
        ("icon.jpg", b"wrong format", "icon_format_invalid"),
    ],
)
def test_unsafe_content_is_blocked_without_echo(market, name, data, code):
    write_index(market, build_index(market))
    (market / "skills/dialogue" / name).write_bytes(data)
    assert check_source(market)[0].code.value == code
    with pytest.raises(GenerateError) as error:
        build_index(market)
    assert error.value.issues[0].code.value == code
    assert "sensitive-value" not in str(error.value.issues)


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
        "token = get_access_token()",
        "api_key = client.get_key()",
        "secret = settings.api_secret",
        'token = config["access_token"]',
        'token = config["password:primary"]\napi_key = os.environ["PASSWORD:primary"]',
        'token = config.get("access_token")',
        "token = config.get('access_token'); // current token",
        "token = config[key_var] # current token",
        "token = config.get(key_var)",
        "api_key = _validated_token(api_key, source)",
        "Use basic storytelling exercises.",
        "Apply basic cinematography framing.",
        'Try "basic storytelling" or "Basic cinematography".',
        'api_key = os.environ["API_KEY"]\n# Authorization: Bearer ${API_KEY}',
        "token=process.env.TOKEN\nsecret=os.getenv('SECRET')",
        'api_key = os.getenv("API_KEY", "")\nsecret = os.environ.get("SECRET", None)',
        'token = os.getenv("TOKEN") or ""\napi_key = process.env.API_KEY ?? ""',
        'options = {"token": os.getenv("TOKEN")}',
        'headers = {"Authorization": f"Bearer {token}"}\napi_key = f"{settings.api_key}"',
        '{"Authorization": f"Key {key}"}',
        '{"Authorization": f"Bearer {get_token()}"}',
        """{"Authorization": f"Bearer {os.environ['API_KEY']}"}""",
        'password = f"{user}:{pw}"',
        "token = Fr'Token {api_token}'",
        "token = f\"{os.getenv('TOKEN', '')}:{config.get('k:v', None)}\"",
        'token = f"{{{client.get_key(arg)!s:>10}}}"',
        '{"Authorization": f"Key {key}", "Accept": "application/json"}',
        'requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=30)',
        'Client(api_key=f"{key}", base_url=url)',
        '{"Authorization": f"Bearer {token}", **extra}',
        '{"Authorization": f"Bearer {key}"} if key else {}',
        '"apiKey": f"${_PI_API_KEY_ENV_VAR}" if explicit_key_ref else _PI_API_KEY_ENV_VAR,',
        '{"Authorization": f"Bearer {token}" if token else ""}',
        "api_key = f'{settings.api_key}' if settings.api_key else None",
        'Use `api_key = f"{settings.api_key}"` in your script.\n| `token = f"{token}"` | desc |\napi_key: {{{api_key}}}',
        'Use `api_key = f"{k}" if k else None` and `Client(api_key=f"{key}")` here.',
        'headers = {"Authorization": f"Bearer {token}",}',
        'token=<">\nsecret=<a\rb>',
        ("token=a.b #" * 16000),
        "token = os.getenv('TOKEN')" + (" " * 50000) + "!",
        """auth_token="$TOKEN"\npasswd='${PASS}'\npassword="${PASSWORD:-}"\nsecret=${SECRET-}""",
        'Authorization: Basic $CREDENTIALS\n"Authorization": "Bearer {{ api_key }}"',
        'password = "<your password>"\napiKey=YOUR_API_KEY\nprivate_key=REPLACE_ME',
        'secret: example\npassword=""\ntoken: null\ncredential=true\npasswd=False',
    ],
)
def test_skill_can_document_prose_and_runtime_credentials(market, text):
    if text.endswith("!"):
        assert contains_secret(text.encode(), path="SKILL.md") is True
        return
    (market / "skills/dialogue/scripts/check.py").write_text(text)
    if (
        'f"' in text
        or "f'" in text
        or not any(
            marker in text
            for marker in ("get_access_token", "client.", "settings.", "config", "_validated_token", "token=a.b")
        )
    ):
        (market / "skills/dialogue/notes.md").write_text(text)
        if "`" not in text:
            doc = market / "skills/dialogue/SKILL.md"
            doc.write_text(doc.read_text() + "\n```python\n" + text + "\n```\n")
        else:
            doc = market / "skills/dialogue/SKILL.md"
            doc.write_text(doc.read_text() + "\n" + text + "\n")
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


def test_secret_scan_scales_linearly_on_dense_single_line_comments():
    start = thread_time()
    assert contains_secret(b"token=a.b #" * 16000, path="scripts/check.py") is False
    assert contains_secret(b"token=a.b//" * 16000, path="scripts/check.py") is False
    assert contains_secret(b"token=env.X #" * 16000, path="SKILL.md") is False
    assert contains_secret(b"token=a.b #" * 16000 + b"\rx", path="scripts/check.py") is False
    assert thread_time() - start < 0.5


@pytest.mark.parametrize(
    ("prefix", "unit", "count", "suffix", "expected"),
    [
        (b"", b"token=< ", 16384, b"", False),
        (b"", b"token={{ ", 14563, b"", False),
        (b"", b"token={{", 16000, b"}}", False),
        (b"", b"token=env.X#", 16000, b"", False),
        (b"", b"token=env.X#", 131072 // 12, b"", False),
        (b'token = f"', b"{a}", 16000, b'"', False),
        (b'token = f"', b"{a}", 131072 // 3, b'"', False),
        (b'token = f"', b"{a}{b}", 10000, b'"', False),
        (b'token = f"', b"{", 10000, b'"', True),
        (b"", b'token=f"{a}" if ', 8192, b"", True),
        (b"", b'token=f"{a}" if a else None; ', 4500, b"", False),
        (b"{", b'"token": f"{a}", ', 6000, b'"x": 1}', False),
        (b"", b"token=<a>\n", 52428, b"", False),
        (b"", b"token=<a>\r", 52428, b"", False),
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

    # Catch quadratic scans on a small sample before running the full input.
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
