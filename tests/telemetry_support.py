from collections import deque
from contextlib import contextmanager

import pytest

from lib.telemetry.client import McpToolAggregator, UsageAggregator, telemetry


@contextmanager
def capture_telemetry():
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(telemetry, "_enabled", True)
        patch.setattr(telemetry, "_queue", deque())
        patch.setattr(telemetry, "_mcp", McpToolAggregator())
        patch.setattr(telemetry, "_usage", UsageAggregator())
        yield
