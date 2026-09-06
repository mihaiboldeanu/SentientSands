from pathlib import Path
from unittest.mock import Mock

import pytest

from core.runtime_context import RuntimeDependencies, ServerRuntime
from services.llm_service import LLMService


@pytest.fixture
def runtime(tmp_path):
    settings = {"enable_ambient": True, "language": "English", "global_events_count": 5}
    deps = RuntimeDependencies(
        CAMPAIGNS_DIR=str(tmp_path / "campaigns"),
        KENSHI_MOD_DIR=str(tmp_path),
        TEMPLATES_DIR=str(Path("data/templates").resolve()),
        push_generic_names_to_dll_service=Mock(),
        send_to_pipe=Mock(),
        save_settings_raw=Mock(),
        get_config_radii=lambda: (50, 100, 200),
        load_settings=lambda: dict(settings),
        save_settings=Mock(),
    )
    server = ServerRuntime(
        LLMService(),
        {"current_model": "stub", "current_campaign": "Default"},
        str(tmp_path),
        deps,
    )
    campaign = tmp_path / "campaigns" / "Default"
    (campaign / "characters").mkdir(parents=True)
    server.CHARACTERS_DIR = str(campaign / "characters")
    server.PLAYER_CONTEXT = {"faction": "Nameless", "day": 1, "hour": 10}
    server.MODELS_CONFIG = {"stub": {"provider": "stub", "model": "stub"}}
    server.background.submit = Mock(return_value=True)
    server.call_llm = Mock(return_value="Guard: Leave me alone.")
    return server
