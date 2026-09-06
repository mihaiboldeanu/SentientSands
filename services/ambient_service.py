"""Ambient dialogue uses the same profile, speaker and history boundaries as chat."""

import logging
from dataclasses import dataclass

from config import AMBIENT_CONFIG
from services.chat_history_service import persist_profile_lines
from services.dialogue import dialogue_lines, split_dialogue_actions
from services.file_service import FILE_IO_LOCK
from services.identity_resolver_service import can_join_group_interaction
from services.live_context_service import context_numeric_id
from services.prompt_service import build_system_prompt
from services.utils import dedupe_preserve_latest, sanitize_llm_text
from services.world_places import collect_relevant_factions


@dataclass(frozen=True)
class AmbientNpc:
    name: str
    npc_id: str | None
    context: dict

    @property
    def key(self):
        return f"{self.name}|{self.npc_id}" if self.npc_id else self.name


def _normalize_npcs(raw_npcs):
    result, seen = [], set()
    for raw in raw_npcs if isinstance(raw_npcs, list) else []:
        context = raw if isinstance(raw, dict) else {"name": raw} if isinstance(raw, str) else {}
        name = str(context.get("name") or "").strip()
        if not name or not can_join_group_interaction(name, context.get("race", "")):
            continue
        if context.get("character_state") in {"dead", "unconscious"}:
            continue
        npc = AmbientNpc(name, context_numeric_id(context), context)
        if npc.key not in seen:
            result.append(npc)
            seen.add(npc.key)
        if len(result) >= AMBIENT_CONFIG["max_npcs"]:
            break
    return result


def handle_ambient_event(server, data):
    if not isinstance(data, dict):
        return {"status": "error"}, 400
    server = server.snapshot()
    if not server.load_settings().get("enable_ambient", True):
        return {"status": "ignore"}, 200
    npcs = _normalize_npcs(data.get("npcs"))
    if len(npcs) < 2:
        return {"status": "ignore"}, 200
    player = str(data.get("player") or AMBIENT_CONFIG["default_player_name"])
    profiles, descriptions, history = {}, [], []
    for npc in npcs:
        profile = server.get_character_data(
            npc.name, npc.context, id=npc.npc_id, skip_generate=True
        )
        profiles[npc.key] = profile
        descriptions.append(
            f"{npc.key} ({profile.get('Faction', 'Unknown')}): "
            f"{profile.get('Personality', '')} {profile.get('SpeechQuirks', '')}"
        )
        history.extend(profile.get("ConversationHistory", [])[-10:])
    system, world = build_system_prompt(
        player,
        server.load_prompt_component,
        server.load_settings,
        server.get_campaign_dir,
        server.EVENT_HISTORY,
        server.PLAYER_CONTEXT,
        geography_data=server.GEOGRAPHY_DATA,
        world_state=server.WORLD_STATE,
        mode="ambient",
        include_action_tags=False,
        relevant_factions=collect_relevant_factions(server.PLAYER_CONTEXT, profiles.values()),
    )
    template = server.load_prompt_component("prompt_ambient_dialogue.txt", "")
    prompt = template.format(
        system_prompt=system + "\n" + world,
        char_profiles="\n".join(descriptions),
        history_block="\n".join(dedupe_preserve_latest(history)[-20:]),
    )
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": "Continue a short conversation between nearby NPCs."},
    ]
    content = server.call_llm(messages, request_type="npc_ambient")
    if not content:
        return {"status": "none"}, 200
    with FILE_IO_LOCK:
        server.check_revision()
        lines, stored = [], {}
        for line in dialogue_lines(content, "", list(profiles), player, strict=True):
            text = sanitize_llm_text(split_dialogue_actions(line.text)[0]).strip()
            if text:
                lines.append(f"{line.speaker}: {text}")
                stored.setdefault(line.speaker, []).append(
                    f"{server.get_current_time_prefix()}{line.speaker}: {text}"
                )
                server.record_event_to_history(
                    "BANTER",
                    line.speaker,
                    "Nearby",
                    text,
                    actor_faction=profiles[line.speaker].get("Faction", "None"),
                )
        for speaker, entries in stored.items():
            profile = profiles[speaker]
            persist_profile_lines(server, profile["ID"], profile, entries)
        logging.info("AMBIENT: %d lines", len(lines))
        return {"status": "ok", "text": "\n".join(lines)}, 200
