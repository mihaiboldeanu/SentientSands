"""Exercise the real service boundaries with disk saves and a stubbed model only."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from core.background_tasks import BackgroundWork
from services.ambient_service import handle_ambient_event
from services.campaign_service import reset_server_state
from services.chat_history_service import persist_profile_lines
from services.chat_service import _parse_chat_request, handle_chat_request
from services.dialogue import (
    dialogue_lines,
    extract_actions_and_judgments,
    filter_visible_response,
)
from services.file_service import read_json_file, write_json_file
from services.identity_resolver_service import resolve_profile_context
from services.live_context_service import lookup_live_context, upsert_live_context
from services.llm_service import LLMService, robust_json_parse
from services.mission_data import load_mission_state
from services.mission_service import grant_mission_for_npc
from services.pipe_service import send_to_pipe, write_pipe_message
from services.profile_generation_service import get_character_data
from services.prompt_policy import build_action_guidance, fit_messages
from services.utils import build_profile_path, trim_history


def test_real_profile_prompt_generation(runtime):
    runtime.call_llm.return_value = json.dumps(
        {
            "Personality": "Patient and observant.",
            "Backstory": "Worked the gates of Stack.",
            "SpeechQuirks": "Short sentences.",
        }
    )
    generated = runtime.generate_character_profile(
        "Dusk", {"race": "Greenlander", "faction": "Holy Nation", "job": "Guard"}
    )
    assert generated["Personality"] == "Patient and observant."
    assert generated.get("_profile_source") != "fallback"
    assert runtime.call_llm.call_args.kwargs["request_type"] == "npc_profile"
    assert "REQUIRED JSON KEYS" in runtime.call_llm.call_args.args[0][0]["content"]


def test_generation_merges_voice_into_latest_saved_identity(runtime):
    def generate(*args, **kwargs):
        latest = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "123"))
        latest.update(
            Name="New Name",
            Faction="New Faction",
            Relation=17,
            ConversationHistory=["Drifter: A new turn."],
            CustomField="keep",
        )
        runtime.save_character_data("123", latest)
        return {"Name": "Wrong", "Faction": "Wrong", "Personality": "Fresh voice."}

    result = get_character_data(
        "Dusk",
        {"race": "Greenlander", "faction": "Holy Nation"},
        "123",
        False,
        {},
        {},
        runtime.CHARACTERS_DIR,
        threading.Lock(),
        {},
        {},
        generate,
        runtime.save_character_data,
        runtime.should_save_profile,
    )
    assert result["Name"] == "New Name"
    assert result["Faction"] == "New Faction"
    assert result["Relation"] == 17
    assert result["ConversationHistory"] == ["Drifter: A new turn."]
    assert result["CustomField"] == "keep"
    assert result["Personality"] == "Fresh voice."


def test_profile_worker_keeps_original_campaign(runtime, tmp_path):
    runtime.background = BackgroundWork()
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def generate(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return json.dumps({"Personality": "Generated after switching saves."})

    runtime.call_llm.side_effect = generate
    old_dir = runtime.CHARACTERS_DIR
    try:
        profile = runtime.get_character_data("Dusk", {"race": "Greenlander"}, id="123")
        assert profile["ID"] == "123"
        assert started.wait(2)
        new_campaign = tmp_path / "campaigns" / "Other"
        (new_campaign / "characters").mkdir(parents=True)
        assert runtime.switch_campaign("Other")
        assert runtime.background.submit(("barrier",), finished.set)
    finally:
        release.set()
    assert finished.wait(3)
    saved = read_json_file(build_profile_path(old_dir, "123"))
    assert saved["Personality"] == "Generated after switching saves."
    assert not Path(build_profile_path(runtime.CHARACTERS_DIR, "123")).exists()


def test_snapshot_shares_campaign_context_but_captures_player_time(runtime):
    captured = runtime.snapshot()
    captured.LIVE_CONTEXTS["123"] = {"id": "123", "name": "Dusk"}
    captured.WORLD_STATE["test"] = True
    runtime.PLAYER_CONTEXT["day"] = 2
    assert runtime.LIVE_CONTEXTS["123"]["name"] == "Dusk"
    assert runtime.WORLD_STATE["test"] is True
    assert captured.PLAYER_CONTEXT["day"] == 1


def test_background_coalesces_pending_work_and_recovers_after_failure():
    worker = BackgroundWork()
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def work():
        entered.set()
        assert release.wait(3)
        calls.append(1)
        raise ValueError("simulated provider failure")

    try:
        assert worker.submit(("NPC",), work)
        assert entered.wait(2)
        assert not worker.submit(("NPC",), work)
        assert worker.submit(("next",), finished.set)
    finally:
        release.set()
    assert finished.wait(3)
    assert calls == [1]


def test_concurrent_history_preserves_persona_and_adds_each_judgment_once(runtime):
    original = runtime.get_character_data("Dusk", id="123", skip_generate=True)
    upgraded = dict(original, Personality="Upgraded while chat was running.")
    runtime.save_character_data("123", upgraded)

    def append(index):
        stale = dict(original, Relation=1)
        persist_profile_lines(runtime, "123", stale, [f"Dusk: Turn {index}"], relation_delta=1)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(append, range(12)))
    saved = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "123"))
    assert saved["Personality"] == upgraded["Personality"]
    assert saved["Relation"] == 12
    assert len(set(saved["ConversationHistory"])) == 12


def test_first_history_save_does_not_double_judgment(runtime):
    profile = {"ID": "123", "Name": "Dusk", "ProfileTier": "seed", "Relation": 3}
    persist_profile_lines(runtime, "123", profile, ["Dusk: Fine."], relation_delta=3)
    assert profile["Relation"] == 3


def test_concurrent_runtime_events_reach_same_campaign_save(runtime):
    owners = [runtime.snapshot() for _ in range(12)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda pair: pair[1].record_event_to_history(
                    "CHAT", "Dusk", f"Listener {pair[0]}", f"Turn {pair[0]}"
                ),
                enumerate(owners),
            )
        )
    stored = read_json_file(Path(runtime.get_campaign_dir()) / "event_history.json")
    assert len(stored) == len(runtime.EVENT_HISTORY) == 12
    assert set(stored) == set(runtime.EVENT_HISTORY)


def test_history_trim_moves_summary_cursor():
    profile = {
        "ConversationHistory": [str(i) for i in range(10)],
        "memories": {"summary_cursor": 8},
    }
    trim_history(profile, 5)
    assert profile["ConversationHistory"] == ["5", "6", "7", "8", "9"]
    assert profile["memories"]["summary_cursor"] == 3


def test_failed_atomic_replace_preserves_file_and_cleans_temp(tmp_path, monkeypatch):
    path = tmp_path / "save.json"
    path.write_text('{"original": true}')
    monkeypatch.setattr("services.file_service.os.replace", Mock(side_effect=OSError("disk")))
    with pytest.raises(OSError):
        write_json_file(path, {"original": False})
    assert read_json_file(path) == {"original": True}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["save.json"]


def test_concurrent_mission_grants_create_one_mission(runtime):
    profile = {"Name": "Trader", "Job": "Trader", "Faction": "United Cities"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda _: grant_mission_for_npc(runtime.get_campaign_dir, "Trader", profile),
                range(8),
            )
        )
    assert all(results)
    assert len({result["id"] for result in results}) == 1
    assert len(load_mission_state(runtime.get_campaign_dir)["missions"]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "I cannot leave my post.",
        'Here is what I said: "No."',
        "Listen: stay close.",
        "*Growls*",
    ],
)
def test_spoken_text_is_not_censored(text):
    assert filter_visible_response(text, "talk", ["Guard"], "Drifter", "Guard", {}) == text


def test_duplicate_speaker_names_require_exact_serials():
    lines = list(
        dialogue_lines(
            "Guard|1: First.\nGuard: Ambiguous.\nGuard|2: Second.\nGhost: Invented.",
            "Guard|1",
            ["Guard|1", "Guard|2"],
            strict=True,
        )
    )
    assert [(line.speaker, line.text) for line in lines] == [
        ("Guard|1", "First."),
        ("Guard|2", "Second."),
    ]


def test_player_and_other_speakers_cannot_act_in_direct_chat():
    actions, judgments, attributed = extract_actions_and_judgments(
        "Drifter: [GIVE_CATS: 500]\nBeep: [ATTACK]\nGuard: [TASK: IDLE]",
        "talk",
        {},
        "Guard",
        ["Guard", "Beep"],
        "Drifter",
    )
    assert actions == ["[TASK: IDLE]"]
    assert attributed == []
    assert judgments == {"Guard": 0}


def test_crowd_actions_are_attributed_once():
    actions, _, attributed = extract_actions_and_judgments(
        "Guard|1: [GIVE_CATS: 5]\nGuard|2: [TASK: IDLE]",
        "yell",
        {},
        "Guard|1",
        ["Guard|1", "Guard|2"],
    )
    assert actions == []
    assert len(attributed) == 2
    assert attributed[0].startswith("Guard|1:")
    assert attributed[1].startswith("Guard|2:")


def test_live_context_explicit_miss_never_uses_same_name():
    contexts = {}
    upsert_live_context(contexts, "Guard", {"id": "1", "race": "Shek"})
    upsert_live_context(contexts, "Guard", {"serial": "hand_2", "race": "Greenlander"})
    assert lookup_live_context(contexts, "Guard", id="1")["race"] == "Shek"
    assert lookup_live_context(contexts, "Guard", id="2")["race"] == "Greenlander"
    assert lookup_live_context(contexts, "Guard", id="3") == {}
    assert lookup_live_context(contexts, "Guard") == {}


def test_profile_context_prefers_incoming_serial_over_same_name_cache():
    contexts = {"Guard|1": {"id": "1", "race": "Shek"}}
    profile = resolve_profile_context("Guard", {"serial": "hand_2"}, contexts)
    assert profile["id"] == "2"
    assert profile["race"] != "Shek"


def test_reset_uses_runtime_index_dependency(runtime):
    runtime.load_configs = Mock()
    runtime.update_world_index = Mock()
    payload, status = reset_server_state(runtime)
    assert status == 200
    assert "Complete" in payload
    runtime.update_world_index.assert_called_once_with()


@pytest.mark.parametrize(
    "field,value",
    [
        ("mode", []),
        ("player", 12),
        ("npcs", {}),
        ("nearby", 4),
        ("message", {}),
    ],
)
def test_invalid_chat_fields_return_existing_error_shape(runtime, field, value):
    payload, status = handle_chat_request(runtime, {"npc": "Dusk", "message": "Hi", field: value})
    assert status == 400
    assert isinstance(payload["text"], str)
    assert payload["actions"] == []


def test_token_speaker_header_is_recognized_in_direct_chat(runtime):
    runtime.call_llm.return_value = "Dusk|123: Hold here. [TASK: IDLE]"
    payload, status = handle_chat_request(runtime, {"npc": "Dusk|123", "message": "Wait?"})
    assert status == 200
    assert payload == {"text": "Hold here.", "actions": ["[TASK: IDLE]"]}


def test_crowd_response_targets_two_actual_npcs_once(runtime):
    runtime.call_llm.return_value = "Guard|1: Here. [GIVE_CATS: 5]\nGuard|2: Wait. [TASK: IDLE]"
    payload, status = handle_chat_request(
        runtime,
        {
            "npc": "Guard|1",
            "message": "Hey!",
            "mode": "yell",
            "player": "Drifter",
            "nearby": [
                {"name": "Guard", "id": "1", "dist": "3", "race": "Greenlander"},
                {"name": "Guard", "id": "2", "dist": "4", "race": "Greenlander"},
            ],
        },
    )
    assert status == 200
    assert payload["text"] == "Guard|1: Here.\nGuard|2: Wait."
    assert len(payload["actions"]) == 2
    assert payload["actions"][0].startswith("Guard|1:")
    assert payload["actions"][1] == "Guard|2: [TASK: IDLE]"


def test_chat_request_preserves_primary_serial_among_duplicate_names(runtime):
    request, error = _parse_chat_request(
        runtime,
        {
            "npc": "Guard|1",
            "npcs": ["Guard|2", "Guard|1"],
            "message": "Hey!",
            "mode": "yell",
            "nearby": [
                {"name": "Guard", "id": "1", "dist": 3},
                {"name": "Guard", "id": "2", "dist": 4},
            ],
        },
    )
    assert error is None
    assert request.primary_npc == "Guard|1"
    assert request.primary_id == "1"
    assert {npc["name"] for npc in request.nearby_data} == {"Guard|1", "Guard|2"}


def test_colon_dialogue_has_correct_dll_header_and_saved_speaker(runtime):
    runtime.call_llm.return_value = "Listen: stay close."
    payload, status = handle_chat_request(
        runtime,
        {
            "npc": "Dusk|123",
            "player": "Drifter",
            "message": "Where now?",
            "mode": "talk",
            "context": {"race": "Greenlander"},
        },
    )
    assert status == 200
    assert payload["text"] == "Dusk|123: Listen: stay close."
    saved = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "123"))
    assert any("Dusk: Listen: stay close." in line for line in saved["ConversationHistory"])


def test_ambient_keeps_same_name_npcs_distinct_and_ignores_invented_speaker(runtime):
    runtime.call_llm.return_value = (
        "Guard|1: First. [ATTACK]\nGuard|2: Second.\nGhost|3: Imaginary."
    )
    payload, status = handle_ambient_event(
        runtime,
        {
            "npcs": [
                {"name": "Guard", "id": "1", "race": "Greenlander"},
                {"name": "Guard", "id": "2", "race": "Greenlander"},
            ]
        },
    )
    assert status == 200
    assert payload["text"] == "Guard|1: First.\nGuard|2: Second."
    first = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "1"))
    second = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, "2"))
    assert first["ID"] == "1" and second["ID"] == "2"
    assert "First." in first["ConversationHistory"][-1]
    assert "Second." in second["ConversationHistory"][-1]


def test_action_catalog_is_stable_and_supports_game_tasks():
    catalog = build_action_guidance("talk")
    assert "[TASK: IDLE]" in catalog
    assert "GIVE_CATS" in catalog and "TAKE_ITEM" in catalog
    assert "GRANT_MISSION" not in catalog
    assert "GRANT_MISSION" in build_action_guidance("talk", can_offer_mission=True)
    assert build_action_guidance("ambient") == ""


def test_prompt_budget_retains_latest_turn_and_fits_multibyte_text():
    latest = {"role": "user", "content": "Where is the gate?"}
    messages = [
        {"role": "system", "content": "砂" * 5000},
        {"role": "user", "content": "Older question"},
        {"role": "assistant", "content": "Older answer"},
        latest,
    ]
    fitted = fit_messages(messages, context_size=2048, max_tokens=256)
    assert fitted[-1] == latest
    assert sum(len(m["content"].encode()) + 32 for m in fitted) <= 2048 - 256 - 256
    assert messages[0]["content"] == "砂" * 5000


def test_prompt_budget_rejects_oversized_latest_turn():
    with pytest.raises(ValueError):
        fit_messages(
            [{"role": "system", "content": "NPC"}, {"role": "user", "content": "x" * 4096}],
            2048,
            256,
        )


@pytest.mark.parametrize(
    "body",
    [
        "",
        "bad json",
        '{"choices": []}',
        '{"choices": [{"message": {"reasoning_content": "private reasoning"}}]}',
    ],
)
def test_failed_provider_response_returns_none_and_releases_slot(body, monkeypatch):
    monkeypatch.setattr("services.llm_service._post_completion", Mock(return_value=(200, body)))
    service = LLMService(max_concurrency=1)
    assert (
        service.call_llm(
            [{"role": "user", "content": "Hi"}],
            "stub",
            {"stub": {"provider": "local", "model": "stub"}},
            {"local": {"base_url": "http://localhost:8080/v1"}},
        )
        is None
    )
    assert service._llm_semaphore.acquire(blocking=False)
    service._llm_semaphore.release()


def test_provider_json_keeps_escaped_strings_intact(monkeypatch):
    expected = {"Backstory": 'A line\nNext line with "quotes" and https://example.test/a//b'}
    content = json.dumps(expected)
    body = json.dumps({"choices": [{"message": {"content": content}}]})
    monkeypatch.setattr("services.llm_service._post_completion", Mock(return_value=(200, body)))
    result = LLMService().call_llm(
        [{"role": "user", "content": "Generate a profile"}],
        "stub",
        {"stub": {"provider": "local", "model": "stub"}},
        {"local": {"base_url": "http://localhost:8080/v1"}},
    )
    assert robust_json_parse(result) == expected


@pytest.mark.skipif(os.name == "nt", reason="Non-Windows behavior")
def test_pipe_does_not_create_a_regular_file_on_linux(tmp_path):
    path = str(tmp_path / "KenshiPipe")
    assert not write_pipe_message("CMD: test", path)
    assert not send_to_pipe("test", path)
    assert not Path(path).exists()


def test_log_append_merges_with_concurrent_chat_persist(runtime, monkeypatch):
    """Regression: /log must not clobber a chat persist landing mid-handler."""
    from flask import Flask

    import routes.identity_handlers as handlers
    from services.chat_history_service import persist_profile_lines as real_persist

    sid = "Ruka"
    runtime.save_character_data(
        sid, {"ID": sid, "Name": "Ruka", "ConversationHistory": ["[Day 1] baseline"]}
    )
    entered, release = threading.Event(), threading.Event()

    def gated_persist(*args, **kwargs):
        if entered.is_set():
            return real_persist(*args, **kwargs)
        entered.set()
        assert release.wait(5)
        return real_persist(*args, **kwargs)

    monkeypatch.setattr(handlers, "persist_profile_lines", gated_persist)
    errors = []
    app = Flask(__name__)

    def run_log():
        try:
            with app.test_request_context(
                json={"npc": "Ruka", "player": "Drifter", "message": "hello (log)"}
            ):
                handlers.handle_log_dialogue(runtime)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def run_chat_persist():
        assert entered.wait(5)
        profile = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, sid), default={})
        persist_profile_lines(runtime, sid, profile, ["[Day 1] Ruka: reply (chat)"])
        release.set()

    first, second = threading.Thread(target=run_log), threading.Thread(target=run_chat_persist)
    first.start()
    second.start()
    first.join(10)
    second.join(10)
    assert not errors
    history = read_json_file(build_profile_path(runtime.CHARACTERS_DIR, sid)).get(
        "ConversationHistory", []
    )
    assert any("reply (chat)" in line for line in history)
    assert any("hello (log)" in line for line in history)


def test_primary_persist_failure_propagates_instead_of_returning_actions(runtime, monkeypatch):
    runtime.call_llm = Mock(return_value="Ruka: Hello. [ACTION: ATTACK]")

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("services.chat_history_service.persist_profile_lines", boom)
    with pytest.raises(OSError):
        handle_chat_request(
            runtime, {"npc": "Ruka", "message": "hi", "player": "Drifter", "mode": "talk"}
        )


def test_stale_snapshot_world_observation_merges_instead_of_overwriting(runtime):
    from copy import deepcopy

    from services.file_service import write_json_file

    base = {
        "version": 1,
        "important_characters": {"alpha": {}, "beta": {}},
        "faction_leaders": {},
        "character_lifecycles": {},
        "observations": [],
    }
    runtime.WORLD_STATE = deepcopy(base)
    write_json_file(os.path.join(runtime.get_campaign_dir(), "world_state.json"), deepcopy(base))
    old = runtime.snapshot()
    runtime.update_world_state_from_event("DEATH", "X", "Alpha", "Alpha died")
    old.update_world_state_from_event("DEATH", "X", "Beta", "Beta died")
    disk = read_json_file(os.path.join(runtime.get_campaign_dir(), "world_state.json"), default={})
    assert "alpha" in disk["character_lifecycles"]
    assert "beta" in disk["character_lifecycles"]
    # Live memory converges on its next observation via the same reload path.
    runtime.update_world_state_from_event("CHAT", "Drifter", "Alpha", "hi")
    assert "alpha" in runtime.WORLD_STATE["character_lifecycles"]
    assert "beta" in runtime.WORLD_STATE["character_lifecycles"]


def test_event_history_merge_respects_disk_limit(runtime, monkeypatch):
    from config import EVENT_CONFIG

    monkeypatch.setitem(EVENT_CONFIG, "max_history", 2)
    runtime.EVENT_HISTORY = []
    for index in range(5):
        runtime.record_event_to_history("CHAT", "A", "B", f"event {index}")
    disk = read_json_file(
        os.path.join(runtime.get_campaign_dir(), "event_history.json"), default=[]
    )
    assert len(disk) <= 2
    assert len(runtime.EVENT_HISTORY) <= 2
    assert disk == runtime.EVENT_HISTORY
