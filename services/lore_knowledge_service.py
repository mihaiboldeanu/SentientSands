from config import WORLD_LORE_PATH
from services.file_service import read_json_file
from services.lore_geography_service import (
    build_geography_summary,
    get_geography_entry,
    load_geography_data,
)
import re
import random

_WORLD_LORE_CACHE = None

FACTION_KEY_MAP = {
    "holy nation": "holy_nation",
    "united cities": "united_cities",
    "traders guild": "traders_guild",
    "shek kingdom": "shek_kingdom",
    "hive": "hive",
    "skeletons": "skeletons",
}


def load_knowledge_data():
    global _WORLD_LORE_CACHE
    if _WORLD_LORE_CACHE is not None:
        return _WORLD_LORE_CACHE

    raw = read_json_file(WORLD_LORE_PATH, default={}, log_label="world_lore.json")
    if isinstance(raw, dict):
        _WORLD_LORE_CACHE = raw
    else:
        _WORLD_LORE_CACHE = {}
    return _WORLD_LORE_CACHE


def get_world_lore_overview(seed=None):
    lore = load_knowledge_data()
    overview = lore.get("kenshi_world_lore", {}).get("overview", "")
    if isinstance(overview, list):
        if seed is not None:
            rng = random.Random(seed)
            return rng.choice(overview) if overview else ""
        return random.choice(overview) if overview else ""
    return overview


def _get_lore_value(data, key, default="", max_items=3, seed=None):
    value = data.get(key, default)
    rng = random.Random(seed) if seed else random
    if isinstance(value, list):
        if len(value) <= 1:
            return value[0] if value else default
        count = min(rng.randint(1, max_items), len(value))
        selected = rng.sample(value, count)
        return ". ".join([v for v in selected if v])
    return str(value) if value else default


def _normalize_faction_key(faction_name):
    if not faction_name:
        return ""
    return faction_name.lower().replace("the ", "").strip().replace("'", "")


def get_faction_data(faction_name):
    key = _normalize_faction_key(faction_name)
    json_key = FACTION_KEY_MAP.get(key, key)
    lore = load_knowledge_data()
    factions = lore.get("kenshi_world_lore", {}).get("factions", {})
    return factions.get(json_key, {})


def get_faction_knowledge(faction_name, level="common", seed=None):
    faction = get_faction_data(faction_name)
    knowledge = faction.get("knowledge", {})
    return _get_lore_value(knowledge, level, seed=seed)


def get_faction_practical_knowledge(faction_name, level="common", seed=None):
    faction = get_faction_data(faction_name)
    practical = faction.get("practical_knowledge", {})
    return _get_lore_value(practical, level, seed=seed)


def get_faction_laws(faction_name):
    faction = get_faction_data(faction_name)
    return faction.get("laws", [])


def get_faction_leaders(faction_name):
    faction = get_faction_data(faction_name)
    return faction.get("leaders", [])


def get_faction_relations(faction_name):
    faction = get_faction_data(faction_name)
    return faction.get("relations", {})


def get_faction_description(faction_name):
    faction = get_faction_data(faction_name)
    return faction.get("description", "")


def get_faction_cities(faction_name):
    faction = get_faction_data(faction_name)
    return faction.get("cities", [])


def get_faction_regions(faction_name):
    faction = get_faction_data(faction_name)
    return faction.get("regions", [])


def get_faction_keywords(faction_name):
    faction = get_faction_data(faction_name)
    return faction.get("keywords", [])


def get_region_data(region_name):
    lore = load_knowledge_data()
    regions = lore.get("kenshi_world_lore", {}).get("regions", {})
    controlled = regions.get("controlled", {})
    uncontrolled = regions.get("uncontrolled", {})

    key = region_name.lower().strip()
    for faction_key, faction_data in controlled.items():
        if key in [r.lower() for r in faction_data.get("regions", [])]:
            return {"name": region_name, "faction": faction_key, "controlled": True, **faction_data}

    if key in uncontrolled:
        return {"name": region_name, "controlled": False, **uncontrolled[key]}

    return {}


def get_danger_zone_data(zone_name):
    lore = load_knowledge_data()
    danger_zones = lore.get("kenshi_world_lore", {}).get("regions", {}).get("danger_zones", {})
    key = zone_name.lower().replace(" ", "_").strip()
    return danger_zones.get(key, {})


def get_creature_data(creature_name):
    lore = load_knowledge_data()
    creatures = lore.get("kenshi_world_lore", {}).get("creatures", {})
    key = creature_name.lower().replace(" ", "_").strip()
    return creatures.get(key, {})


def get_technology_info(level="common"):
    lore = load_knowledge_data()
    tech = lore.get("kenshi_world_lore", {}).get("technology", {})
    return tech.get(level, "")


def get_history_info(empire="first_empire", level="common"):
    lore = load_knowledge_data()
    history = lore.get("kenshi_world_lore", {}).get("history", {})
    empire_data = history.get(empire, {})
    return empire_data.get(level, "")


def get_minor_faction_info(name=""):
    lore = load_knowledge_data()
    minor = lore.get("kenshi_world_lore", {}).get("minor_factions", {})
    if not name:
        return minor
    key = name.lower().replace(" ", "_")
    groups = minor.get("notable_groups", {})
    return groups.get(key, {})


def _environment_fields(context=None):
    context = context if isinstance(context, dict) else {}
    environment = context.get("environment", {})
    if not isinstance(environment, dict):
        return "", ""
    return str(environment.get("town_name", "")).strip(), str(environment.get("biome", "")).strip()


def build_role_knowledge_paragraph(race="Unknown", faction="Unknown", job="None", context=None):
    del race
    town, biome = _environment_fields(context)
    job_lower = str(job or "None").lower()
    faction_lower = str(faction or "Unknown").lower()
    role_text = (
        "They understand the practical routines, danger signs, "
        "and survival habits expected of ordinary people in this part of Kenshi."
    )

    if any(
        token in job_lower
        for token in (
            "samurai",
            "guard",
            "captain",
            "soldier",
            "sentinel",
            "paladin",
            "police",
            "high paladin",
            "hundred guardians",
            "shek warrior",
            "shek scout",
            "kamikaze",
        )
    ):
        role_text = (
            "They know patrol discipline, local law, chain of command, common crimes, "
            "and the threats that can turn a street, gate, or frontier post violent."
        )
    elif any(
        token in job_lower for token in ("trader", "merchant", "shopkeeper", "bartender", "barman")
    ):
        role_text = (
            "They know which goods move fastest, what shortages raise prices, how guards and bribes"
            " affect trade, and which routes or scams decide whether a deal makes or loses cats."
        )
    elif any(
        token in job_lower for token in ("hunter", "mercenary", "scout", "drifter", "wanderer")
    ):
        role_text = (
            "They know road hazards, predator signs, wound risks, useful supplies, "
            "and how fast a safe route can become a killing ground."
        )
    elif (
        any(token in job_lower for token in ("slave", "servant", "labor", "worker", "farmer"))
        or "slave" in faction_lower
    ):
        role_text = (
            "They know hunger, labor routines, overseer habits, punishment patterns,"
            " and the practical rules that decide who works, who eats, and who gets sold."
        )
    elif any(token in job_lower for token in ("tech hunter", "machinist", "scholar", "engineer")):
        role_text = (
            "They know where old technology surfaces, which ruins are worth the risk,"
            " and how ancient machines and salvage reshape power."
        )

    if town:
        return role_text + f" Their knowledge is shaped by daily life around {town}."
    if biome:
        return role_text + f" Their knowledge is shaped by survival in the {biome}."
    return role_text


def _public_knowledge_levels(race="Unknown", faction="Unknown", job="None", context=None):
    levels = {"common"}
    context = context if isinstance(context, dict) else {}
    environment = context.get("environment", {})
    if not isinstance(environment, dict):
        environment = {}
    town = str(environment.get("town_name", "")).strip()
    biome = str(environment.get("biome", "")).strip()
    if town or biome:
        levels.add("regional")
    job_lower = str(job or "None").lower()
    if any(
        token in job_lower
        for token in (
            "samurai",
            "guard",
            "captain",
            "soldier",
            "sentinel",
            "paladin",
            "police",
            "high paladin",
            "hundred guardians",
            "tech hunter",
            "machinist",
            "scholar",
            "engineer",
        )
    ):
        levels.add("specialist")
    return levels


def build_faction_knowledge_bundle(
    faction_name, race="Unknown", job="None", context=None, seed=None
):
    faction = get_faction_data(faction_name)
    if not faction:
        return {"Knowledge": "", "FactionRules": "", "HiddenKnowledge": ""}

    levels = _public_knowledge_levels(race, faction_name, job, context)

    knowledge_parts = []
    desc = faction.get("description", "")
    if desc:
        knowledge_parts.append(desc)

    for level in ["common", "regional", "specialist"]:
        if level in levels:
            text = _get_lore_value(faction.get("knowledge", {}), level, seed=seed)
            if text:
                knowledge_parts.append(text)
            practical = _get_lore_value(faction.get("practical_knowledge", {}), level, seed=seed)
            if practical:
                knowledge_parts.append(practical)

    public_text = ". ".join([p for p in knowledge_parts if p])

    hidden_parts = []
    hidden = _get_lore_value(faction.get("knowledge", {}), "hidden", seed=seed)
    if hidden:
        hidden_parts.append(hidden)
    hidden_practical = _get_lore_value(faction.get("practical_knowledge", {}), "hidden", seed=seed)
    if hidden_practical:
        hidden_parts.append(hidden_practical)
    hidden_text = ". ".join([p for p in hidden_parts if p])

    laws = faction.get("laws", [])
    rules_text = ". ".join(laws) if laws else ""

    return {
        "Knowledge": public_text,
        "FactionRules": rules_text,
        "HiddenKnowledge": hidden_text,
    }


def _pick_faction_geography_summaries(faction_name, geography_data=None, context=None, limit=2):
    geography_data = geography_data or load_geography_data()
    locations = geography_data.get("locations", []) if isinstance(geography_data, dict) else []
    faction_key = faction_name.lower().replace("the ", "").strip()
    town_name, _biome = _environment_fields(context)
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
    leader_tokens = {
        "leader",
        "boss",
        "chief",
        "lord",
        "king",
        "queen",
        "emperor",
        "inquisitor",
        "general",
        "captain",
        "archon",
        "commander",
        "head",
    }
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
            str(record.get(field, "")) for field in ("Job", "Title", "Role", "job", "title", "role")
        ).lower()
        leader_bonus = any(token in role_text for token in leader_tokens)
        role_label = str(
            record.get("Job") or record.get("Title") or record.get("Role") or "canon figure"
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
    for opposing in _get_opposing_factions(faction_name)[:3]:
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
        summary = ". ".join([s for s in summary_bits if s])
        if summary:
            all_paragraphs.append(f"{opposing}: {summary}")

    baseline = []
    lore = load_knowledge_data().get("kenshi_world_lore", {})
    history = lore.get("history", {})
    for empire_key, empire_data in history.items():
        common = _get_lore_value(empire_data, "common", seed=seed)
        if common:
            baseline.append(common)
    current_age = _get_lore_value(lore.get("current_age", {}), "common", seed=seed)
    if current_age:
        baseline.append(current_age)
    creatures = lore.get("creatures", {})
    creature_facts = []
    for creature_key, creature_data in creatures.items():
        desc = creature_data.get("description", "")
        if desc:
            creature_facts.append(desc)
    if creature_facts:
        baseline.append("Wildlife threats: " + "; ".join(creature_facts[:3]))

    baseline_text = ". ".join([b for b in baseline if b])
    common_parts = [baseline_text] if baseline_text else []
    common_parts.extend(all_paragraphs)
    return ". ".join([p for p in common_parts if p])


def build_regional_knowledge(context=None, geography_data=None, job="None", seed=None):
    geography_data = geography_data or load_geography_data()
    town, biome = _environment_fields(context)
    levels = _public_knowledge_levels(context=context, job=job)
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

    return ". ".join([p for p in pieces if p])


def build_default_hidden_knowledge_paragraph(
    race="Unknown", faction="Unknown", job="None", context=None
):
    del context
    faction_lower = str(faction or "Unknown").lower()
    race_lower = str(race or "").lower()
    job_lower = str(job or "None").lower()
    if "united cities" in faction_lower or "samurai" in job_lower:
        return "They keep quiet about how much United Cities order depends on fear, debt, noble indulgence, and treating the poor as property through the open buying and selling of people."
    if "holy nation" in faction_lower:
        return "They know faith and purity are enforced with fear, and that the Holy Nation's mercy rarely survives contact with outsiders, women, or non-humans."
    if "shek" in faction_lower or "shek" in race_lower:
        return "They know Shek pride hides deep anxiety about weakness, decline, and whether endless violence will finish what their enemies began."
    if "hive" in faction_lower or "hive" in race_lower:
        return "They know Hive obedience, exile, and belonging are more fragile than outsiders realize, and some truths about queens or fogmen are not spoken lightly."
    if "skeleton" in faction_lower or "skeleton" in race_lower:
        return "They know there are older truths about the world and the empires before it, but speaking too plainly about them invites suspicion, panic, or worse."
    if any(
        token in job_lower for token in ("trader", "merchant", "shopkeeper", "bartender", "barman")
    ):
        return "They know which shortages, monopolies, and quiet arrangements make people rich, and which truths about the market are safer left unsaid."
    if any(
        token in job_lower
        for token in ("guard", "soldier", "captain", "mercenary", "hunter", "scout")
    ):
        return "They know which roads, ruins, and factions are deadlier than the public admits, and which orders are obeyed more out of fear than respect."
    return "They keep some harder truths to themselves: who really holds power, what dangers are closer than people admit, and which loyalties are bought instead of earned."


def _get_opposing_factions(faction_name):
    relations = get_faction_relations(faction_name)
    if relations:
        return list(relations.keys())

    opposition_map = {
        "holy nation": ["skeletons", "hive", "shek_kingdom", "flotsam_ninjas"],
        "united_cities": ["holy_nation", "bandits", "rebels"],
        "shek_kingdom": ["holy_nation"],
        "hive": ["holy_nation", "southern_hive"],
        "skeletons": ["holy_nation"],
        "traders_guild": ["bandits", "raiders"],
    }
    key = _normalize_faction_key(faction_name)
    json_key = FACTION_KEY_MAP.get(key, key)
    return opposition_map.get(json_key, [])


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

    town, _biome = _environment_fields(context)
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
    aggregate = ". ".join(aggregate_parts)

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


def public_knowledge_levels(race="Unknown", faction="Unknown", job="None", context=None):
    levels = {"common"}
    context = context if isinstance(context, dict) else {}
    environment = context.get("environment", {})
    if not isinstance(environment, dict):
        environment = {}
    town = str(environment.get("town_name", "")).strip()
    biome = str(environment.get("biome", "")).strip()
    if town or biome:
        levels.add("regional")
    job_lower = str(job or "None").lower()
    if any(
        token in job_lower
        for token in (
            "samurai",
            "guard",
            "captain",
            "soldier",
            "sentinel",
            "paladin",
            "police",
            "high paladin",
            "hundred guardians",
            "tech hunter",
            "machinist",
            "scholar",
            "engineer",
        )
    ):
        levels.add("specialist")
    return levels


def opposing_factions_for(faction_name):
    faction_lower = str(faction_name or "").lower().replace("the ", "").strip()
    opposition_map = {
        "holy nation": ["United Cities", "Shek Kingdom", "The Hive", "Flotsam Ninjas"],
        "united cities": ["Holy Nation", "Dust Bandits", "Red Sabre"],
        "shek kingdom": ["Holy Nation"],
        "hive": ["Holy Nation"],
        "skeletons": ["Holy Nation"],
        "traders guild": ["Dust Bandits", "Stone Rats"],
    }
    return opposition_map.get(faction_lower, [])


def normalize_faction_key(faction_name):
    if not faction_name:
        return ""
    return faction_name.lower().replace("the ", "").strip().replace("'", "")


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
    "get_world_lore_overview",
    "get_faction_data",
    "get_faction_knowledge",
    "get_faction_practical_knowledge",
    "get_faction_laws",
    "get_faction_leaders",
    "get_faction_relations",
    "get_faction_description",
    "get_faction_cities",
    "get_faction_regions",
    "get_faction_keywords",
    "get_region_data",
    "get_danger_zone_data",
    "get_creature_data",
    "get_technology_info",
    "get_history_info",
    "get_minor_faction_info",
    "build_role_knowledge_paragraph",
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
    "normalize_faction_key",
    "compress_lore_paragraphs",
]
