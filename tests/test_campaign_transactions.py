import json
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from core.background_tasks import BackgroundWork
from services.campaign_service import cull_campaign
from services.chat_history_service import maybe_rollup_character_memory, persist_profile_lines
from services.dialogue import extract_actions_and_judgments, filter_visible_response
from services.file_service import read_json_file
from services.llm_service import LLMService, _post_completion
from services.mission_data import load_mission_state, rewind_missions
from services.mission_service import create_mission, find_active_mission
from services.mission_service_actions import apply_mission_actions
from services.pipe_service import _reap_pending_write
from services.profile_store import commit_generated_profile
from services.query_profiles import regenerate_profile
from services.settings_store import save_settings
from services.utils import (
    build_profile_path,
    normalize_profile_lookup,
    numeric_id,
    sanitize_llm_text,
)


def test_regeneration_keeps_campaign_and_merges_newer_history(runtime, tmp_path):
    profile = runtime.get_character_data("Dusk", id="123", skip_generate=True)
    profile["ConversationHistory"] = ["Drifter: Original turn."]
    runtime.save_character_data("123", profile)
    original_dir = runtime.CHARACTERS_DIR

    def infer(*args, **kwargs):
        latest = read_json_file(build_profile_path(original_dir, "123"))
        latest.update(Name="Dawn", Relation=7, ConversationHistory=["Drifter: Newer turn."])
        runtime.save_character_data("123", latest)
        (tmp_path / "campaigns" / "Other" / "characters").mkdir(parents=True)
        assert runtime.switch_campaign("Other")
        return json.dumps({"Personality": "Updated voice."})

    runtime.call_llm.side_effect = infer
    payload, status = regenerate_profile(runtime, {"sid": "123"})
    assert status == 200 and payload["status"] == "ok"
    saved = read_json_file(build_profile_path(original_dir, "123"))
    assert saved["Name"] == "Dawn" and saved["Relation"] == 7
    assert saved["ConversationHistory"] == ["Drifter: Newer turn."]
    assert saved["Personality"] == "Updated voice."
    assert not Path(build_profile_path(runtime.CHARACTERS_DIR, "123")).exists()


def test_earlier_generation_cannot_overwrite_newer_generation(runtime):
    original = runtime.get_character_data("Dusk", id="123", skip_generate=True)
    commit_generated_profile(
        runtime.CHARACTERS_DIR, "123", {"Personality": "New"}, original, runtime.save_character_data
    )
    with pytest.raises(ValueError, match="changed during generation"):
        commit_generated_profile(
            runtime.CHARACTERS_DIR,
            "123",
            {"Personality": "Old"},
            original,
            runtime.save_character_data,
        )
    assert read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "123"))["Personality"] == "New"


@pytest.mark.parametrize("body", ["{broken", "[]", "null"])
def test_corrupt_profile_is_not_replaced_with_seed(runtime, body):
    path = Path(build_profile_path(runtime.CHARACTERS_DIR, "123"))
    path.write_text(body)
    with pytest.raises(ValueError):
        runtime.get_character_data("Dusk", id="123")
    assert path.read_text() == body


def test_regeneration_reports_failed_save(runtime, monkeypatch):
    profile = runtime.get_character_data("Dusk", id="123", skip_generate=True)
    profile["ConversationHistory"] = ["Drifter: Hi."]
    runtime.save_character_data("123", profile)
    monkeypatch.setattr("services.file_service.os.replace", Mock(side_effect=OSError("disk full")))
    payload, status = regenerate_profile(runtime, {"sid": "123"})
    assert status == 500 and payload["status"] == "error"
    assert "disk full" in payload["message"]


def test_settings_write_failure_is_not_reported_as_success(tmp_path, monkeypatch):
    monkeypatch.setattr("services.settings_store.INI_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("services.file_service.os.replace", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        save_settings({"language": "English"})


def test_missions_use_serial_across_rename_and_same_name_collisions(runtime):
    first = create_mission(
        runtime.get_campaign_dir,
        "Trader",
        {"ID": "1", "Job": "Trader"},
        requested_items=[{"name": "Bread", "count": 1}],
        player_context=runtime.PLAYER_CONTEXT,
    )
    second = create_mission(
        runtime.get_campaign_dir,
        "Trader",
        {"ID": "2", "Job": "Trader"},
        requested_items=[{"name": "Bread", "count": 1}],
        player_context=runtime.PLAYER_CONTEXT,
    )
    state = load_mission_state(runtime.get_campaign_dir)
    assert find_active_mission(state, "Renamed Trader", "1")["id"] == first["id"]
    assert find_active_mission(state, "Trader|2")["id"] == second["id"]
    assert find_active_mission(state, "Trader|3") is None
    assert find_active_mission(state, "Trader") is None


def test_serial_lookup_does_not_adopt_an_old_name_only_mission():
    state = {
        "missions": [{"giver_name": "Trader", "giver_storage_id": "Trader", "status": "active"}]
    }
    assert find_active_mission(state, "Trader|1") is None
    assert state["missions"][0]["giver_storage_id"] == "Trader"


def test_same_day_rewind_restores_mission_progress_and_invalidates_work(runtime):
    profile = runtime.get_character_data("Dusk", {"job": "Trader"}, id="123", skip_generate=True)
    runtime.PLAYER_CONTEXT.update(hour=10, inventory=[{"name": "Bread", "count": 1}])
    mission = create_mission(
        runtime.get_campaign_dir,
        "Dusk",
        profile,
        requested_items=[{"name": "Bread", "count": 1}],
        rewards={"cats": 10},
        player_context=runtime.PLAYER_CONTEXT,
    )
    runtime.PLAYER_CONTEXT["hour"] = 12
    actions, result = apply_mission_actions(
        runtime.get_campaign_dir, "Dusk", profile, ["[UPDATE_MISSION]"], runtime.PLAYER_CONTEXT
    )
    assert actions and result["rewards_granted"]
    old_request = runtime.snapshot()
    runtime.PLAYER_CONTEXT["hour"] = 11
    assert cull_campaign(runtime) == ({"status": "ok"}, 200)
    rewound = load_mission_state(runtime.get_campaign_dir)["missions"][0]
    assert rewound["id"] == mission["id"]
    assert rewound["status"] == "active" and not rewound["reward_claimed"]
    assert rewound["requested_items"][0]["delivered"] == 0
    with pytest.raises(ValueError, match="rewound"):
        old_request.save_character_data("123", profile)


def test_rewind_discards_future_memories_and_only_future_relation_deltas(runtime):
    profile = runtime.get_character_data("Dusk", id="123", skip_generate=True)
    runtime.PLAYER_CONTEXT["hour"] = 10
    persist_profile_lines(runtime, "123", profile, ["[Day 1, 10:00] Dusk: Past."], relation_delta=2)
    runtime.PLAYER_CONTEXT["hour"] = 12
    persist_profile_lines(
        runtime, "123", profile, ["[Day 1, 12:00] Dusk: Future."], relation_delta=3
    )
    profile["memories"] = {"summary_bullets": ["Future information"], "summary_cursor": 2}
    runtime.save_character_data("123", profile)
    runtime.PLAYER_CONTEXT["hour"] = 11
    cull_campaign(runtime)
    saved = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "123"))
    assert saved["Relation"] == 2
    assert saved["ConversationHistory"] == ["[Day 1, 10:00] Dusk: Past."]
    assert not saved.get("memories")


def test_cull_during_regeneration_does_not_restore_future_profile(runtime):
    profile = runtime.get_character_data("Dusk", id="123", skip_generate=True)
    profile["ConversationHistory"] = ["[Day 2, 10:00] Drifter: Future."]
    runtime.save_character_data("123", profile)

    def infer(*args, **kwargs):
        cull_campaign(runtime)
        return '{"Personality": "I remember the future."}'

    runtime.call_llm.side_effect = infer
    _, status = regenerate_profile(runtime, {"sid": "123"})
    assert status == 500
    saved = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "123"))
    assert saved["ConversationHistory"] == []
    assert saved["Personality"] != "I remember the future."


def test_cull_refuses_missions_without_current_checkpoints():
    with pytest.raises(ValueError, match="new campaign"):
        rewind_missions({"missions": [{"id": "old", "created_day": 1}]}, 1440)


@pytest.mark.parametrize(
    "text",
    [
        'He said "[ATTACK]".',
        '"[ATTACK]"',
        "`[ATTACK]`",
        "Use [ATTACK] when you mean it.",
        "“I said [ATTACK]”",
        "[looks away]",
    ],
)
def test_quoted_or_discussed_tags_remain_speech(text):
    actions, _, attributed = extract_actions_and_judgments(text, "talk", {}, "Dusk")
    assert actions == attributed == []
    assert filter_visible_response(
        text, "talk", ["Dusk"], "Player", "Dusk", {}
    ) == sanitize_llm_text(text)


def test_only_final_unquoted_action_executes():
    text = 'He said "[ATTACK]". I will wait. [TASK: IDLE]'
    actions, _, _ = extract_actions_and_judgments(text, "talk", {}, "Dusk")
    assert actions == ["[TASK: IDLE]"]
    assert "[ATTACK]" in filter_visible_response(text, "talk", ["Dusk"], "Player", "Dusk", {})


@pytest.mark.parametrize("request_type", ["npc_profile", "npc_profile_regen", "npc_memory_summary"])
def test_background_model_prompts_are_budgeted(request_type, monkeypatch):
    post = Mock(return_value=(200, b'{"choices": []}'))
    monkeypatch.setattr("services.llm_service._post_completion", post)
    LLMService().call_llm(
        [{"role": "user", "content": "x" * 30000}],
        "local",
        {"local": {"provider": "local", "model": "local", "ctx_size": 4096}},
        {"local": {"base_url": "http://localhost:8080/v1"}},
        request_type=request_type,
    )
    payload = post.call_args.args[2]
    assert sum(len(m["content"].encode()) + 32 for m in payload["messages"]) <= (
        4096 - payload["max_tokens"] - 256
    )


def test_http_transport_applies_remaining_deadline_to_each_read(monkeypatch):
    connection, response = Mock(), Mock()
    connection.getresponse.return_value = response
    response.status = 200
    response.isclosed.return_value = False
    clock = [0.0]

    def read(_size):
        clock[0] += 4
        return b"x"

    response.read1.side_effect = read
    monkeypatch.setattr(
        "services.llm_service.http.client.HTTPConnection", Mock(return_value=connection)
    )
    monkeypatch.setattr("services.llm_service.time.monotonic", lambda: clock[0])
    with pytest.raises(TimeoutError):
        _post_completion("http://localhost/v1/chat/completions", {}, {}, (1, 5))
    assert connection.sock.settimeout.call_args.args[0] == 2
    connection.close.assert_called_once()
    response.close.assert_called_once()


def test_pending_pipe_cancellation_retains_only_one_buffer_until_signaled(monkeypatch):
    import services.pipe_service as pipe

    kernel = Mock()
    pending = (kernel, "handle", "event", object(), b"payload", object())
    monkeypatch.setattr(pipe, "_PIPE_PENDING", pending)
    kernel.WaitForSingleObject.return_value = 258
    assert not _reap_pending_write()
    assert pipe._PIPE_PENDING is pending
    kernel.CloseHandle.assert_not_called()
    kernel.WaitForSingleObject.return_value = 0
    assert _reap_pending_write()
    assert pipe._PIPE_PENDING is None
    assert kernel.CloseHandle.call_count == 2


def test_worker_continuation_yields_to_other_npcs():
    worker = BackgroundWork()
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def continuation():
        calls.append("continuation")
        finished.set()

    def first():
        entered.set()
        assert release.wait(3)
        calls.append("first")
        return continuation

    try:
        worker.submit("first", first)
        assert entered.wait(2)
        worker.submit("other", lambda: calls.append("other"))
    finally:
        release.set()
    assert finished.wait(3)
    assert calls == ["first", "other", "continuation"]


def test_memory_rollup_does_not_process_entire_backlog_in_one_turn(runtime):
    profile = {"Race": "Greenlander", "ConversationHistory": [f"Dusk: Line {i}" for i in range(80)]}
    runtime.call_llm.return_value = '{"SummaryBullet": "One chunk."}'
    assert maybe_rollup_character_memory(runtime, "Dusk", profile)
    assert runtime.call_llm.call_count == 1
    assert 0 < profile["memories"]["summary_cursor"] < 72


@pytest.mark.parametrize("token", ["Dusk|hand_123", "Dusk|npc_123", "Dusk|123"])
def test_identity_normalization_has_one_prefix_rule(token):
    assert normalize_profile_lookup(token) == ("Dusk", "123")
    assert numeric_id(token) == "123"


def test_world_observations_survive_save_and_reload(runtime):
    from services.world_state_service import load_world_state, save_world_state

    state = {"observations": [{"type": "DEATH", "actor": "Dusk", "day": 1}]}
    save_world_state(runtime.get_campaign_dir, state)
    assert load_world_state(runtime.get_campaign_dir)["observations"] == state["observations"]


def test_campaign_reload_rebuilds_interactions_without_importing_root_data(runtime, tmp_path):
    from core.initialization import init_server_state

    profile = runtime.get_character_data("Dusk", id="123", skip_generate=True)
    profile["ConversationHistory"] = ["Drifter: Hello."]
    runtime.save_character_data("123", profile)
    runtime.INTERACTIONS_INDEX.clear()
    (tmp_path / "logs").mkdir()
    old_log = tmp_path / "logs" / "global_events.log"
    old_log.write_text("[Day 1, 10:00] [DEATH] Dusk -> Drifter: old campaign\n")
    init_server_state(runtime)
    assert runtime.INTERACTIONS_INDEX == {"123"}
    assert runtime.EVENT_HISTORY == []
    assert old_log.exists()


def test_corrupt_campaign_history_aborts_loading(runtime):
    from core.initialization import load_campaign_config

    path = Path(runtime.get_campaign_dir()) / "event_history.json"
    path.write_text("{broken")
    with pytest.raises(ValueError):
        load_campaign_config(runtime)
    assert path.read_text() == "{broken"


def test_fenced_examples_cannot_execute_actions():
    text = "```example\nDusk: [ATTACK]\n```\nDusk: I will wait. [TASK: IDLE]"
    actions, _, _ = extract_actions_and_judgments(text, "talk", {}, "Dusk")
    assert actions == ["[TASK: IDLE]"]
    assert filter_visible_response(text, "talk", ["Dusk"], "Player", "Dusk", {}) == "I will wait."


def test_section_budget_is_respected_when_minimums_exceed_budget():
    from services.prompt_policy import budget_prompt_sections

    result = budget_prompt_sections(
        [
            {"name": "identity", "text": "a" * 100, "min_chars": 100, "trim_priority": 1},
            {"name": "history", "text": "b" * 100, "min_chars": 100, "trim_priority": 2},
        ],
        100,
    )
    assert result == {"identity": "a" * 100, "history": ""}
