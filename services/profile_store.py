import hashlib
import logging
import os
import random
from collections import defaultdict
from typing import Any

from config import (
    KENSHI_NAME_POOL,
    LONG_TERM_MEM,
    MEMORY_LIMITS,
    NONE_VALUE,
    SHORT_TERM_MEM,
    SQUAD_PROFILE_TEMPLATE,
    STATIC_PROFILES_PATH,
    STORY_HOOKS_PATH,
    UNKNOWN,
)
from services.domain_records import normalize_character_record
from services.file_service import file_transaction, read_json_file, write_json_file
from services.identity_resolver_service import (
    is_animal_entity,
    preserve_canonical_profile_identity,
)
from services.lore_knowledge_service import (
    build_default_knowledge_fields,
    normalize_knowledge_fields,
)
from services.utils import (
    build_profile_path,
    build_seed_string,
    clean_string,
    deterministic_choice,
    first_meaningful_value,
    is_meaningful_value,
    meaningful_id,
    normalize_memory_codes,
    resolve_id,
    trim_history,
)

MAX_CONVERSATION_HISTORY = MEMORY_LIMITS["max_conversation_history"]


@file_transaction
def commit_generated_profile(characters_dir, storage_id, generated, original, save_fn):
    """One optimistic voice update; never replace newer identity, history or generation."""
    if not isinstance(generated, dict) or generated.get("_profile_source") == "fallback":
        return original
    latest = read_json_file(build_profile_path(characters_dir, storage_id), expected_type=dict)
    if latest is None:
        raise ValueError("Profile was removed during generation")
    revision = int(latest.get("_profile_revision", 0))
    if revision != int(original.get("_profile_revision", 0)):
        raise ValueError("Profile changed during generation; retry using the current profile")
    updates = {
        key: generated[key].strip()
        for key in ("Personality", "Backstory", "SpeechQuirks", *PROFILE_KNOWLEDGE_KEYS)
        if isinstance(generated.get(key), str) and generated[key].strip()
    }
    if not any(key in updates for key in ("Personality", "Backstory", "SpeechQuirks")):
        raise ValueError("Model response contains no usable profile fields")
    latest.update(updates)
    latest.update(HasLLMProfile=True, _profile_revision=revision + 1)
    if latest.get("ProfileTier") != "canon":
        latest["ProfileTier"] = "llm"
    latest.pop("NeedsProfileGeneration", None)
    save_fn(storage_id, latest)
    return latest


def save_character_data(characters_dir, id, data, debug_log=None):
    logging.info(f"SAVE_PROFILE: id={id}, name={data.get('Name') if data else 'N/A'}")
    path = build_profile_path(characters_dir, id)
    if data is None:
        return

    payload = normalize_character_record(data).to_dict()
    if isinstance(data, dict):
        data.clear()
        data.update(payload)
        payload = data

    trim_history(payload, MAX_CONVERSATION_HISTORY)

    write_json_file(path, payload, indent=2, ensure_ascii=False, log_label=f"character:{id}")


def get_profile_file_status(characters_dir: str, name: Any, id: Any = None) -> dict[str, Any]:
    storage_id = resolve_id(name, id)
    path = build_profile_path(characters_dir, storage_id)
    data = (
        read_json_file(path, default=None, log_label=f"profile-status:{storage_id}")
        if os.path.exists(path)
        else None
    )
    return {
        "storage_id": storage_id,
        "path": path,
        "exists": bool(data),
        "needs_generation": bool(data and data.get("NeedsProfileGeneration")),
        "data": data,
    }


def should_save_profile(name, data):
    if not name or name in (UNKNOWN, "Someone"):
        return False
    if is_animal_entity(name, (data or {}).get("Race", "")):
        return False

    return not data.get("_transient", False)


def prepare_existing_character_data(
    data,
    name,
    ctx_data,
    canon_characters,
    *,
    generic_config=None,
):
    updated = preserve_canonical_profile_identity(data, ctx_data, generic_config=generic_config)
    for source, target in (
        ("race", "Race"),
        ("gender", "Sex"),
        ("faction", "Faction"),
        ("origin_faction", "OriginFaction"),
    ):
        value = ctx_data.get(source)
        if is_meaningful_value(value) and (
            target == "Faction" or not is_meaningful_value(data.get(target))
        ):
            updated[target] = value
    if updated != data or not updated.get("Knowledge"):
        normalize_knowledge_fields(
            updated,
            updated.get("Race", UNKNOWN),
            updated.get("Faction", UNKNOWN),
            updated.get("Job", NONE_VALUE),
            ctx_data,
        )
    incoming = ctx_data.get("memories")
    if isinstance(incoming, dict):
        memories = dict(updated.get("memories", {}))
        for key, codes in (("short_term", SHORT_TERM_MEM), ("long_term", LONG_TERM_MEM)):
            values = normalize_memory_codes(memories.get(key, []), codes)
            values += normalize_memory_codes(incoming.get(key, []), codes)
            memories[key] = list(dict.fromkeys(values))
        updated["memories"] = memories
    return updated, updated != data


_backstory_data = read_json_file(STORY_HOOKS_PATH, default={}, log_label="story_hooks.json")
STORY_HOOKS = _backstory_data.get("story_hooks", [])
PERSONALITIES = _backstory_data.get("personalities", [])
SPEECH_QUIRKS = _backstory_data.get("speech_quirks", [])
BACKSTORY_TEMPLATES = _backstory_data.get("backstory_templates", [])
PROFILE_KNOWLEDGE_KEYS = (
    "CommonKnowledge",
    "RegionalKnowledge",
    "FactionKnowledge",
    "RoleKnowledge",
    "Knowledge",
    "FactionRules",
    "HiddenKnowledge",
)


def _get_used_names(characters_dir):
    if not os.path.exists(characters_dir):
        return set()

    names = set()
    for filename in os.listdir(characters_dir):
        if not filename.endswith(".json"):
            continue
        try:
            profile = read_json_file(
                os.path.join(characters_dir, filename),
                default=None,
                log_label=f"used_names:{filename}",
            )
            name = profile.get("Name", "") if isinstance(profile, dict) else ""
            if name and name != UNKNOWN:
                names.add(name.lower())
        except Exception:
            logging.exception("Failed to read used name from file: %s", filename)
    return names


def _resolve_name_pool(gender, names_config, race=""):
    def _merge_nested_pool(bucket):
        if isinstance(bucket, list):
            return bucket
        if isinstance(bucket, dict):
            merged = []
            for sub_list in bucket.values():
                if isinstance(sub_list, list):
                    merged.extend(sub_list)
            if merged:
                return merged
        return []

    gender_key = {"male": "Male", "female": "Female"}.get(str(gender).lower(), "Neutral")
    gender_pool = names_config.get(gender_key, {}) or names_config.get("Neutral", {})
    if not gender_pool:
        return KENSHI_NAME_POOL
    if isinstance(gender_pool, list):
        return gender_pool
    if isinstance(gender_pool, dict):
        clean_race = clean_string(race)
        if race and race in gender_pool:
            race_pool = gender_pool[race]
            if isinstance(race_pool, list):
                return race_pool
            merged = _merge_nested_pool(race_pool)
            if merged:
                return merged
        if clean_race and "hive" in clean_race.lower() and "Hive" in gender_pool:
            hive_pool = gender_pool["Hive"]
            if isinstance(hive_pool, dict):
                lower_race = clean_race.lower()
                for marker, subkey in (
                    ("prince", "Prince"),
                    ("soldier", "Soldier"),
                    ("worker", "Worker"),
                ):
                    if marker in lower_race:
                        specific_pool = hive_pool.get(subkey)
                        if isinstance(specific_pool, list) and specific_pool:
                            return specific_pool
                    merged = _merge_nested_pool(hive_pool)
                    if merged:
                        return merged
            elif isinstance(hive_pool, list):
                return hive_pool
        merged = []
        for sub_pool in gender_pool.values():
            if isinstance(sub_pool, list):
                merged.extend(sub_pool)
            elif isinstance(sub_pool, dict):
                for sub_list in sub_pool.values():
                    if isinstance(sub_list, list):
                        merged.extend(sub_list)
        if merged:
            return merged
    return KENSHI_NAME_POOL


_MARKOV_CACHE: dict[tuple[Any, Any], "_MarkovNameGenerator"] = {}


class _MarkovNameGenerator:
    def __init__(self, pool: list[str]):
        self.transitions = defaultdict(list)
        self.max_len = 0
        self._train(pool)

    def _train(self, pool: list[str]):
        valid_names = [name for name in pool if name]
        if not valid_names:
            return

        self.max_len = max(len(name) for name in valid_names)
        for name in valid_names:
            text = f"  {name}  "
            for index in range(len(text) - 2):
                self.transitions[(text[index], text[index + 1])].append(text[index + 2])

    def generate(self) -> str:
        if not self.transitions:
            return ""

        name = []
        state = (" ", " ")
        while True:
            next_char = random.choice(self.transitions.get(state, [" "]))
            if next_char == " ":
                break
            name.append(next_char)
            state = (state[1], next_char)
            if len(name) >= self.max_len:
                break
        return "".join(name)


def generate_unique_lore_name(
    gender, names_config, characters_dir, canon_characters=None, race="", used_names=None
):
    pool = _resolve_name_pool(gender, names_config, race)
    # A batch caller may pass one set for all its assignments so the profile
    # directory is scanned once instead of once per NPC.
    used = used_names if used_names is not None else _get_used_names(characters_dir)
    canon_names = canon_characters.keys() if isinstance(canon_characters, dict) else ()
    canon_used = {str(name).strip().lower() for name in canon_names}

    available = [
        name for name in pool if name.lower() not in used and name.lower() not in canon_used
    ]
    if available:
        return random.choice(available)

    if pool:
        cache_key = (gender, race)
        if cache_key not in _MARKOV_CACHE:
            _MARKOV_CACHE[cache_key] = _MarkovNameGenerator(pool)

        generator = _MARKOV_CACHE[cache_key]
        for _ in range(50):
            candidate = generator.generate()
            if (
                candidate
                and len(candidate) <= generator.max_len
                and candidate.lower() not in used
                and candidate.lower() not in canon_used
            ):
                return candidate

    base = random.choice(pool if pool else KENSHI_NAME_POOL)
    for index in range(1, 1000):
        candidate = f"{base} {index}"
        if candidate.lower() not in used and candidate.lower() not in canon_used:
            return candidate
    return f"{base}_{random.randint(1000, 9999)}"


def pick_story_hook(name, faction, original_generic_role=""):
    seed = build_seed_string(name, faction, original_generic_role)
    return deterministic_choice(seed, STORY_HOOKS)


def get_deterministic_profile_texts(
    name, original_generic_role, race, faction, origin_faction, job
):
    seed = build_seed_string(name, original_generic_role, race, faction, origin_faction, job)

    def _get_meaningful(val, fallback):
        cleaned = str(val or "").strip()
        if not cleaned or cleaned.lower() in {"none", "unknown", "null"}:
            return fallback
        return cleaned

    display_role = _get_meaningful(job, _get_meaningful(original_generic_role, "traveler"))
    faction_text = _get_meaningful(faction, "the borderlands")
    origin_text = _get_meaningful(origin_faction, faction_text)
    race_text = _get_meaningful(race, "person")
    original_label = _get_meaningful(original_generic_role, "a mysterious figure")

    personality_template = deterministic_choice(seed, PERSONALITIES) or ""
    personality = (
        personality_template.format(role=display_role, faction=faction_text)
        if personality_template
        else f"A guarded {display_role} from {faction_text}, careful about strangers."
    )

    backstory_template = deterministic_choice(seed, BACKSTORY_TEMPLATES) or ""
    backstory = (
        backstory_template.format(
            original_name=original_label,
            race=race_text,
            faction=faction_text,
            origin_faction=origin_text,
        )
        if backstory_template
        else (
            f"Once known as {original_label}, this {race_text} now serves "
            f"{faction_text} from {origin_text}."
        )
    )

    speech_quirks = deterministic_choice(seed, SPEECH_QUIRKS) or ""
    return personality, backstory, speech_quirks


def resolved_record_fields(resolved, *, job=None):
    return {
        "Race": resolved["race"],
        "Sex": resolved["gender"],
        "Faction": resolved["faction"],
        "OriginFaction": resolved["origin_faction"],
        "Job": resolved["job"] if job is None else job,
        "OriginalGenericRole": resolved.get("original_generic_role", ""),
        "IsRenamedGeneric": bool(resolved.get("is_renamed_generic")),
        "IsAnimal": bool(resolved.get("is_animal")),
    }


def build_player_squad_profile(player_context):
    player_faction = player_context.get("faction", "Nameless")
    return {
        "Personality": SQUAD_PROFILE_TEMPLATE["Personality"],
        "Backstory": SQUAD_PROFILE_TEMPLATE["Backstory"].format(player_faction=player_faction),
        "Knowledge": SQUAD_PROFILE_TEMPLATE["layers"]["FactionKnowledge"],
        **SQUAD_PROFILE_TEMPLATE["layers"],
        "FactionRules": SQUAD_PROFILE_TEMPLATE["FactionRules"],
        "HiddenKnowledge": SQUAD_PROFILE_TEMPLATE["HiddenKnowledge"],
        "SpeechQuirks": SQUAD_PROFILE_TEMPLATE["SpeechQuirks"],
        "Race": "Mixed",
        "Faction": player_faction,
        "Sex": "Mixed",
    }


def create_deterministic_profile(name, ctx_data, resolved, fallback_job, relation=0):
    ctx_data = dict(ctx_data or {})

    knowledge_seed = int(hashlib.sha256(str(name).encode()).hexdigest(), 16)
    fallback_fields = build_default_knowledge_fields(
        resolved["race"],
        resolved["faction"],
        fallback_job,
        ctx_data,
        seed=knowledge_seed,
    )
    personality, backstory, speech_quirks = get_deterministic_profile_texts(
        name,
        resolved.get("original_generic_role", ""),
        resolved["race"],
        resolved["faction"],
        resolved["origin_faction"],
        fallback_job,
    )
    raw_id = ctx_data.get("id")
    clean_id = meaningful_id(raw_id) if raw_id else ""
    if clean_id and str(clean_id).lstrip("-").isdigit():
        profile_id = clean_id
    else:
        profile_id = name
        logging.warning(f"CREATE_PROFILE: {name} using name as ID (no numeric ID available)")
    return {
        "ID": profile_id,
        "Name": name,
        **resolved_record_fields(resolved, job=fallback_job),
        "Personality": personality,
        "Backstory": backstory,
        **{key: fallback_fields.get(key, "") for key in PROFILE_KNOWLEDGE_KEYS},
        "SpeechQuirks": speech_quirks,
        "ConversationHistory": [],
        "memories": dict(ctx_data.get("memories", {}) or {}),
        "Relation": relation,
        "NeedsProfileGeneration": True,
        "HasLLMProfile": False,
        "ProfileTier": "seed",
        "_transient": False,
    }


def build_fallback_generated_profile(resolved, ctx_data, name=UNKNOWN):
    knowledge_seed = int(hashlib.sha256(str(name).encode()).hexdigest(), 16) if name else None
    fallback_knowledge = build_default_knowledge_fields(
        resolved["race"],
        resolved["faction"],
        resolved["job"],
        ctx_data,
        seed=knowledge_seed,
    )
    personality, backstory, speech_quirks = get_deterministic_profile_texts(
        ctx_data.get("name", UNKNOWN),
        resolved["original_generic_role"],
        resolved["race"],
        resolved["faction"],
        resolved["origin_faction"],
        resolved["job"],
    )
    return {
        "_profile_source": "fallback",
        "Personality": personality,
        "Backstory": backstory,
        **{key: fallback_knowledge.get(key, "") for key in PROFILE_KNOWLEDGE_KEYS},
        "SpeechQuirks": speech_quirks,
        **resolved_record_fields(resolved),
        "OriginalGenericRole": first_meaningful_value(
            ctx_data.get("original_generic_role", ""),
            ctx_data.get("OriginalGenericRole", ""),
            default="",
        ),
    }


def resolve_static_profile(name, race):
    static_data = read_json_file(STATIC_PROFILES_PATH, default={}, log_label="static_profiles")
    if not static_data:
        return None

    templates = static_data.get("templates", {})
    mappings = static_data.get("mappings", {})

    for keyword, template_id in mappings.get("keywords", {}).items():
        if keyword.lower() in name.lower():
            return templates.get(template_id)

    template_id = (mappings.get("races", {}) or {}).get(race)
    return templates.get(template_id) if race and template_id else None
