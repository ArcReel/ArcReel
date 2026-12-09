import io
import logging

import httpx2
from mcp.server.mcpserver.exceptions import UnexpectedToolError

from lib.infra.logging_config import _HANDLER_ATTR, setup_logging


class TestSetupLogging:
    def test_sets_root_level(self):
        setup_logging(level="DEBUG")
        assert logging.getLogger().level == logging.DEBUG

    def test_default_level_is_info(self):
        setup_logging()
        assert logging.getLogger().level == logging.INFO

    def test_adds_handler_to_root(self):
        setup_logging()
        root = logging.getLogger()
        assert any(getattr(h, _HANDLER_ATTR, False) for h in root.handlers)

    def test_log_format_contains_level_and_name(self):
        setup_logging(level="INFO")
        root = logging.getLogger()
        our_handler = next(h for h in root.handlers if getattr(h, _HANDLER_ATTR, False))
        formatter = our_handler.formatter
        record = logging.LogRecord(
            name="test.module",
            level=logging.INFO,
            pathname="test.py",
            lineno=1,
            msg="hello world",
            args=(),
            exc_info=None,
        )
        formatted = formatter.format(record)
        assert "INFO" in formatted
        assert "test.module" in formatted
        assert "hello world" in formatted

    def test_env_variable_override(self, monkeypatch):
        monkeypatch.setenv("LOG_LEVEL", "WARNING")
        setup_logging()
        assert logging.getLogger().level == logging.WARNING

    def test_idempotent_no_duplicate_handlers(self):
        setup_logging()
        setup_logging()
        root = logging.getLogger()
        our_handlers = [h for h in root.handlers if getattr(h, _HANDLER_ATTR, False)]
        assert len(our_handlers) == 1

    def test_httpx_request_log_drops_signed_query(self, caplog):
        setup_logging()
        httpx_logger = logging.getLogger("httpx2")
        filter_count = len(httpx_logger.filters)
        setup_logging()
        assert len(httpx_logger.filters) == filter_count
        url = httpx2.URL("https://assets.example/a.png?X-Tos-Signature=TEST-SIGNATURE")
        with caplog.at_level(logging.INFO, logger="httpx2"):
            httpx_logger.info('HTTP Request: %s %s "%s %d %s"', "GET", url, "HTTP/1.1", 200, "OK")
        assert "https://assets.example/a.png" in caplog.text
        assert "TEST-SIGNATURE" not in caplog.text

    def test_mcp_exception_log_redacts_secrets_in_chained_traceback(self):
        setup_logging(file=False)
        root = logging.getLogger()
        our_handler = next(h for h in root.handlers if getattr(h, _HANDLER_ATTR, False))
        assert isinstance(our_handler, logging.StreamHandler)
        buf = io.StringIO()
        previous_stream = our_handler.setStream(buf)
        mcp_logger = logging.getLogger("mcp.server.mcpserver.server")
        try:
            try:
                try:
                    raise RuntimeError("boom token=sk-secret-999 path=/srv/arcreel/private.db")
                except RuntimeError as exc:
                    raise UnexpectedToolError("Error executing tool demo") from exc
            except UnexpectedToolError:
                mcp_logger.exception("Tool %r raised an unexpected exception", "demo")
        finally:
            our_handler.setStream(previous_stream)

        output = buf.getvalue()
        assert "UnexpectedToolError: Error executing tool demo" in output
        assert "sk-secret-999" not in output
        assert "token=••••" in output

    def teardown_method(self):
        """每个测试后清理 root logger handlers。"""
        root = logging.getLogger()
        root.handlers = [h for h in root.handlers if not getattr(h, _HANDLER_ATTR, False)]
        root.setLevel(logging.WARNING)
