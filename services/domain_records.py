from dataclasses import dataclass, field
from typing import Any

from services.utils import clean_string, coerce_int, normalize_dict_value, normalize_list_value

MISSION_STATE_VERSION = 1
FACTION_STATE_VERSION = 1
WORLD_STATE_VERSION = 1

DEFAULT_FACTION_SUPPLY_STATS = {
    "food": 0,
    "medicine": 0,
    "weapons": 0,
    "armor": 0,
    "materials": 0,
}


def _normalize_mission_type(value: Any) -> str:
    text = clean_string(value, "items").lower()
    if text in {"cats", "payment"}:
        return "cats"
    return "items"


def _normalize_mission_status(value: Any) -> str:
    text = clean_string(value, "active").lower()
    if text == "completed":
        return "completed"
    if text in {"cancelled", "failed"}:
        return "cancelled"
    return "active"


@dataclass
class CharacterSnapshot:
    id: str = ""
    name: str = ""
    race: str = "Unknown"
    sex: str = "Unknown"
    faction: str = "Unknown"
    origin_faction: str = "Unknown"
    job: str = "None"
    original_generic_role: str = ""
    is_renamed_generic: bool = False
    is_animal: bool = False
    personality: str = "Unknown"
    backstory: str = "Unknown"
    speech_quirks: str = ""
    common_knowledge: str = ""
    regional_knowledge: str = ""
    faction_knowledge: str = ""
    role_knowledge: str = ""
    knowledge: str = ""
    faction_rules: str = ""
    hidden_knowledge: str = ""
    conversation_history: list[str] = field(default_factory=list)
    memory_summary: str = ""
    memories: dict[str, Any] = field(default_factory=dict)
    relation: int = 0
    needs_profile_generation: bool = False
    has_llm_profile: bool = False
    profile_tier: str = ""
    transient: bool = False
    source_platoons: Any = None
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Any) -> "CharacterSnapshot":
        if isinstance(value, cls):
            return value

        raw = normalize_dict_value(value)
        known_keys = {
            "ID",
            "Name",
            "Race",
            "Sex",
            "Faction",
            "OriginFaction",
            "Job",
            "OriginalGenericRole",
            "IsRenamedGeneric",
            "IsAnimal",
            "Personality",
            "Backstory",
            "SpeechQuirks",
            "CommonKnowledge",
            "RegionalKnowledge",
            "FactionKnowledge",
            "RoleKnowledge",
            "Knowledge",
            "FactionRules",
            "HiddenKnowledge",
            "ConversationHistory",
            "MemorySummary",
            "memories",
            "Relation",
            "NeedsProfileGeneration",
            "HasLLMProfile",
            "ProfileTier",
            "_transient",
            "SourcePlatoons",
        }
        extras = {key: raw[key] for key in raw if key not in known_keys}
        return cls(
            id=clean_string(raw.get("ID"), clean_string(raw.get("id"))),
            name=clean_string(raw.get("Name"), clean_string(raw.get("name"))),
            race=clean_string(raw.get("Race"), "Unknown"),
            sex=clean_string(raw.get("Sex"), "Unknown"),
            faction=clean_string(raw.get("Faction"), "Unknown"),
            origin_faction=clean_string(raw.get("OriginFaction"), "Unknown"),
            job=clean_string(
                raw.get("Job"),
                clean_string(raw.get("Role"), clean_string(raw.get("Title"), "None")),
            ),
            original_generic_role=clean_string(
                raw.get("OriginalGenericRole"), clean_string(raw.get("original_generic_role"))
            ),
            is_renamed_generic=bool(raw.get("IsRenamedGeneric") or raw.get("is_renamed_generic")),
            is_animal=bool(raw.get("IsAnimal") or raw.get("is_animal")),
            personality=clean_string(raw.get("Personality"), "Unknown"),
            backstory=clean_string(raw.get("Backstory"), "Unknown"),
            speech_quirks=clean_string(raw.get("SpeechQuirks")),
            common_knowledge=clean_string(raw.get("CommonKnowledge")),
            regional_knowledge=clean_string(raw.get("RegionalKnowledge")),
            faction_knowledge=clean_string(raw.get("FactionKnowledge")),
            role_knowledge=clean_string(raw.get("RoleKnowledge")),
            knowledge=clean_string(raw.get("Knowledge")),
            faction_rules=clean_string(raw.get("FactionRules")),
            hidden_knowledge=clean_string(raw.get("HiddenKnowledge")),
            conversation_history=normalize_list_value(raw.get("ConversationHistory")),
            memory_summary=clean_string(raw.get("MemorySummary")),
            memories=normalize_dict_value(raw.get("memories")),
            relation=coerce_int(raw.get("Relation")),
            needs_profile_generation=bool(raw.get("NeedsProfileGeneration")),
            has_llm_profile=bool(raw.get("HasLLMProfile")),
            profile_tier=clean_string(raw.get("ProfileTier")),
            transient=bool(raw.get("_transient")),
            source_platoons=raw.get("SourcePlatoons"),
            extras=extras,
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "ID": self.id or self.name,
            "Name": self.name or self.id,
            "Race": self.race,
            "Sex": self.sex,
            "Faction": self.faction,
            "OriginFaction": self.origin_faction,
            "Job": self.job,
            "OriginalGenericRole": self.original_generic_role,
            "IsRenamedGeneric": self.is_renamed_generic,
            "IsAnimal": self.is_animal,
            "Personality": self.personality,
            "Backstory": self.backstory,
            "SpeechQuirks": self.speech_quirks,
            "CommonKnowledge": self.common_knowledge,
            "RegionalKnowledge": self.regional_knowledge,
            "FactionKnowledge": self.faction_knowledge,
            "RoleKnowledge": self.role_knowledge,
            "Knowledge": self.knowledge,
            "FactionRules": self.faction_rules,
            "HiddenKnowledge": self.hidden_knowledge,
            "ConversationHistory": list(self.conversation_history),
            "MemorySummary": self.memory_summary,
            "Relation": self.relation,
        }
        if self.memories:
            data["memories"] = dict(self.memories)
        if self.needs_profile_generation:
            data["NeedsProfileGeneration"] = True
        if self.has_llm_profile:
            data["HasLLMProfile"] = True
        if self.profile_tier:
            data["ProfileTier"] = self.profile_tier
        if self.transient:
            data["_transient"] = True
        if self.source_platoons is not None:
            data["SourcePlatoons"] = self.source_platoons
        data.update(self.extras)
        return data


@dataclass
class MissionRecord:
    id: str = ""
    type: str = "items"
    status: str = "active"
    repeatable: bool = False
    giver_name: str = ""
    giver_storage_id: str = ""
    giver_faction: str = "Unknown"
    giver_job: str = "None"
    giver_importance: int = 1
    title: str = ""
    description: str = ""
    requested_items: list[dict[str, Any]] = field(default_factory=list)
    requested_cats: int = 0
    paid_cats: int = 0
    rewards: dict[str, Any] = field(default_factory=dict)
    created_day: int = 0
    updated_day: int = 0
    completed_day: Any = None
    reward_claimed: bool = False
    reward_effects_applied: dict[str, bool] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Any) -> "MissionRecord":
        if isinstance(value, cls):
            return value

        raw = normalize_dict_value(value)
        known_keys = {
            "id",
            "type",
            "status",
            "repeatable",
            "giver_name",
            "giver_storage_id",
            "giver_faction",
            "giver_job",
            "giver_importance",
            "title",
            "description",
            "requested_items",
            "requested_cats",
            "paid_cats",
            "rewards",
            "created_day",
            "updated_day",
            "completed_day",
            "reward_claimed",
            "reward_effects_applied",
            "notes",
        }
        extras = {key: raw[key] for key in raw if key not in known_keys}
        return cls(
            id=clean_string(raw.get("id")),
            type=_normalize_mission_type(raw.get("type")),
            status=_normalize_mission_status(raw.get("status")),
            repeatable=bool(raw.get("repeatable")),
            giver_name=clean_string(raw.get("giver_name")),
            giver_storage_id=clean_string(raw.get("giver_storage_id")),
            giver_faction=clean_string(raw.get("giver_faction"), "Unknown"),
            giver_job=clean_string(raw.get("giver_job"), "None"),
            giver_importance=coerce_int(raw.get("giver_importance"), 1),
            title=clean_string(raw.get("title")),
            description=clean_string(raw.get("description")),
            requested_items=[
                normalize_dict_value(entry)
                for entry in normalize_list_value(raw.get("requested_items"))
            ],
            requested_cats=coerce_int(raw.get("requested_cats")),
            paid_cats=coerce_int(raw.get("paid_cats")),
            rewards=normalize_dict_value(raw.get("rewards")),
            created_day=coerce_int(raw.get("created_day")),
            updated_day=coerce_int(raw.get("updated_day")),
            completed_day=raw.get("completed_day"),
            reward_claimed=bool(raw.get("reward_claimed")),
            reward_effects_applied=normalize_dict_value(raw.get("reward_effects_applied")),
            notes=[clean_string(note) for note in normalize_list_value(raw.get("notes"))],
            extras=extras,
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "type": self.type,
            "status": self.status,
            "repeatable": bool(self.repeatable),
            "giver_name": self.giver_name,
            "giver_storage_id": self.giver_storage_id,
            "giver_faction": self.giver_faction,
            "giver_job": self.giver_job,
            "giver_importance": int(self.giver_importance),
            "title": self.title,
            "description": self.description,
            "requested_items": [dict(entry) for entry in self.requested_items],
            "requested_cats": int(self.requested_cats),
            "paid_cats": int(self.paid_cats),
            "rewards": dict(self.rewards),
            "created_day": int(self.created_day),
            "updated_day": int(self.updated_day),
            "completed_day": self.completed_day,
            "reward_claimed": bool(self.reward_claimed),
            "reward_effects_applied": dict(self.reward_effects_applied),
            "notes": list(self.notes),
        }
        data.update(self.extras)
        return data


@dataclass
class FactionRecord:
    name: str = "Unknown"
    supply_stats: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_FACTION_SUPPLY_STATS))
    favor_flags: list[str] = field(default_factory=list)
    completed_contracts: int = 0
    player_favor: int = 0
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Any, *, name: str | None = None) -> "FactionRecord":
        if isinstance(value, cls):
            return value

        raw = normalize_dict_value(value)
        known_keys = {"name", "supply_stats", "favor_flags", "completed_contracts", "player_favor"}
        extras = {key: raw[key] for key in raw if key not in known_keys}
        stats = normalize_dict_value(raw.get("supply_stats"))
        merged_stats = dict(DEFAULT_FACTION_SUPPLY_STATS)
        for key, default_value in DEFAULT_FACTION_SUPPLY_STATS.items():
            merged_stats[key] = coerce_int(stats.get(key, default_value), default_value)
        return cls(
            name=clean_string(raw.get("name"), clean_string(name, "Unknown")),
            supply_stats=merged_stats,
            favor_flags=[
                cleaned
                for cleaned in (
                    clean_string(flag) for flag in normalize_list_value(raw.get("favor_flags"))
                )
                if cleaned
            ],
            completed_contracts=coerce_int(raw.get("completed_contracts")),
            player_favor=coerce_int(raw.get("player_favor")),
            extras=extras,
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "supply_stats": dict(self.supply_stats),
            "favor_flags": list(self.favor_flags),
            "completed_contracts": int(self.completed_contracts),
            "player_favor": int(self.player_favor),
        }
        data.update(self.extras)
        return data


@dataclass
class WorldStateRecord:
    version: int = WORLD_STATE_VERSION
    important_characters: dict[str, dict[str, Any]] = field(default_factory=dict)
    faction_leaders: dict[str, str] = field(default_factory=dict)
    character_lifecycles: dict[str, dict[str, Any]] = field(default_factory=dict)
    observations: list[dict[str, Any]] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Any) -> "WorldStateRecord":
        if isinstance(value, cls):
            return value

        raw = normalize_dict_value(value)
        known_keys = {
            "version",
            "important_characters",
            "faction_leaders",
            "character_lifecycles",
            "observations",
        }
        extras = {key: raw[key] for key in raw if key not in known_keys}
        return cls(
            version=coerce_int(raw.get("version"), WORLD_STATE_VERSION),
            important_characters=normalize_dict_value(raw.get("important_characters")),
            faction_leaders=normalize_dict_value(raw.get("faction_leaders")),
            character_lifecycles=normalize_dict_value(raw.get("character_lifecycles")),
            observations=[
                normalize_dict_value(entry)
                for entry in normalize_list_value(raw.get("observations"))
            ],
            extras=extras,
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "version": int(self.version),
            "important_characters": dict(self.important_characters),
            "faction_leaders": dict(self.faction_leaders),
            "character_lifecycles": dict(self.character_lifecycles),
            "observations": [dict(entry) for entry in self.observations],
        }
        data.update(self.extras)
        return data


def normalize_character_record(value: Any) -> CharacterSnapshot:
    return CharacterSnapshot.from_dict(value)


def _normalize_mission_record(value: Any) -> MissionRecord:
    return MissionRecord.from_dict(value)


def normalize_faction_record(value: Any, *, name: str | None = None) -> FactionRecord:
    return FactionRecord.from_dict(value, name=name)


def normalize_world_state_record(value: Any) -> WorldStateRecord:
    return WorldStateRecord.from_dict(value)


def normalize_mission_state(state: Any) -> dict[str, Any]:
    payload = normalize_dict_value(state)
    payload["version"] = coerce_int(payload.get("version"), MISSION_STATE_VERSION)
    payload["missions"] = [
        _normalize_mission_record(entry).to_dict()
        for entry in normalize_list_value(payload.get("missions"))
    ]
    return payload


def normalize_faction_state(state: Any) -> dict[str, Any]:
    payload = normalize_dict_value(state)
    payload["version"] = coerce_int(payload.get("version"), FACTION_STATE_VERSION)
    factions = normalize_dict_value(payload.get("factions"))
    payload["factions"] = {
        faction_name: normalize_faction_record(entry, name=faction_name).to_dict()
        for faction_name, entry in factions.items()
    }
    return payload


__all__ = [
    "normalize_character_record",
    "normalize_faction_record",
    "normalize_faction_state",
    "normalize_mission_state",
    "normalize_world_state_record",
]
