import socket

import pytest

from server import desktop_entry as entry


@pytest.mark.local_port
def test_prefers_available_port_and_falls_back_on_conflict():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        preferred = free.getsockname()[1]
    first, port = entry.bind_loopback_socket(preferred_port=preferred)
    with first:
        assert port == preferred
        first.listen()
        second, fallback = entry.bind_loopback_socket(preferred_port=port)
        with second:
            assert fallback > 0
            assert fallback != port
            assert second.getsockname() == ("127.0.0.1", fallback)
