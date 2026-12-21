from server.routers.system.system_config import SystemConfigPatchRequest


def test_legacy_runtime_settings_are_ignored_without_dropping_supported_fields():
    patch = SystemConfigPatchRequest.model_validate_json(
        '{"agent_session_cleanup_delay_seconds":"old","agent_max_concurrent_sessions":2,'
        '"idle_timeout":60,"max_concurrent_sessions":5,"video_poll_timeout_seconds":3600}'
    )
    assert patch.model_dump(exclude_unset=True) == {"video_poll_timeout_seconds": 3600}
