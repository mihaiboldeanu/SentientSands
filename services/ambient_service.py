import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from config import AMBIENT_CONFIG
from services.conversation_support import append_history_line
from services.profile_runtime_service import CharacterDataCache, ProfileLookup
from services.prompt_service import _collect_relevant_factions, build_system_prompt

MAX_NPCS = AMBIENT_CONFIG["max_npcs"]
MAX_PROFILE_HISTORY = AMBIENT_CONFIG["max_profile_history"]
MAX_EVENT_HISTORY = AMBIENT_CONFIG["max_event_history"]
MAX_UNIQUE_HISTORY = AMBIENT_CONFIG["max_unique_history"]
DEFAULT_PLAYER_NAME = AMBIENT_CONFIG["default_player_name"]
DEFAULT_PERSONALITY = AMBIENT_CONFIG["default_personality"]
DEFAULT_FACTION = AMBIENT_CONFIG["default_faction"]


@dataclass(frozen=True)
class AmbientNpc:
    name: str
    npc_id: int = 0
    raw_context: str = ""
    structured: bool = False
    gender: str = "Unknown"
    race: str = "Unknown"
    faction: str = "Unknown"
    health: str = "Healthy"
    equipment: str = "nothing notable"


def handle_ambient_event(server, data):
    if not data:
        return {"status": "error"}, 400

    player_name = data.get("player", DEFAULT_PLAYER_NAME)
    nearby_npcs = _normalize_npcs(data.get("npcs", []))

    logging.info(
        "RADIANT: Received ambient banter request (%s NPCs nearby)",
        len(nearby_npcs),
    )

    if not nearby_npcs:
        return {"status": "ignore"}, 200

    character_cache = CharacterDataCache(server)

    prompt_data = _collect_prompt_data(nearby_npcs, character_cache)
    history_block = _build_history_block(server, prompt_data.recent_dialogue)

    ambient_system_prompt = _build_ambient_prompt(
        server=server,
        player_name=player_name,
        nearby_npcs=nearby_npcs,
        char_profiles=prompt_data.char_profiles,
        history_block=history_block,
    )

    content = _generate_ambient_content(server, ambient_system_prompt)
    if not content:
        return {"status": "none"}, 200

    lines = _parse_ambient_lines(content, player_name, prompt_data.name_to_id)
    final_text = "\n".join(lines)

    if lines:
        _store_banter_and_save(
            server=server,
            nearby_npcs=nearby_npcs,
            lines=lines,
            character_cache=character_cache,
        )

    logging.info("AMBIENT BARK:\n%s", final_text)
    return {"status": "ok", "text": final_text}, 200


@dataclass
class PromptData:
    char_profiles: str
    name_to_id: dict[str, int]
    recent_dialogue: list[str]


def _normalize_npcs(raw_npcs: Any) -> list[AmbientNpc]:
    if not isinstance(raw_npcs, list):
        return []

    normalized: list[AmbientNpc] = []

    for raw_npc in raw_npcs[:MAX_NPCS]:
        npc = _normalize_single_npc(raw_npc)
        if npc is not None:
            normalized.append(npc)

    return normalized


def _normalize_single_npc(raw_npc: Any) -> AmbientNpc | None:
    if isinstance(raw_npc, dict):
        name = str(raw_npc.get("name", "Unknown")).strip()
        if not name:
            return None

        return AmbientNpc(
            name=name,
            npc_id=_safe_int(raw_npc.get("id", 0), default=0),
            raw_context=json.dumps(raw_npc),
            structured=True,
            gender=str(raw_npc.get("gender", "Unknown")),
            race=str(raw_npc.get("race", "Unknown")),
            faction=str(raw_npc.get("faction", "Unknown")),
            health=str(raw_npc.get("health", "Healthy")),
            equipment=str(raw_npc.get("equipment", "nothing notable")),
        )

    if isinstance(raw_npc, str):
        name = raw_npc.strip()
        if not name:
            return None

        return AmbientNpc(name=name)

    return None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _collect_prompt_data(
    nearby_npcs: list[AmbientNpc],
    character_cache: CharacterDataCache,
) -> PromptData:
    profile_lines: list[str] = []
    name_to_id: dict[str, int] = {}
    recent_dialogue: list[str] = []

    for npc in nearby_npcs:
        data_obj = character_cache.get(
            ProfileLookup(name=npc.name, context=npc.raw_context, storage_id=npc.name),
            skip_generate=True,
        )

        name_to_id[npc.name] = npc.npc_id

        history = data_obj.get("ConversationHistory", [])[-MAX_PROFILE_HISTORY:]
        if history:
            recent_dialogue.extend(history)

        profile_lines.append(_build_profile_line(npc, data_obj))

    return PromptData(
        char_profiles="\n".join(profile_lines),
        name_to_id=name_to_id,
        recent_dialogue=recent_dialogue,
    )


def _build_profile_line(npc: AmbientNpc, data_obj: dict[str, Any]) -> str:
    personality = data_obj.get("Personality", DEFAULT_PERSONALITY)

    if npc.structured:
        return (
            f"- {npc.name}|{npc.npc_id} ({npc.gender} {npc.race}, {npc.faction}) "
            f"| Health: {npc.health} | Gear: {npc.equipment} | Personality: {personality}"
        )

    return f"- {npc.name} (A traveler): {personality}"


def _build_history_block(server, recent_dialogue: list[str]) -> str:
    all_history = list(recent_dialogue)
    location = _get_current_location(server)

    for evt in reversed(server.EVENT_HISTORY):
        if not _is_relevant_banter_event(evt, location):
            continue

        parsed_line = _extract_event_dialogue_line(evt)
        if parsed_line:
            all_history.append(parsed_line)

        if len(all_history) > MAX_EVENT_HISTORY:
            break

    unique_history = _dedupe_preserve_latest(all_history)[-MAX_UNIQUE_HISTORY:]
    if not unique_history:
        return ""

    return "\nRECENT LOCAL DIALOGUE (DO NOT REPEAT TOPICS OR JOKES FROM HERE):\n" + "\n".join(
        unique_history
    )


def _get_current_location(server) -> str:
    player_context = getattr(server, "PLAYER_CONTEXT", None)
    if not player_context:
        return ""

    env = player_context.get("environment", {})
    if not isinstance(env, dict):
        return ""

    return str(env.get("town_name", "")).strip()


def _is_relevant_banter_event(evt: str, location: str) -> bool:
    if " [BANTER] " not in evt and " [CHAT] " not in evt:
        return False

    if not location:
        return True

    return f"@ {location}" in evt or "@" not in evt


def _extract_event_dialogue_line(evt: str) -> str | None:
    if ": " not in evt:
        return None

    msg_part = evt.split(": ", 1)[1]
    match = re.search(r"\]\s*(.*?)\s*(?:\(.*?\))?\s*->", evt)

    if match:
        speaker = match.group(1).strip()
        return f"{speaker}: {msg_part}"

    return msg_part


def _dedupe_preserve_latest(lines: list[str]) -> list[str]:
    result_reversed: list[str] = []
    seen: set[str] = set()

    for line in reversed(lines):
        if line in seen:
            continue
        seen.add(line)
        result_reversed.append(line)

    return list(reversed(result_reversed))


def _build_ambient_prompt(
    server,
    player_name: str,
    nearby_npcs: list[AmbientNpc],
    char_profiles: str,
    history_block: str,
) -> str:
    relevant_factions = _collect_relevant_factions(
        server.PLAYER_CONTEXT,
        [_npc_to_faction_context(npc) for npc in nearby_npcs if npc.structured],
    )

    dynamic_system_prompt = build_system_prompt(
        player_name,
        server.load_prompt_component,
        server.load_settings,
        server.get_campaign_dir,
        server.EVENT_HISTORY,
        server.PLAYER_CONTEXT,
        geography_data=server.GEOGRAPHY_DATA,
        world_state=server.WORLD_STATE,
        mode="ambient",
        relevant_factions=relevant_factions,
    )

    return f"""{dynamic_system_prompt}

[RADIANT DIALOGUE SYSTEM - BANTER MODE]
You are generating a short, atmospheric back-and-forth conversation (banter) between NPCs in Kenshi.
Kenshi is a post-apocalyptic, harsh world. NPCs should sound cynical, weary, or suspicious.

NEARBY CHARACTERS:
{char_profiles}

{history_block}

INSTRUCTIONS:
1. Select 2 or 3 characters from the list to have a short conversation.
2. Each participant MUST speak AT LEAST TWICE (total 4-6 lines).
3. DO NOT include the Player as a speaker and DO NOT let the Player participate.
4. The topic should be grounded in the harsh reality of Kenshi: "
"local rumors, faction politics, the weather, gear maintenance, hunger, or a passing, "
"often cynical comment about the 'drifter' (player) nearby.
5. Format MUST be 'Name|ID: Message' (e.g., 'Lungrot|1234: Wheeze
...').
6. Only use characters from the NEARBY list.
7. Use the EXACT Name and ID strings provided in the list for the 'Name|ID' portion.
8. DO NOT use [ACTION] tags or any bracketed text. Radiant mode is for atmospheric dialogue only.
9. CRITICAL: Do NOT repeat topics, lines, or jokes found in the RECENT LOCAL DIALOGUE section. "
"Talk about something new.
10. WORLD-CENTRIC: Remember that in Kenshi, the player is NOT the center of the universe."
" NPCs have their own lives, problems, and social circles. They should speak to and about"
" each other about what is going on around them more often than they speak about the player.
"""


def _npc_to_faction_context(npc: AmbientNpc) -> dict[str, Any]:
    return {
        "name": npc.name,
        "id": npc.npc_id,
        "gender": npc.gender,
        "race": npc.race,
        "faction": npc.faction,
        "health": npc.health,
        "equipment": npc.equipment,
    }


def _generate_ambient_content(server, ambient_system_prompt: str) -> str | None:
    messages = [
        {"role": "system", "content": ambient_system_prompt},
        {"role": "user", "content": "The world is quiet. Generate a radiant interaction."},
    ]

    content = server.call_llm(messages, request_type="npc_ambient")
    if not content:
        return None

    cleaned = re.sub(r"\[\s*[A-Z_]+(?::\s*[^\]]+)?\s*\]", "", content).strip()
    cleaned = cleaned.replace('"', "").strip()

    return cleaned or None


def _parse_ambient_lines(content: str, player_name: str, name_to_id: dict[str, int]) -> list[str]:
    lines: list[str] = []

    for raw_line in content.splitlines():
        normalized = _normalize_ambient_line(raw_line, player_name, name_to_id)
        if normalized:
            lines.append(normalized)

    return lines


def _normalize_ambient_line(
    raw_line: str,
    player_name: str,
    name_to_id: dict[str, int],
) -> str | None:
    line = raw_line.strip()
    if not line:
        return None

    if ":" in line:
        header, msg = line.split(":", 1)
        header = header.strip()
        msg = msg.strip()

        if not msg:
            return None

        speaker_name = header.split("|")[0].strip()
        if speaker_name.lower() == player_name.lower():
            return None

        if "|" not in header and speaker_name in name_to_id:
            header = f"{speaker_name}|{name_to_id[speaker_name]}"

        return f"{header}: {msg}"

    if "|" in line and len(line) < 100:
        return None

    if len(line) > 5:
        return line

    return None


def _store_banter_and_save(
    server,
    nearby_npcs: list[AmbientNpc],
    lines: list[str],
    character_cache: CharacterDataCache,
) -> None:
    request_id = getattr(server, "new_request_id", lambda *_: None)("ambient")
    memories = _load_memories(nearby_npcs, character_cache)

    for line in lines:
        parsed = _parse_banter_memory_line(line)
        if not parsed:
            continue

        speaker_name, message = parsed
        time_prefix = server.get_current_time_prefix()
        processed_msg = f"{time_prefix}{speaker_name}: {message}"

        for data_obj in memories.values():
            append_history_line(data_obj, processed_msg)

        speaker_faction = memories.get(speaker_name, {}).get("Faction", DEFAULT_FACTION)
        server.record_event_to_history(
            "BANTER",
            speaker_name,
            "Nearby",
            message,
            actor_faction=speaker_faction,
            request_id=request_id,
        )

    for name, data_obj in memories.items():
        storage_id = data_obj.get("ID", name)
        server.save_character_data(storage_id, data_obj)


def _load_memories(
    nearby_npcs: list[AmbientNpc],
    character_cache: CharacterDataCache,
) -> dict[str, dict[str, Any]]:
    memories: dict[str, dict[str, Any]] = {}

    for npc in nearby_npcs:
        memories[npc.name] = character_cache.get(
            ProfileLookup(name=npc.name, context=npc.raw_context, storage_id=npc.name),
            skip_generate=True,
        )

    return memories


def _parse_banter_memory_line(line: str) -> tuple[str, str] | None:
    if ":" not in line:
        return None

    header, msg = line.split(":", 1)
    speaker_name = header.split("|")[0].strip()
    message = msg.strip()

    if not speaker_name or not message:
        return None

    return speaker_name, message


def _should_skip_npc(name: str, server) -> bool:
    lower_name = name.lower()

    canon_names = getattr(server, "CANON_CHARACTERS", {})
    if isinstance(canon_names, dict):
        canon_lookup = {str(key).lower() for key in canon_names.keys()}
    else:
        canon_lookup = {str(value).lower() for value in canon_names}

    return lower_name in canon_lookup or "your squad" in lower_name
