from dataclasses import dataclass, field
from typing import Any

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


def _clean_text(value: Any, default: str = "") -> str:
    text = str(value or "").strip()
    return text or default


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        return int(value if value not in (None, "") else default)
    except Exception:
        return default


def _copy_dict(value: Any) -> dict[str, Any]:
    return dict(value or {})


def _copy_list(value: Any) -> list[Any]:
    return list(value or [])


@dataclass
class CharacterSnapshot:
    id: str = ""
    name: str = ""
    race: str = "Unknown"
    sex: str = "Unknown"
    faction: str = "Unknown"
    origin_faction: str = "Unknown"
    job: str = "None"
    previous_identity: str = ""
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

        raw = _copy_dict(value)
        known_keys = {
            "ID",
            "Name",
            "Race",
            "Sex",
            "Faction",
            "OriginFaction",
            "Job",
            "PreviousIdentity",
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
            id=_clean_text(raw.get("ID"), _clean_text(raw.get("id"))),
            name=_clean_text(raw.get("Name"), _clean_text(raw.get("name"))),
            race=_clean_text(raw.get("Race"), "Unknown"),
            sex=_clean_text(raw.get("Sex"), "Unknown"),
            faction=_clean_text(raw.get("Faction"), "Unknown"),
            origin_faction=_clean_text(raw.get("OriginFaction"), "Unknown"),
            job=_clean_text(raw.get("Job"), "None"),
            previous_identity=_clean_text(
                raw.get("PreviousIdentity"),
                _clean_text(raw.get("OriginalGenericRole"), _clean_text(raw.get("OriginalName"))),
            ),
            is_animal=bool(raw.get("IsAnimal")),
            personality=_clean_text(raw.get("Personality"), "Unknown"),
            backstory=_clean_text(raw.get("Backstory"), "Unknown"),
            speech_quirks=_clean_text(raw.get("SpeechQuirks")),
            common_knowledge=_clean_text(raw.get("CommonKnowledge")),
            regional_knowledge=_clean_text(raw.get("RegionalKnowledge")),
            faction_knowledge=_clean_text(raw.get("FactionKnowledge")),
            role_knowledge=_clean_text(raw.get("RoleKnowledge")),
            knowledge=_clean_text(raw.get("Knowledge")),
            faction_rules=_clean_text(raw.get("FactionRules")),
            hidden_knowledge=_clean_text(raw.get("HiddenKnowledge")),
            conversation_history=[str(item) for item in _copy_list(raw.get("ConversationHistory"))],
            memory_summary=_clean_text(raw.get("MemorySummary")),
            memories=_copy_dict(raw.get("memories")),
            relation=_coerce_int(raw.get("Relation")),
            needs_profile_generation=bool(raw.get("NeedsProfileGeneration")),
            has_llm_profile=bool(raw.get("HasLLMProfile")),
            profile_tier=_clean_text(raw.get("ProfileTier")),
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
            "PreviousIdentity": self.previous_identity,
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
    type: str = "delivery"
    status: str = "offered"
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
    pending_transfers: list[dict[str, Any]] = field(default_factory=list)
    last_transfer_debug: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Any) -> "MissionRecord":
        if isinstance(value, cls):
            return value

        raw = _copy_dict(value)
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
            "pending_transfers",
            "last_transfer_debug",
            "notes",
        }
        extras = {key: raw[key] for key in raw if key not in known_keys}
        return cls(
            id=_clean_text(raw.get("id")),
            type=_clean_text(raw.get("type"), "delivery"),
            status=_clean_text(raw.get("status"), "offered"),
            repeatable=bool(raw.get("repeatable")),
            giver_name=_clean_text(raw.get("giver_name")),
            giver_storage_id=_clean_text(raw.get("giver_storage_id")),
            giver_faction=_clean_text(raw.get("giver_faction"), "Unknown"),
            giver_job=_clean_text(raw.get("giver_job"), "None"),
            giver_importance=_coerce_int(raw.get("giver_importance"), 1),
            title=_clean_text(raw.get("title")),
            description=_clean_text(raw.get("description")),
            requested_items=[_copy_dict(entry) for entry in _copy_list(raw.get("requested_items"))],
            requested_cats=_coerce_int(raw.get("requested_cats")),
            paid_cats=_coerce_int(raw.get("paid_cats")),
            rewards=_copy_dict(raw.get("rewards")),
            created_day=_coerce_int(raw.get("created_day")),
            updated_day=_coerce_int(raw.get("updated_day")),
            completed_day=raw.get("completed_day"),
            reward_claimed=bool(raw.get("reward_claimed")),
            reward_effects_applied=_copy_dict(raw.get("reward_effects_applied")),
            pending_transfers=[
                _copy_dict(entry) for entry in _copy_list(raw.get("pending_transfers"))
            ],
            last_transfer_debug=_copy_dict(raw.get("last_transfer_debug")),
            notes=[_clean_text(note) for note in _copy_list(raw.get("notes"))],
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
            "pending_transfers": [dict(entry) for entry in self.pending_transfers],
            "last_transfer_debug": dict(self.last_transfer_debug),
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

        raw = _copy_dict(value)
        known_keys = {"name", "supply_stats", "favor_flags", "completed_contracts", "player_favor"}
        extras = {key: raw[key] for key in raw if key not in known_keys}
        stats = _copy_dict(raw.get("supply_stats"))
        merged_stats = dict(DEFAULT_FACTION_SUPPLY_STATS)
        for key, default_value in DEFAULT_FACTION_SUPPLY_STATS.items():
            merged_stats[key] = _coerce_int(stats.get(key, default_value), default_value)
        return cls(
            name=_clean_text(raw.get("name"), _clean_text(name, "Unknown")),
            supply_stats=merged_stats,
            favor_flags=[
                cleaned
                for cleaned in (_clean_text(flag) for flag in _copy_list(raw.get("favor_flags")))
                if cleaned
            ],
            completed_contracts=_coerce_int(raw.get("completed_contracts")),
            player_favor=_coerce_int(raw.get("player_favor")),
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

        raw = _copy_dict(value)
        known_keys = {
            "version",
            "important_characters",
            "faction_leaders",
            "character_lifecycles",
            "observations",
        }
        extras = {key: raw[key] for key in raw if key not in known_keys}
        return cls(
            version=_coerce_int(raw.get("version"), WORLD_STATE_VERSION),
            important_characters=_copy_dict(raw.get("important_characters")),
            faction_leaders=_copy_dict(raw.get("faction_leaders")),
            character_lifecycles=_copy_dict(raw.get("character_lifecycles")),
            observations=[_copy_dict(entry) for entry in _copy_list(raw.get("observations"))],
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


def normalize_mission_record(value: Any) -> MissionRecord:
    return MissionRecord.from_dict(value)


def normalize_faction_record(value: Any, *, name: str | None = None) -> FactionRecord:
    return FactionRecord.from_dict(value, name=name)


def normalize_world_state_record(value: Any) -> WorldStateRecord:
    return WorldStateRecord.from_dict(value)


def normalize_mission_state(state: Any) -> dict[str, Any]:
    payload = _copy_dict(state)
    payload["version"] = _coerce_int(payload.get("version"), MISSION_STATE_VERSION)
    payload["missions"] = [
        normalize_mission_record(entry).to_dict() for entry in _copy_list(payload.get("missions"))
    ]
    return payload


def normalize_faction_state(state: Any) -> dict[str, Any]:
    payload = _copy_dict(state)
    payload["version"] = _coerce_int(payload.get("version"), FACTION_STATE_VERSION)
    factions = _copy_dict(payload.get("factions"))
    payload["factions"] = {
        faction_name: normalize_faction_record(entry, name=faction_name).to_dict()
        for faction_name, entry in factions.items()
    }
    return payload
