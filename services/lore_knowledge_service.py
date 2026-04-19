import random
import re
import threading

from config import (
    FACTION_DISPLAY_MAP,
    FACTION_KEY_MAP,
    FACTION_OPPOSITION_MAP,
    FACTION_OPPOSITION_MAP_DISPLAY,
    ROLE_TOKENS,
    WORLD_LORE_PATH,
)
from services.file_service import read_json_file
from services.lore_geography_service import (
    build_geography_summary,
    get_geography_entry,
    load_geography_data,
)
from services.utils import (
    clip_text,
    extract_environment_fields,
    normalize_faction_key,
    normalize_whitespace,
)

_WORLD_LORE_CACHE = None
_WORLD_LORE_LOCK = threading.Lock()


def _clean_lore_fragment(text):
    text = normalize_whitespace(text)
    if not text:
        return ""
    return re.sub(r"([.!?]){2,}", r"\1", text)


def _join_lore_fragments(parts):
    cleaned = []
    for part in parts:
        text = _clean_lore_fragment(part)
        if text:
            cleaned.append(text)
    if not cleaned:
        return ""

    result = cleaned[0]
    for part in cleaned[1:]:
        part = part.lstrip(" .!?")
        if result.endswith((".", "!", "?", ";", ":")):
            result += " " + part
        else:
            result += ". " + part
    return normalize_whitespace(result)


def _display_faction_name(faction_name):
    raw = normalize_whitespace(faction_name)
    if not raw:
        return ""
    key = raw.lower()
    if key in FACTION_DISPLAY_MAP:
        return FACTION_DISPLAY_MAP[key]

    normalized = normalize_faction_key(raw.replace("_", " "))
    for display, json_key in FACTION_KEY_MAP.items():
        if normalized == normalize_faction_key(display) or key == json_key:
            return FACTION_DISPLAY_MAP.get(json_key, display.title())

    return raw.replace("_", " ").title()


def load_knowledge_data():
    global _WORLD_LORE_CACHE
    if _WORLD_LORE_CACHE is not None:
        return _WORLD_LORE_CACHE

    with _WORLD_LORE_LOCK:
        if _WORLD_LORE_CACHE is not None:
            return _WORLD_LORE_CACHE

        raw = read_json_file(WORLD_LORE_PATH, default={}, log_label="world_lore.json")
        if isinstance(raw, dict):
            _WORLD_LORE_CACHE = raw
        else:
            _WORLD_LORE_CACHE = {}
    return _WORLD_LORE_CACHE


def _get_lore_value(data, key, default="", max_items=2, seed=None):
    value = data.get(key, default)
    if isinstance(value, list):
        if len(value) <= 1:
            return value[0] if value else default
        rng = random.Random(seed) if seed else random
        count = min(rng.randint(1, max_items), len(value))
        selected = rng.sample(value, count)
        return _join_lore_fragments([v for v in selected if v])
    return str(value) if value else default


def get_faction_data(faction_name):
    key = normalize_faction_key(faction_name)
    json_key = FACTION_KEY_MAP.get(key, key)
    lore = load_knowledge_data()
    factions = lore.get("kenshi_world_lore", {}).get("factions", {})
    return factions.get(json_key, {})


def build_role_knowledge_paragraph(race="Unknown", faction="Unknown", job="None", context=None):
    del race
    town, biome = extract_environment_fields(context)
    job_lower = str(job or "None").lower()
    faction_lower = str(faction or "Unknown").lower()
    role_text = (
        "They understand the practical routines, danger signs, "
        "and survival habits expected of ordinary people in this part of Kenshi."
    )

    if any(token in job_lower for token in ROLE_TOKENS["guard"]):
        role_text = (
            "They know patrol discipline, local law, chain of command, common crimes, "
            "and the threats that can turn a street, gate, or frontier post violent."
        )
    elif any(token in job_lower for token in ROLE_TOKENS["trader"]):
        role_text = (
            "They know which goods move fastest, what shortages raise prices, how guards and bribes"
            " affect trade, and which routes or scams decide whether a deal makes or loses cats."
        )
    elif any(token in job_lower for token in ROLE_TOKENS["wanderer"]):
        role_text = (
            "They know road hazards, predator signs, wound risks, useful supplies, "
            "and how fast a safe route can become a killing ground."
        )
    elif any(token in job_lower for token in ROLE_TOKENS["labor"]) or "slave" in faction_lower:
        role_text = (
            "They know hunger, labor routines, overseer habits, punishment patterns,"
            " and the practical rules that decide who works, who eats, and who gets sold."
        )
    elif any(token in job_lower for token in ROLE_TOKENS["specialist"]):
        role_text = (
            "They know where old technology surfaces, which ruins are worth the risk,"
            " and how ancient machines and salvage reshape power."
        )

    if town:
        return role_text + f" Their knowledge is shaped by daily life around {town}."
    if biome:
        return role_text + f" Their knowledge is shaped by survival in the {biome}."
    return role_text


def public_knowledge_levels(race="Unknown", faction="Unknown", job="None", context=None):
    del race
    del faction
    levels = {"common"}
    town, biome = extract_environment_fields(context)
    if town or biome:
        levels.add("regional")
    job_lower = str(job or "None").lower()
    if any(token in job_lower for token in ROLE_TOKENS["specialist"]):
        levels.add("specialist")
    return levels


def _build_faction_public_knowledge_text(faction, levels, seed=None):
    knowledge_parts = []
    desc = str(faction.get("description", "")).strip()
    if desc:
        knowledge_parts.append(desc)

    for level in ("common", "regional", "specialist"):
        if level not in levels:
            continue
        text = _get_lore_value(faction.get("knowledge", {}), level, seed=seed)
        if text:
            knowledge_parts.append(text)
        practical = _get_lore_value(faction.get("practical_knowledge", {}), level, seed=seed)
        if practical:
            knowledge_parts.append(practical)

    relations = faction.get("relations", {})
    if relations:
        relation_lines = []
        for rel_key, rel_text in relations.items():
            display_name = FACTION_DISPLAY_MAP.get(rel_key, rel_key.replace("_", " ").title())
            relation_lines.append(f"{display_name}: {rel_text}")
        if relation_lines:
            knowledge_parts.append("; ".join(relation_lines))

    return _join_lore_fragments(knowledge_parts)


def build_faction_lore_summary(faction_name, max_chars=260, seed=None):
    faction = get_faction_data(faction_name)
    if not faction:
        return ""

    summary = _build_faction_public_knowledge_text(
        faction,
        levels={"common", "regional"},
        seed=seed,
    )
    if not summary:
        return ""
    if max_chars and max_chars > 0:
        return clip_text(summary, max_chars)
    return summary


def build_faction_knowledge_bundle(
    faction_name, race="Unknown", job="None", context=None, seed=None
):
    faction = get_faction_data(faction_name)
    if not faction:
        return {"Knowledge": "", "FactionRules": "", "HiddenKnowledge": ""}

    levels = public_knowledge_levels(race, faction_name, job, context)
    public_text = _build_faction_public_knowledge_text(faction, levels, seed=seed)

    hidden_parts = []
    hidden = _get_lore_value(faction.get("knowledge", {}), "hidden", seed=seed)
    if hidden:
        hidden_parts.append(hidden)
    hidden_practical = _get_lore_value(faction.get("practical_knowledge", {}), "hidden", seed=seed)
    if hidden_practical:
        hidden_parts.append(hidden_practical)
    hidden_text = _join_lore_fragments(hidden_parts)

    laws = faction.get("laws", [])
    rules_text = _join_lore_fragments(laws) if laws else ""

    return {
        "Knowledge": public_text,
        "FactionRules": rules_text,
        "HiddenKnowledge": hidden_text,
    }


def _pick_faction_geography_summaries(faction_name, geography_data=None, context=None, limit=2):
    geography_data = geography_data or load_geography_data()
    locations = geography_data.get("locations", []) if isinstance(geography_data, dict) else []
    faction_key = faction_name.lower().replace("the ", "").strip()
    town_name, _biome = extract_environment_fields(context)
    selected = []
    seen = set()

    if town_name:
        town_entry = get_geography_entry(town_name, geography_data)
        if town_entry:
            selected.append(town_entry)
            seen.add(str(town_entry.get("name", town_name)).lower())

    for location in locations:
        location_name = str(location.get("name", "")).strip()
        control = str(location.get("controlling_faction", "")).lower().replace("the ", "").strip()
        if not location_name or not control:
            continue
        if faction_key and not (
            control == faction_key or faction_key in control or control in faction_key
        ):
            continue
        location_key = location_name.lower()
        if location_key in seen:
            continue
        seen.add(location_key)
        selected.append(location)
        if len(selected) >= limit:
            break

    return [build_geography_summary(loc, detail="regional") for loc in selected]


def _pick_canon_figures_for_faction(canon_characters, faction_name, limit=2):
    if not canon_characters:
        return []
    faction_key = faction_name.lower().replace("the ", "").strip()
    candidates = []
    seen = set()
    for key, record in canon_characters.items():
        if not isinstance(record, dict):
            continue
        record_faction_text = " ".join(
            str(record.get(field, ""))
            for field in ("Faction", "OriginFaction", "faction", "origin_faction")
        ).strip()
        record_key = record_faction_text.lower().replace("the ", "").strip()
        if not record_key or not (
            faction_key in record_key or record_key in faction_key or faction_key == record_key
        ):
            continue
        display_name = str(record.get("Name") or key or "").strip() or str(key).strip()
        if not display_name or display_name.lower() in seen:
            continue
        seen.add(display_name.lower())
        role_text = " ".join(
            str(record.get(field, ""))
            for field in ("Job", "OriginalGenericRole", "job", "original_generic_role")
        ).lower()
        leader_bonus = any(token in role_text for token in ROLE_TOKENS["leader"])
        role_label = str(
            record.get("Job")
            or record.get("OriginalGenericRole")
            or record.get("job")
            or record.get("original_generic_role")
            or "canon figure"
        ).strip()
        summary = (
            f"{display_name} ({role_label})"
            if role_label and role_label.lower() not in (display_name.lower(), "none", "unknown")
            else display_name
        )
        candidates.append((0 if leader_bonus else 1, display_name.lower(), summary))
    candidates.sort(key=lambda item: (item[0], item[1], item[2].lower()))
    return [summary for _, _, summary in candidates[:limit]]


def build_profile_world_knowledge_context(
    faction_name,
    race="Unknown",
    job="None",
    context=None,
    geography_data=None,
    canon_characters=None,
    seed=None,
):
    faction_bundle = build_faction_knowledge_bundle(
        faction_name, race=race, job=job, context=context, seed=seed
    )
    regional_summaries = _pick_faction_geography_summaries(
        faction_name, geography_data=geography_data, context=context, limit=2
    )
    canon_figures = _pick_canon_figures_for_faction(canon_characters, faction_name, limit=2)
    parts = []
    if faction_bundle.get("Knowledge"):
        parts.append(f"Faction knowledge: {faction_bundle['Knowledge']}")
    if faction_bundle.get("FactionRules"):
        parts.append(f"Faction rules: {faction_bundle['FactionRules']}")
    if regional_summaries:
        parts.append("Faction geography: " + "; ".join(regional_summaries))
    if canon_figures:
        parts.append("Canon figures: " + "; ".join(canon_figures))
    if faction_bundle.get("HiddenKnowledge"):
        parts.append(f"Subtext: {faction_bundle['HiddenKnowledge']}")
    return "\n".join(parts)


def build_common_knowledge(faction_name="", role_job="None", seed=None):
    del role_job
    all_paragraphs = []
    for opposing in _get_opposing_factions(faction_name)[:1]:
        opp_faction = get_faction_data(opposing)
        if not opp_faction:
            continue
        summary_bits = []
        desc = opp_faction.get("description", "")
        if desc:
            summary_bits.append(desc)
        common = _get_lore_value(opp_faction.get("knowledge", {}), "common", seed=seed)
        if common and common not in " ".join(summary_bits):
            summary_bits.append(common)
        summary = _join_lore_fragments(summary_bits)
        if summary:
            all_paragraphs.append(f"{_display_faction_name(opposing)}: {summary}")

    baseline = []
    lore = load_knowledge_data().get("kenshi_world_lore", {})
    history = lore.get("history", {})
    for _, empire_data in history.items():
        common = _get_lore_value(empire_data, "common", seed=seed)
        if common:
            baseline.append(common)
    current_age = _get_lore_value(lore.get("current_age", {}), "common", seed=seed)
    if current_age:
        baseline.append(current_age)
    creatures = lore.get("creatures", {})
    creature_facts = []
    for _, creature_data in creatures.items():
        desc = creature_data.get("description", "")
        if desc:
            creature_facts.append(desc)
    if creature_facts:
        baseline.append("Wildlife threats: " + "; ".join(creature_facts[:3]))

    baseline_text = _join_lore_fragments(baseline)
    common_parts = [baseline_text] if baseline_text else []
    common_parts.extend(all_paragraphs)
    return _join_lore_fragments(common_parts)


def build_regional_knowledge(context=None, geography_data=None, job="None", seed=None):
    geography_data = geography_data or load_geography_data()
    town, biome = extract_environment_fields(context)
    levels = public_knowledge_levels(context=context, job=job)
    pieces = []

    if not town and biome:
        pieces.append(
            f"They know the daily risks, travel limits, "
            f"and practical survival habits of the {biome}."
        )

    lore = load_knowledge_data().get("kenshi_world_lore", {})

    if biome:
        regions = lore.get("regions", {})
        uncontrolled = regions.get("uncontrolled", {})
        for zone_key, zone_data in uncontrolled.items():
            if (
                biome.lower() in zone_key
                or biome.lower() in zone_data.get("description", "").lower()
            ):
                desc = zone_data.get("description", "")
                if desc:
                    pieces.append(desc)
                danger = zone_data.get("danger_level", "")
                if danger:
                    pieces.append(f"Danger level: {danger}")

    if town:
        entry = get_geography_entry(town, geography_data)
        if entry:
            detail = "specialist" if "specialist" in levels else "regional"
            pieces.append(build_geography_summary(entry, detail=detail))
            connected = entry.get("connected_locations", [])[:2]
            if connected:
                pieces.append(
                    f"Nearby routes and travel talk often involve {', '.join(connected)}."
                )

    return _join_lore_fragments(pieces)


def build_default_hidden_knowledge_paragraph(
    race="Unknown", faction="Unknown", job="None", context=None
):
    del context
    faction_lower = str(faction or "Unknown").lower()
    race_lower = str(race or "").lower()
    job_lower = str(job or "None").lower()
    if "united cities" in faction_lower or "samurai" in job_lower:
        return (
            "They keep quiet about how much United Cities order depends on fear, debt,"
            " noble indulgence, and treating the poor as property "
            "through the open buying and selling of people."
        )
    if "holy nation" in faction_lower:
        return (
            "They know faith and purity are enforced with fear, and that the "
            "Holy Nation's mercy rarely survives contact with outsiders, women, or non-humans."
        )
    if "shek" in faction_lower or "shek" in race_lower:
        return (
            "They know Shek pride hides deep anxiety about weakness, decline, and "
            "whether endless violence will finish what their enemies began."
        )
    if "hive" in faction_lower or "hive" in race_lower:
        return (
            "They know Hive obedience, exile, and belonging are more fragile "
            "than outsiders realize, and some truths about queens or fogmen are not spoken lightly."
        )
    if "skeleton" in faction_lower or "skeleton" in race_lower:
        return (
            "They know there are older truths about the world and the empires before it, "
            "but speaking too plainly about them invites suspicion, panic, or worse."
        )
    if any(token in job_lower for token in ROLE_TOKENS["trader"]):
        return (
            "They know which shortages, monopolies, and quiet arrangements make people rich,"
            " and which truths about the market are safer left unsaid."
        )
    if any(token in job_lower for token in ROLE_TOKENS["combat"]):
        return (
            "They know which roads, ruins, and factions are deadlier than the public admits, "
            "and which orders are obeyed more out of fear than respect."
        )
    return (
        "They keep some harder truths to themselves: who really holds power, "
        "what dangers are closer than people admit, "
        "and which loyalties are bought instead of earned."
    )


def _get_opposing_factions(faction_name):
    faction = get_faction_data(faction_name)
    relations = faction.get("relations", {})
    if relations:
        return list(relations.keys())

    key = normalize_faction_key(faction_name)
    json_key = FACTION_KEY_MAP.get(key, key)
    return FACTION_OPPOSITION_MAP.get(json_key, [])


def build_knowledge_layers(
    race="Unknown", faction="Unknown", job="None", context=None, geography_data=None, seed=None
):
    geography_data = geography_data or load_geography_data()
    common_text = build_common_knowledge(faction_name=faction, role_job=job, seed=seed)
    faction_bundle = build_faction_knowledge_bundle(
        faction, race=race, job=job, context=context, seed=seed
    )
    faction_text = faction_bundle.get("Knowledge", "")
    regional_text = build_regional_knowledge(
        context=context, geography_data=geography_data, job=job, seed=seed
    )
    role_text = build_role_knowledge_paragraph(race=race, faction=faction, job=job, context=context)
    hidden_text = faction_bundle.get("HiddenKnowledge", "")
    faction_rules = faction_bundle.get("FactionRules", "")

    town, _biome = extract_environment_fields(context)
    if town and not hidden_text:
        geo = get_geography_entry(town, geography_data)
        hidden_text = str(geo.get("notes_hidden", "")).strip()

    if not common_text:
        common_text = (
            "They know the world is fractured, survival is hard, "
            + "and outside protected places, violence, hunger, and bad luck can kill anyone."
        )
    if not regional_text and town:
        regional_text = (
            f"They know the habits, tensions, and dangers that shape daily life around {town}."
        )

    default_hidden = build_default_hidden_knowledge_paragraph(race, faction, job, context)
    if hidden_text and default_hidden and default_hidden not in hidden_text:
        hidden_text = hidden_text + " " + default_hidden
    elif not hidden_text:
        hidden_text = default_hidden

    aggregate_parts = [p for p in [regional_text, faction_text, role_text, common_text] if p]
    aggregate = _join_lore_fragments(aggregate_parts)

    return {
        "CommonKnowledge": common_text,
        "RegionalKnowledge": regional_text,
        "FactionKnowledge": faction_text,
        "RoleKnowledge": role_text,
        "Knowledge": aggregate,
        "FactionRules": faction_rules,
        "HiddenKnowledge": hidden_text,
    }


def build_default_knowledge_paragraph(
    race="Unknown", faction="Unknown", job="None", context=None, seed=None
):
    layers = build_knowledge_layers(
        race=race,
        faction=faction,
        job=job,
        context=context,
        geography_data=load_geography_data(),
        seed=seed,
    )
    return layers.get("Knowledge") or build_role_knowledge_paragraph(
        race=race, faction=faction, job=job, context=context
    )


def build_default_knowledge_fields(
    race="Unknown", faction="Unknown", job="None", context=None, seed=None
):
    layers = build_knowledge_layers(
        race=race,
        faction=faction,
        job=job,
        context=context,
        geography_data=load_geography_data(),
        seed=seed,
    )
    if not layers.get("Knowledge"):
        layers["Knowledge"] = build_default_knowledge_paragraph(
            race, faction, job, context, seed=seed
        )
    if not layers.get("HiddenKnowledge"):
        layers["HiddenKnowledge"] = build_default_hidden_knowledge_paragraph(
            race, faction, job, context
        )
    return layers


def normalize_knowledge_fields(
    profile, race="Unknown", faction="Unknown", job="None", context=None, seed=None
):
    defaults = build_default_knowledge_fields(race, faction, job, context, seed=seed)
    for key in (
        "CommonKnowledge",
        "RegionalKnowledge",
        "FactionKnowledge",
        "RoleKnowledge",
        "Knowledge",
        "FactionRules",
        "HiddenKnowledge",
    ):
        profile[key] = defaults.get(key, profile.get(key, ""))
    profile["HiddenKnowledge"] = (
        defaults["HiddenKnowledge"] or str(profile.get("HiddenKnowledge", "")).strip()
    )
    return profile


def opposing_factions_for(faction_name):
    faction_lower = str(faction_name or "").lower().replace("the ", "").strip()
    return FACTION_OPPOSITION_MAP_DISPLAY.get(faction_lower, [])


def compress_lore_paragraphs(
    paragraphs, prefix=None, max_sentences=3, max_sentences_per_paragraph=2
):
    if not paragraphs:
        return ""
    sentences = []
    for paragraph in paragraphs:
        text = (
            paragraph.get("text", "").strip()
            if isinstance(paragraph, dict)
            else str(paragraph).strip()
        )
        if not text:
            continue
        parts = re.split(r"(?<=[.!?])\s+", text)
        sentences.extend(parts[:max_sentences_per_paragraph])
        if len(sentences) >= max_sentences:
            break
    result = " ".join(sentences[:max_sentences])
    if prefix:
        result = f"{prefix} {result}"
    return result


__all__ = [
    "load_knowledge_data",
    "get_faction_data",
    "build_role_knowledge_paragraph",
    "build_faction_lore_summary",
    "build_faction_knowledge_bundle",
    "build_profile_world_knowledge_context",
    "build_common_knowledge",
    "build_regional_knowledge",
    "build_default_hidden_knowledge_paragraph",
    "build_knowledge_layers",
    "build_default_knowledge_paragraph",
    "build_default_knowledge_fields",
    "normalize_knowledge_fields",
    "public_knowledge_levels",
    "opposing_factions_for",
    "compress_lore_paragraphs",
]
