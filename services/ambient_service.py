import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from config import AMBIENT_CONFIG
from services.context_render_service import collect_relevant_factions
from services.profile_identity_service import can_join_group_interaction
from services.prompt_service import build_system_prompt
from services.utils import append_history_line, dedupe_preserve_latest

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


@dataclass(frozen=True)
class ProfileLookup:
    name: str
    context: Any = ""
    id: Any = None  # Primary ID field (numeric ID from game)


class CharacterDataCache:
    def __init__(self, server):
        self.server = server
        self._cache: dict[tuple[str, str, str, bool], dict[str, Any]] = {}

    def get(self, lookup: ProfileLookup, skip_generate: bool = False) -> dict[str, Any]:
        key = (
            lookup.name,
            str(lookup.context or ""),
            str(lookup.id or ""),
            skip_generate,
        )
        if key not in self._cache:
            logging.debug(f"CHAR_CACHE_GET: {lookup.name} -> id={lookup.id}")
            self._cache[key] = self.server.get_character_data(
                lookup.name,
                context=lookup.context,
                id=lookup.id,
                skip_generate=skip_generate,
            )
        return self._cache[key]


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
    npc_name_map: dict[str, list[int]]  # name -> list of npc_ids (for disambiguation)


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
        name = str(raw_npc.get("name", "")).strip()
        if not name:
            return None

        race = str(raw_npc.get("race", "Unknown")).strip()
        if not can_join_group_interaction(name, race):
            return None

        # Match chat flow: prefer id, fall back to storage_id
        raw_id = raw_npc.get("id") or raw_npc.get("storage_id")
        npc_id = _safe_int(raw_id, default=0)

        # ID TRACKING: Log when parsing ambient NPC
        from services.utils import log_id_tracking

        log_id_tracking(name, npc_id, "AMBIENT_PARSE", context="")

        return AmbientNpc(
            name=name,
            npc_id=npc_id,
            raw_context=json.dumps(raw_npc),
            structured=True,
            gender=str(raw_npc.get("gender", "Unknown")),
            race=race,
            faction=str(raw_npc.get("faction", "Unknown")),
            health=str(raw_npc.get("health", "Healthy")),
            equipment=str(raw_npc.get("equipment", "nothing notable")),
        )

    if isinstance(raw_npc, str):
        name = raw_npc.strip()
        if not name:
            return None
        if not can_join_group_interaction(name, ""):
            return None

        return AmbientNpc(name=name)

    return None


def _safe_int(value: Any, default: int = 0) -> int:
    import re

    text = str(value or "").strip()
    # Strip game prefixes like "hand_" before converting to int
    text = re.sub(r"^(hand_|npc_)", "", text, flags=re.IGNORECASE)
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


def _collect_prompt_data(
    nearby_npcs: list[AmbientNpc],
    character_cache: CharacterDataCache,
) -> PromptData:
    profile_lines: list[str] = []
    name_to_id: dict[str, int] = {}
    npc_name_map: dict[str, list[int]] = {}
    recent_dialogue: list[str] = []

    for npc in nearby_npcs:
        lookup = ProfileLookup(name=npc.name, context=npc.raw_context, id=npc.npc_id)
        logging.debug(f"AMBIENT_GET: {npc.name} -> id={npc.npc_id}")
        data_obj = character_cache.get(lookup, skip_generate=True)

        name_to_id[npc.name] = npc.npc_id

        if npc.name not in npc_name_map:
            npc_name_map[npc.name] = []
        npc_name_map[npc.name].append(npc.npc_id)

        history = data_obj.get("ConversationHistory", [])[-MAX_PROFILE_HISTORY:]
        if history:
            recent_dialogue.extend(history)

        profile_lines.append(_build_profile_line(npc, data_obj))

    return PromptData(
        char_profiles="\n".join(profile_lines),
        name_to_id=name_to_id,
        recent_dialogue=recent_dialogue,
        npc_name_map=npc_name_map,
    )


def _build_profile_line(npc: AmbientNpc, data_obj: dict[str, Any]) -> str:
    personality = data_obj.get("Personality", DEFAULT_PERSONALITY)

    if npc.structured:
        return (
            f"- {npc.name}|{npc.npc_id} ({npc.gender} {npc.race}, {npc.faction}) "
            f"| Health: {npc.health} | Gear: {npc.equipment} | Personality: {personality}"
        )

    return f"- {npc.name} (A traveler): {personality}"


def _collect_event_history(server, location: str) -> list[str]:
    event_lines: list[str] = []

    for evt in reversed(server.EVENT_HISTORY):
        if not _is_relevant_banter_event(evt, location):
            continue

        parsed_line = _extract_event_dialogue_line(evt)
        if parsed_line:
            event_lines.append(parsed_line)

        if len(event_lines) > MAX_EVENT_HISTORY:
            break

    return event_lines


def _format_history_block(all_history: list[str]) -> str:
    unique_history = dedupe_preserve_latest(all_history)[-MAX_UNIQUE_HISTORY:]
    if not unique_history:
        return ""

    return "\nRECENT LOCAL DIALOGUE (DO NOT REPEAT TOPICS OR JOKES FROM HERE):\n" + "\n".join(
        unique_history
    )


def _build_history_block(server, recent_dialogue: list[str]) -> str:
    all_history = list(recent_dialogue)
    location = _get_current_location(server)

    event_lines = _collect_event_history(server, location)
    all_history.extend(event_lines)

    return _format_history_block(all_history)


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


def _build_ambient_prompt(
    server,
    player_name: str,
    nearby_npcs: list[AmbientNpc],
    char_profiles: str,
    history_block: str,
) -> str:
    relevant_factions = collect_relevant_factions(
        server.PLAYER_CONTEXT,
        [_npc_to_faction_context(npc) for npc in nearby_npcs if npc.structured],
    )

    dynamic_system_prompt, supplemental_context = build_system_prompt(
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
    template = server.load_prompt_component("prompt_ambient_dialogue.txt", "")
    return template.format(
        system_prompt=(
            dynamic_system_prompt + ("\n\n" + supplemental_context if supplemental_context else "")
        ),
        char_profiles=char_profiles,
        history_block=history_block,
    )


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


def _process_banter_line(
    line: str,
    memories: dict[str, dict[str, Any]],
    server,
    request_id: str,
    npc_name_map: dict[str, list[int]] | None = None,
) -> None:
    parsed = _parse_banter_memory_line(line)
    if not parsed:
        return

    speaker_name, message = parsed
    speaker_id = _extract_id_from_header(line)

    # Find the correct memory for this specific NPC instance
    target_data = _find_banter_target(speaker_name, speaker_id, memories, npc_name_map)
    if target_data is None:
        logging.debug(
            "AMBIENT: No matching profile for banter line: %s (id=%s)",
            speaker_name,
            speaker_id,
        )
        return

    time_prefix = server.get_current_time_prefix()
    processed_msg = f"{time_prefix}{speaker_name}: {message}"
    append_history_line(target_data, processed_msg)

    speaker_faction = target_data.get("Faction", DEFAULT_FACTION)
    server.record_event_to_history(
        "BANTER",
        speaker_name,
        "Nearby",
        message,
        actor_faction=speaker_faction,
        request_id=request_id,
    )


def _extract_id_from_header(line: str) -> int | None:
    """Extract the numeric ID from a banter line header like 'Name|12345: message'."""
    if "|" not in line:
        return None
    header = line.split(":", 1)[0]
    parts = header.split("|")
    if len(parts) >= 2:
        try:
            return int(parts[1].strip())
        except (ValueError, TypeError):
            return None
    return None


def _find_banter_target(
    speaker_name: str,
    speaker_id: int | None,
    memories: dict[str, dict[str, Any]],
    npc_name_map: dict[str, list[int]] | None,
) -> dict[str, Any] | None:
    """Find the correct memory dict for a banter speaker.

    Strategy:
    1. If speaker_id is provided, try instance key lookup first.
    2. If speaker_id is missing and the name is unique among nearby NPCs, use name-only key.
    3. If speaker_id is missing and the name is NOT unique, skip (can't disambiguate).
    """
    # Strategy 1: Try exact instance key match
    if speaker_id:
        instance_key = f"{speaker_name}|{speaker_id}"
        if instance_key in memories:
            return memories[instance_key]

    # Strategy 2: Try name-only key
    name_key = speaker_name
    if name_key in memories:
        # Only use name-only key if this name is unique among nearby NPCs
        if npc_name_map and speaker_name in npc_name_map:
            ids = npc_name_map[speaker_name]
            # If only one NPC has this name, name-only key is safe
            if len(ids) <= 1:
                return memories[name_key]
            # Multiple NPCs share this name but no ID was provided — skip
            logging.debug(
                "AMBIENT: Skipping banter for '%s' — multiple instances but no ID provided",
                speaker_name,
            )
            return None
        # No name_map provided (legacy), fall through to name-only match
        return memories[name_key]

    return None


def _save_updated_memories(
    memories: dict[str, dict[str, Any]], server, nearby_npcs: list[AmbientNpc] = None
) -> None:
    # Build name -> id mapping from nearby_npcs for fallback
    name_to_id = {}
    if nearby_npcs:
        for npc in nearby_npcs:
            if npc.npc_id:
                name_to_id[npc.name] = npc.npc_id

    for instance_key, data_obj in memories.items():
        # Extract the ID from the instance key (name|id format)
        storage_id = None
        if "|" in instance_key:
            parts = instance_key.split("|", 1)
            try:
                storage_id = int(parts[1])
            except (ValueError, IndexError):
                pass

        # Fallback: use name-to-id map or profile's ID field
        if not storage_id:
            speaker_name = instance_key.split("|")[0] if "|" in instance_key else instance_key
            storage_id = name_to_id.get(speaker_name)
        if not storage_id:
            storage_id = data_obj.get("ID", instance_key)
        server.save_character_data(storage_id, data_obj)


def _store_banter_and_save(
    server,
    nearby_npcs: list[AmbientNpc],
    lines: list[str],
    character_cache: CharacterDataCache,
) -> None:
    request_id = getattr(server, "new_request_id", lambda *_: None)("ambient")
    memories = _load_memories(nearby_npcs, character_cache)

    # Build name -> [ids] map for disambiguation in _process_banter_line
    npc_name_map: dict[str, list[int]] = {}
    for npc in nearby_npcs:
        if npc.npc_id:
            if npc.name not in npc_name_map:
                npc_name_map[npc.name] = []
            npc_name_map[npc.name].append(npc.npc_id)

    for line in lines:
        _process_banter_line(line, memories, server, request_id, npc_name_map)

    _save_updated_memories(memories, server, nearby_npcs)


def _load_memories(
    nearby_npcs: list[AmbientNpc],
    character_cache: CharacterDataCache,
) -> dict[str, dict[str, Any]]:
    memories: dict[str, dict[str, Any]] = {}

    for npc in nearby_npcs:
        # Use instance key (name|id) so each NPC instance has its own memory
        instance_key = f"{npc.name}|{npc.npc_id}" if npc.npc_id else npc.name
        npc_id = npc.npc_id if npc.npc_id else None
        memories[instance_key] = character_cache.get(
            ProfileLookup(name=npc.name, context=npc.raw_context, id=npc_id),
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
