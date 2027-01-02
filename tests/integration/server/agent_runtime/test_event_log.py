"""会话事件日志：写入点定型、seq 单调、幂等键、懒生成。"""

import asyncio

import pytest

from server.agent_runtime.event_log import (
    EventLogService,
    EventLogStore,
    SdkMessageNormalizer,
    build_user_entry,
)
from server.agent_runtime.session_store import SessionMetaStore


@pytest.fixture
async def log_store(db_factory):
    return EventLogStore(session_factory=db_factory)


@pytest.fixture
async def file_log_store(file_db_factory):
    """文件 SQLite + NullPool：并发测试需要独立连接（内存库 StaticPool 会串扰）。"""
    return EventLogStore(session_factory=file_db_factory)


class _FakeDriverError(Exception):
    """带驱动侧属性的伪 DBAPI 错误（asyncpg 的 sqlstate/constraint_name、
    sqlite3 的 sqlite_errorname），用于构造本地化文案下的 IntegrityError。"""

    def __init__(
        self,
        message: str,
        *,
        sqlstate: str | None = None,
        constraint_name: str | None = None,
        sqlite_errorname: str | None = None,
    ) -> None:
        super().__init__(message)
        if sqlstate is not None:
            self.sqlstate = sqlstate
        if constraint_name is not None:
            self.constraint_name = constraint_name
        if sqlite_errorname is not None:
            self.sqlite_errorname = sqlite_errorname


class TestNormalizeInterrupt:
    def test_interrupt_echo_string_content_becomes_typed_entry(self):
        entries = SdkMessageNormalizer().normalize(
            {
                "type": "user",
                "content": "[Request interrupted by user]",
                "uuid": "i-1",
                "timestamp": "2026-01-01T00:00:00Z",
            }
        )
        assert entries == [
            {
                "type": "system",
                "subtype": "interrupt",
                "uuid": "i-1",
                "native_message_uuid": "i-1",
                "timestamp": "2026-01-01T00:00:00Z",
            }
        ]

    def test_interrupt_prefix_midway_is_not_interrupt(self):
        """只有整条内容即中断回显才定型；正文中途出现同字样不误判。"""
        entries = SdkMessageNormalizer().normalize(
            {"type": "user", "content": "日志里出现 [Request interrupted by user] 是什么意思"}
        )
        assert entries[0]["type"] == "user"


class TestNormalizeTaskNotificationXml:
    XML = (
        "<task-notification>\n<task-id>t9</task-id>\n<tool-use-id>tu-9</tool-use-id>\n"
        "<output-file>/tmp/t9.output</output-file>\n<status>completed</status>\n"
        "<summary>子智能体完成</summary>\n</task-notification>"
    )

    @pytest.mark.parametrize(
        "content",
        [
            [{"type": "text", "text": f"Explain {XML} please"}],
            [{"type": "text", "text": XML}, {"type": "image", "source": {"data": "image"}}],
            [{"type": "text", "text": "<task-notification>quoted</task-notification>"}],
        ],
    )
    def test_quoted_notification_preserves_entire_message(self, content):
        [entry] = SdkMessageNormalizer().normalize({"type": "user", "content": content})
        assert entry["type"] == "user"
        assert entry["content"] == content

    def test_notification_with_cli_output_file_trailer_stays_task_notification(self):
        text = f"{self.XML}\nRead the output file to retrieve the result: /tmp/t9.output"
        [entry] = SdkMessageNormalizer().normalize({"type": "user", "content": [{"type": "text", "text": text}]})
        assert entry["type"] == "system"
        assert entry["subtype"] == "task_notification"
        assert entry["task_id"] == "t9"

    def test_subagent_notification_carries_parent_tool_use_id(self):
        """subagent 内产生的后台任务通知需带 parent_tool_use_id，前端时间线才能
        把它路由进对应 subagent 卡片，而不是退化到顶层时间线。"""
        entries = SdkMessageNormalizer().normalize(
            {"type": "user", "content": self.XML, "uuid": "n-sub", "parent_tool_use_id": "tu-parent"}
        )
        assert len(entries) == 1
        assert entries[0]["parent_tool_use_id"] == "tu-parent"


class TestNormalizeQuestionAnswer:
    def _ask_assistant(self, normalizer: SdkMessageNormalizer) -> None:
        normalizer.normalize(
            {
                "type": "assistant",
                "uuid": "a-q",
                "content": [
                    {"type": "text", "text": "先确认一下"},
                    {
                        "type": "tool_use",
                        "id": "tu-q",
                        "name": "AskUserQuestion",
                        "input": {"questions": [{"question": "继续吗?", "options": [{"label": "继续"}]}]},
                    },
                ],
            }
        )

    def test_question_tool_result_becomes_answer_entry_with_structured_answers(self):
        normalizer = SdkMessageNormalizer()
        self._ask_assistant(normalizer)
        entries = normalizer.normalize(
            {
                "type": "user",
                "uuid": "u-ans",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu-q",
                        "content": 'Your questions have been answered: "继续吗?"="继续".',
                    }
                ],
                "tool_use_result": {"questions": [], "answers": {"继续吗?": "继续"}, "annotations": {}},
            }
        )
        assert len(entries) == 1
        entry = entries[0]
        assert entry["type"] == "user"
        assert entry["subtype"] == "question_answer"
        assert entry["tool_use_id"] == "tu-q"
        assert entry["answers"] == {"继续吗?": "继续"}
        assert entry["content"] == 'Your questions have been answered: "继续吗?"="继续".'
        assert entry["is_error"] is False

    def test_denied_question_marks_is_error(self):
        normalizer = SdkMessageNormalizer()
        self._ask_assistant(normalizer)
        entries = normalizer.normalize(
            {
                "type": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu-q",
                        "content": "session interrupted by user",
                        "is_error": True,
                    }
                ],
            }
        )
        assert entries[0]["subtype"] == "question_answer"
        assert entries[0]["is_error"] is True

    def test_two_questions_batched_in_one_message_do_not_share_answers(self):
        """并行两个 AskUserQuestion 的 tool_result 批进同一条消息时，消息级
        tool_use_result 无法按 tool_use_id 拆分——宁可都回退原始文本，也不能把
        同一份 answers 错配给两个问题。"""
        normalizer = SdkMessageNormalizer()
        normalizer.normalize(
            {
                "type": "assistant",
                "uuid": "a-q2",
                "content": [
                    {"type": "tool_use", "id": "tu-q1", "name": "AskUserQuestion", "input": {"questions": []}},
                    {"type": "tool_use", "id": "tu-q2", "name": "AskUserQuestion", "input": {"questions": []}},
                ],
            }
        )
        entries = normalizer.normalize(
            {
                "type": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "tu-q1", "content": "answered 1"},
                    {"type": "tool_result", "tool_use_id": "tu-q2", "content": "answered 2"},
                ],
                "tool_use_result": {"questions": [], "answers": {"Q1?": "A"}, "annotations": {}},
            }
        )
        assert [e["subtype"] for e in entries] == ["question_answer", "question_answer"]
        assert entries[0]["answers"] is None
        assert entries[1]["answers"] is None
        assert entries[0]["content"] == "answered 1"
        assert entries[1]["content"] == "answered 2"


_SKILL_INJECTION_TEXT = (
    "Base directory for this skill: /proj/.claude/skills/generate-storyboard\n\n# 生成分镜图\n\n完整注入正文……"
)


class TestSkillInvocationTyping:
    def test_injection_becomes_typed_entry_with_name_and_args_from_tool_use(self):
        normalizer = SdkMessageNormalizer()
        normalizer.normalize(
            {
                "type": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tu-skill",
                        "name": "Skill",
                        "input": {"skill": "generate-storyboard", "args": "第一集所有场景"},
                    }
                ],
            }
        )
        entries = normalizer.normalize(
            {
                "type": "user",
                "uuid": "u-inject",
                "content": [{"type": "text", "text": _SKILL_INJECTION_TEXT}],
            }
        )

        assert len(entries) == 1
        entry = entries[0]
        assert entry["type"] == "system"
        assert entry["subtype"] == "skill_invocation"
        assert entry["skill_name"] == "generate-storyboard"
        assert entry["skill_args"] == "第一集所有场景"
        assert entry["tool_use_id"] == "tu-skill"
        import json

        assert "完整注入正文" not in json.dumps(entries, ensure_ascii=False)

    def test_concurrent_skill_calls_in_one_message_consumed_in_order(self):
        """同一 assistant 消息内并发发起两个 Skill 调用：按调用顺序逐一消费，不覆盖。"""
        normalizer = SdkMessageNormalizer()
        normalizer.normalize(
            {
                "type": "assistant",
                "content": [
                    {"type": "tool_use", "id": "tu-a", "name": "Skill", "input": {"skill": "skill-a"}},
                    {"type": "tool_use", "id": "tu-b", "name": "Skill", "input": {"skill": "skill-b"}},
                ],
            }
        )
        first = normalizer.normalize({"type": "user", "content": [{"type": "text", "text": "Skill content: A"}]})
        second = normalizer.normalize({"type": "user", "content": [{"type": "text", "text": "Skill content: B"}]})
        assert first[0]["skill_name"] == "skill-a"
        assert first[0]["tool_use_id"] == "tu-a"
        assert second[0]["skill_name"] == "skill-b"
        assert second[0]["tool_use_id"] == "tu-b"

    def test_skill_state_keyed_by_parent_context(self):
        """主线与 subagent 消息在 live 流中交错：skill 关联互不串扰。"""
        normalizer = SdkMessageNormalizer()
        normalizer.normalize(
            {
                "type": "assistant",
                "content": [{"type": "tool_use", "id": "tu-main", "name": "Skill", "input": {"skill": "main-skill"}}],
            }
        )
        normalizer.normalize(
            {
                "type": "assistant",
                "parent_tool_use_id": "tu-agent",
                "content": [{"type": "tool_use", "id": "tu-sub", "name": "Skill", "input": {"skill": "sub-skill"}}],
            }
        )
        sub_entries = normalizer.normalize(
            {
                "type": "user",
                "parent_tool_use_id": "tu-agent",
                "content": [{"type": "text", "text": "Skill content: sub"}],
            }
        )
        main_entries = normalizer.normalize(
            {"type": "user", "content": [{"type": "text", "text": "Skill content: main"}]}
        )
        assert sub_entries[0]["skill_name"] == "sub-skill"
        assert sub_entries[0]["tool_use_id"] == "tu-sub"
        assert sub_entries[0]["parent_tool_use_id"] == "tu-agent"
        assert main_entries[0]["skill_name"] == "main-skill"
        assert main_entries[0]["tool_use_id"] == "tu-main"

    def test_mixed_user_message_splits_tool_result_skill_and_text(self):
        normalizer = SdkMessageNormalizer()
        entries = normalizer.normalize(
            {
                "type": "user",
                "uuid": "u-mixed",
                "content": [
                    {"type": "tool_result", "tool_use_id": "tu-r", "content": "Launching skill: commit"},
                    {"type": "text", "text": "Skill content: 正文"},
                    {"type": "text", "text": "普通文本"},
                ],
            }
        )
        assert [e["type"] for e in entries] == ["tool_result", "system", "user"]
        assert entries[1]["subtype"] == "skill_invocation"
        assert entries[2]["content"] == [{"type": "text", "text": "普通文本"}]


class TestEventLogStore:
    async def test_seq_is_monotonic_across_appends(self, log_store: EventLogStore):
        first = await log_store.append("s1", [{"type": "user", "uuid": "a"}])
        second = await log_store.append(
            "s1", [{"type": "assistant", "uuid": "b"}, {"type": "tool_result", "uuid": "c"}]
        )
        assert [e["seq"] for e in first] == [0]
        assert [e["seq"] for e in second] == [1, 2]

    async def test_retraction_preserves_cursor_and_releases_client_key(self, log_store: EventLogStore, db_factory):
        await SessionMetaStore(session_factory=db_factory).create("demo", "s")
        first, _ = await log_store.append_user_entry("s", build_user_entry([]), client_key="retry")
        cursor = first["seq"]
        await log_store.retract_unsent_entry("s", cursor)
        assert not await log_store.has_entries("s")
        assert await log_store.last_entry("s") is None
        assert await log_store.find_by_client_key("s", "retry") is None
        assert await log_store.find_new_session_by_client_key("retry", project_name="demo") is None
        next_entry, created = await log_store.append_user_entry("s", build_user_entry([]), client_key="retry")
        assert created
        assert next_entry["seq"] > cursor
        assert await log_store.list_after("s", cursor) == [next_entry]
        assert await log_store.list_after("s") == [next_entry]
        assert await log_store.copy_prefix_before_anchor("s", "child", next_entry["uuid"]) == 0
        assert await log_store.list_after("child") == []

    async def test_list_after_returns_only_later_entries(self, log_store: EventLogStore):
        await log_store.append("s1", [{"type": "user", "uuid": "a"}, {"type": "assistant", "uuid": "b"}])
        await log_store.append("s1", [{"type": "assistant", "uuid": "c"}])
        entries = await log_store.list_after("s1", after_seq=0)
        assert [e["uuid"] for e in entries] == ["b", "c"]
        assert await log_store.list_after("s1", after_seq=2) == []

    async def test_iter_after_matches_list_after_across_chunks_and_retractions(self, log_store: EventLogStore):
        await log_store.append(
            "s-chunk",
            [{"type": "user" if i % 2 == 0 else "assistant", "uuid": f"e-{i}"} for i in range(10)],
        )
        await log_store.retract_unsent_entry("s-chunk", 2)
        await log_store.retract_unsent_entry("s-chunk", 6)

        expected_all = await log_store.list_after("s-chunk")
        for batch_size in (1, 3, 4, 8, 20):
            streamed = [entry async for entry in log_store.iter_after("s-chunk", batch_size=batch_size)]
            assert streamed == expected_all
        streamed_tail = [entry async for entry in log_store.iter_after("s-chunk", after_seq=4, batch_size=2)]
        assert streamed_tail == await log_store.list_after("s-chunk", after_seq=4)
        with pytest.raises(ValueError, match="batch_size"):
            _ = [entry async for entry in log_store.iter_after("s-chunk", batch_size=0)]

    async def test_copy_prefix_before_anchor_bulk_chunks_preserve_entries_and_links(self, log_store: EventLogStore):
        entries = [{"type": "user" if i % 3 == 0 else "assistant", "uuid": f"u-{i}"} for i in range(1100)]
        entries.append({"type": "user", "uuid": "anchor"})
        entries.append({"type": "assistant", "uuid": "after-anchor"})
        await log_store.append("origin", entries)
        await log_store.record_user_message_link("origin", "u-0", "sdk-0")
        await log_store.record_user_message_link("origin", "u-600", "sdk-600")
        await log_store.record_user_message_link("origin", "anchor", "sdk-anchor")

        copied = await log_store.copy_prefix_before_anchor("origin", "clone-native", "anchor", native=True)
        assert copied == 1100
        cloned = await log_store.list_after("clone-native")
        assert len(cloned) == 1100
        assert [e["seq"] for e in cloned] == list(range(1100))
        assert cloned[0]["uuid"] == "u-0"
        assert cloned[-1]["uuid"] == "u-1099"
        assert await log_store.find_user_message_link("clone-native", "u-0") == "sdk-0"
        assert await log_store.find_user_message_link("clone-native", "u-600") == "sdk-600"
        assert await log_store.find_user_message_link("clone-native", "anchor") is None

        copied_handoff = await log_store.copy_prefix_before_anchor("origin", "clone-handoff", "anchor", native=False)
        assert copied_handoff == 1100
        handoff_entries = await log_store.list_after("clone-handoff")
        assert all(e.get("handoff_history") is True for e in handoff_entries)
        assert await log_store.find_user_message_link("clone-handoff", "u-0") is None

    async def test_append_user_entry_idempotent_by_client_key(self, log_store: EventLogStore):
        entry = build_user_entry([{"type": "text", "text": "hi"}])
        first, created_first = await log_store.append_user_entry("s1", entry, client_key="ck-1")
        retry = build_user_entry([{"type": "text", "text": "hi"}])
        second, created_second = await log_store.append_user_entry("s1", retry, client_key="ck-1")

        assert created_first is True
        assert created_second is False
        assert second["seq"] == first["seq"]
        assert second["uuid"] == first["uuid"]
        assert len(await log_store.list_after("s1")) == 1

    @pytest.mark.sqlite_only
    async def test_concurrent_appends_keep_seq_unique(self, file_log_store: EventLogStore):
        await asyncio.gather(*[file_log_store.append("s1", [{"type": "assistant", "uuid": f"u{i}"}]) for i in range(8)])
        entries = await file_log_store.list_after("s1")
        assert [e["seq"] for e in entries] == list(range(8))
        assert {e["uuid"] for e in entries} == {f"u{i}" for i in range(8)}

    @staticmethod
    def _store_with_commit_faults(
        base_store: EventLogStore,
        *faults: BaseException | None,
    ) -> tuple[EventLogStore, dict[str, int]]:
        """Wrap the real session_factory so session.commit() injects DB-boundary faults into _append_once."""
        from contextlib import asynccontextmanager

        calls = {"n": 0}
        remaining = list(faults)
        base_factory = base_store._session_factory

        class _FaultingSession:
            def __init__(self, inner) -> None:
                self._inner = inner

            def __getattr__(self, name: str):
                return getattr(self._inner, name)

            async def commit(self) -> None:
                calls["n"] += 1
                fault = remaining.pop(0) if remaining else None
                if fault is not None:
                    await self._inner.rollback()
                    raise fault
                await self._inner.commit()

        @asynccontextmanager
        async def _factory():
            async with base_factory() as session:
                yield _FaultingSession(session)

        return EventLogStore(session_factory=_factory, user_id=base_store._user_id), calls

    @pytest.mark.parametrize(
        "driver_error",
        [
            pytest.param(
                Exception('duplicate key value violates unique constraint "agent_session_event_log_pkey"'),
                id="pk-without-literal-seq",
            ),
            pytest.param(
                _FakeDriverError("doppelter Schlüsselwert verletzt Eindeutigkeitsbedingung", sqlstate="23505"),
                id="localized-postgres-sqlstate",
            ),
            pytest.param(
                _FakeDriverError(
                    "UNIQUE constraint failed: agent_session_event_log.client_key",
                    sqlite_errorname="SQLITE_CONSTRAINT_PRIMARYKEY",
                ),
                id="misleading-client-key-without-key-in-request",
            ),
            pytest.param(
                _FakeDriverError("constraint failed", sqlite_errorname="SQLITE_CONSTRAINT_PRIMARYKEY"),
                id="sqlite-primary-key",
            ),
        ],
    )
    async def test_append_retries_seq_race_without_client_key(self, log_store: EventLogStore, driver_error):
        """无 client_key 的写入只能撞主键，错误文案中的列名不能阻止重试。"""
        from sqlalchemy.exc import IntegrityError

        faulty_store, calls = self._store_with_commit_faults(
            log_store,
            IntegrityError("INSERT INTO agent_session_event_log ...", {}, driver_error),
        )

        result = await faulty_store.append("s1", [{"type": "user", "uuid": "u1"}])

        assert calls["n"] == 2
        assert result[0]["uuid"] == "u1"

    @pytest.mark.parametrize("via_context", [False, True], ids=["localized", "implicit-context"])
    async def test_append_recovers_client_key_conflict_by_constraint_name(self, log_store: EventLogStore, via_context):
        from sqlalchemy.exc import IntegrityError

        entry = build_user_entry([{"type": "text", "text": "hi"}])
        existing = (await log_store.append("s1", [entry], client_key="ck-1"))[0]

        # 错误文案不带索引名，避免仅按文本匹配也通过。
        driver_error = _FakeDriverError(
            "doppelter Schlüsselwert verletzt Eindeutigkeitsbedingung",
            sqlstate="23505",
            constraint_name="uq_agent_event_log_client_key",
        )
        if via_context:
            wrapper = _FakeDriverError("duplicate key value violates unique constraint", sqlstate="23505")
            wrapper.__context__ = driver_error
            driver_error = wrapper

        faulty_store, calls = self._store_with_commit_faults(
            log_store,
            IntegrityError("INSERT INTO agent_session_event_log ...", {}, driver_error),
        )

        retry = build_user_entry([{"type": "text", "text": "hi"}])
        result = await faulty_store.append("s1", [retry], client_key="ck-1")

        assert calls["n"] == 1
        assert result == [existing]

    async def test_append_terminates_on_cyclic_driver_exception_chain(self, log_store: EventLogStore):
        """``__cause__``/``__context__`` 链人为构造成环（正常异常传播不会产生，
        但不排除病态构造）时公共写入入口仍能终止并上抛异常，不陷入死循环。"""
        from sqlalchemy.exc import IntegrityError

        err_a = _FakeDriverError("a")
        err_b = _FakeDriverError("b")
        err_a.__context__ = err_b
        err_b.__context__ = err_a
        faulty_store, calls = self._store_with_commit_faults(
            log_store,
            IntegrityError("INSERT INTO agent_session_event_log ...", {}, err_a),
        )

        with pytest.raises(IntegrityError):
            await faulty_store.append("s1", [{"type": "user", "uuid": "u1"}], client_key="ck-cycle")
        assert calls["n"] == 1

    async def test_append_ignores_sql_statement_text_when_driver_orig_is_none(self, log_store: EventLogStore):
        """``exc.orig`` 为 None 时的兜底不能对 ``str(exc)`` 全文匹配：
        SQLAlchemy 把 INSERT 语句（含 client_key 列名）拼进异常文本，若不剥离
        ``[SQL: ...]``，普通 seq 唯一约束冲突会被误判为 client_key 冲突，导致跳过重试并丢失新条目。"""
        from sqlalchemy.exc import IntegrityError

        await log_store.append(
            "s1", [build_user_entry([{"type": "text", "text": "existing"}])], client_key="ck-existing"
        )

        fault = IntegrityError(
            "INSERT INTO agent_session_event_log (session_id, seq, client_key, payload) VALUES (?, ?, ?, ?)",
            {"session_id": "s1", "seq": 1, "client_key": "ck-new", "payload": "{}"},
            None,
        )
        fault.add_detail("UNIQUE constraint failed: agent_session_event_log.session_id, agent_session_event_log.seq")
        faulty_store, calls = self._store_with_commit_faults(log_store, fault)

        new_entry = build_user_entry([{"type": "text", "text": "new"}])
        result = await faulty_store.append("s1", [new_entry], client_key="ck-new")
        assert result[0]["uuid"] == new_entry["uuid"]
        assert calls["n"] == 2
        assert len(await log_store.list_after("s1")) == 2

    async def test_append_raises_non_unique_integrity_error_without_retry(self, log_store: EventLogStore):
        """非唯一约束的 IntegrityError（如外键冲突 SQLSTATE 23503）不属于
        seq 竞争，应立即抛出而非重试。"""
        from sqlalchemy.exc import IntegrityError

        faulty_store, calls = self._store_with_commit_faults(
            log_store,
            IntegrityError(
                "INSERT INTO agent_session_event_log ...",
                {},
                _FakeDriverError("verletzt Fremdschlüssel-Constraint", sqlstate="23503"),
            ),
        )

        with pytest.raises(IntegrityError):
            await faulty_store.append("s1", [{"type": "user", "uuid": "u1"}])
        assert calls["n"] == 1

    async def test_find_new_session_by_client_key_scans_across_sessions(self, log_store: EventLogStore, db_factory):
        meta = SessionMetaStore(session_factory=db_factory)
        await meta.create("demo", "sdk-a")
        await meta.create("demo", "sdk-b")
        first = build_user_entry([{"type": "text", "text": "hi"}])
        await log_store.append("sdk-a", [first], client_key="ck-new")
        await log_store.append("sdk-b", [build_user_entry([{"type": "text", "text": "other"}])])
        mid = build_user_entry([{"type": "text", "text": "mid"}])
        await log_store.append("sdk-b", [mid], client_key="ck-mid")

        found = await log_store.find_new_session_by_client_key("ck-new", project_name="demo")
        assert found is not None
        session_id, entry = found
        assert session_id == "sdk-a"
        assert entry["seq"] == 0
        assert entry["uuid"] == first["uuid"]

        assert await log_store.find_new_session_by_client_key("ck-mid", project_name="demo") is None
        assert await log_store.find_new_session_by_client_key("ck-unknown", project_name="demo") is None


class TestUserMessageLink:
    """用户消息身份映射：服务端条目 id ↔ SDK transcript entry uuid。"""

    async def test_repeat_record_keeps_first_mapping(self, log_store: EventLogStore):
        await log_store.record_user_message_link("s1", "user-1", "sdk-entry-1")
        await log_store.record_user_message_link("s1", "user-1", "sdk-entry-2")

        assert await log_store.find_user_message_link("s1", "user-1") == "sdk-entry-1"

    async def test_mapping_is_scoped_per_session(self, log_store: EventLogStore):
        await log_store.record_user_message_link("s1", "user-1", "sdk-entry-1")
        await log_store.record_user_message_link("s2", "user-1", "sdk-entry-2")

        assert await log_store.find_user_message_link("s2", "user-1") == "sdk-entry-2"

    async def test_delete_session_drops_mapping(self, log_store: EventLogStore):
        await log_store.append("s1", [{"type": "user", "uuid": "user-1"}])
        await log_store.record_user_message_link("s1", "user-1", "sdk-entry-1")

        await log_store.delete_session("s1")

        assert await log_store.find_user_message_link("s1", "user-1") is None


class TestResolveUserMessageAnchor:
    async def test_plain_user_entry_requires_a_native_mapping(self, log_store: EventLogStore):
        await log_store.append(
            "s1",
            [
                {"type": "user", "content": [{"type": "text", "text": "hi"}], "uuid": "t1"},
                {"type": "assistant", "content": [{"type": "text", "text": "在"}], "uuid": "a1"},
            ],
        )
        service = EventLogService(log_store)

        assert await service.resolve_user_message_anchor("s1", "t1") is None
        assert await service.resolve_user_message_anchor("s1", "user-never-seen") is None
