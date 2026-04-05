from services.lore_geography_service import (
    build_geography_summary,
    get_geography_entry,
    load_geography_data,
)
from services.lore_selection_service import (
    compress_lore_paragraphs,
    extract_faction_lore_bundle,
    opposing_factions_for,
    pick_lore_paragraphs,
    public_knowledge_levels,
)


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


def build_deterministic_faction_knowledge(
    world_lore, faction_name, race="Unknown", job="None", context=None
):
    bundle = extract_faction_lore_bundle(world_lore, faction_name)
    if not bundle:
        return {"Knowledge": "", "FactionRules": "", "HiddenKnowledge": ""}

    levels = public_knowledge_levels(race, faction_name, job, context)
    knowledge_parts = []
    for key in (
        "overview",
        "common",
        "practical_common",
        "regional",
        "practical_regional",
        "specialist",
        "practical_specialist",
    ):
        if key in ("regional", "practical_regional") and "regional" not in levels:
            continue
        if key in ("specialist", "practical_specialist") and "specialist" not in levels:
            continue
        if key in ("common", "practical_common", "overview") or key in bundle:
            value = bundle.get(key, "")
            if value:
                knowledge_parts.append(value)

    public_text = compress_lore_paragraphs(
        [{"text": part} for part in knowledge_parts if part],
        max_sentences=5,
        max_sentences_per_paragraph=2,
    )
    hidden_text = compress_lore_paragraphs(
        [
            {"text": piece}
            for piece in [bundle.get("hidden", ""), bundle.get("practical_hidden", "")]
            if piece
        ],
        max_sentences=3,
        max_sentences_per_paragraph=3,
    )
    return {
        "Knowledge": public_text,
        "FactionRules": bundle.get("rules", ""),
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
        selected.append(location)
        seen.add(location_key)
        if len(selected) >= limit:
            break

    summaries = []
    for entry in selected[:limit]:
        summary = build_geography_summary(entry, detail="regional")
        if summary and summary not in summaries:
            summaries.append(summary)
    return summaries


def _pick_canon_figures_for_faction(canon_characters, faction_name, limit=2):
    if not isinstance(canon_characters, dict):
        return []
    faction_key = faction_name.lower().replace("the ", "").strip()
    if not faction_key:
        return []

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
    world_lore,
    faction_name,
    race="Unknown",
    job="None",
    context=None,
    geography_data=None,
    canon_characters=None,
):
    faction_bundle = build_deterministic_faction_knowledge(
        world_lore, faction_name, race=race, job=job, context=context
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


def build_common_knowledge(world_lore, faction_name="", role_job="None"):
    del role_job
    paragraphs = extract_faction_lore_bundle(world_lore, faction_name)
    all_paragraphs = []
    for opposing in opposing_factions_for(faction_name)[:3]:
        bundle = extract_faction_lore_bundle(world_lore, opposing)
        summary_bits = []
        if bundle.get("overview"):
            summary_bits.append(bundle["overview"])
        if bundle.get("common") and bundle["common"] not in " ".join(summary_bits):
            summary_bits.append(bundle["common"])
        summary = compress_lore_paragraphs(
            [{"text": " ".join(summary_bits)}], max_sentences=2, max_sentences_per_paragraph=2
        )
        if summary:
            all_paragraphs.append(f"{opposing}: {summary}")

    baseline = []
    for paragraph in pick_lore_paragraphs(world_lore, limit=6):
        if (
            paragraph.get("section_type") in ("history", "current_age", "creatures", "technology")
            and paragraph.get("level") == "common"
        ):
            baseline.append(paragraph)
    baseline_text = compress_lore_paragraphs(
        baseline, max_sentences=3, max_sentences_per_paragraph=1
    )
    common_parts = [baseline_text] if baseline_text else []
    if paragraphs.get("overview"):
        common_parts.append(paragraphs["overview"])
    common_parts.extend(all_paragraphs)
    return compress_lore_paragraphs(
        [{"text": part} for part in common_parts if part],
        max_sentences=6,
        max_sentences_per_paragraph=2,
    )


def build_regional_knowledge(context=None, world_lore="", geography_data=None, job="None"):
    geography_data = geography_data or load_geography_data()
    town, biome = _environment_fields(context)
    levels = public_knowledge_levels(context=context, job=job)
    pieces = []
    if not town and biome:
        pieces.append(
            f"They know the daily risks, travel limits, "
            f"and practical survival habits of the {biome}."
        )

    regional_candidates = []
    if world_lore:
        for paragraph in pick_lore_paragraphs(
            world_lore, context=context, job=job, hidden=False, limit=6
        ):
            if paragraph.get("subheading") == "Faction Laws" or paragraph.get("level") == "hidden":
                continue
            paragraph_level = paragraph.get("level")
            if paragraph_level and paragraph_level not in levels:
                continue
            haystack = f"{paragraph.get('heading', '')} {paragraph.get('text', '')}".lower()
            if biome and biome.lower() in haystack:
                regional_candidates.append(paragraph)
            elif town and town.lower() in haystack:
                regional_candidates.append(paragraph)

    if not regional_candidates:
        regional_candidates = pick_lore_paragraphs(
            world_lore, context=context, job=job, hidden=False, limit=2
        )
    regional_lore = compress_lore_paragraphs(
        regional_candidates, max_sentences=3, max_sentences_per_paragraph=2
    )
    if regional_lore:
        pieces.append(regional_lore)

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

    return compress_lore_paragraphs(
        [{"text": part} for part in pieces if part], max_sentences=5, max_sentences_per_paragraph=2
    )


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


def build_knowledge_layers(
    race="Unknown", faction="Unknown", job="None", context=None, world_lore="", geography_data=None
):
    geography_data = geography_data or load_geography_data()
    common_text = (
        build_common_knowledge(world_lore, faction_name=faction, role_job=job) if world_lore else ""
    )
    faction_bundle = (
        build_deterministic_faction_knowledge(
            world_lore, faction, race=race, job=job, context=context
        )
        if world_lore
        else {}
    )
    faction_text = faction_bundle.get("Knowledge", "")
    regional_text = build_regional_knowledge(
        context=context, world_lore=world_lore, geography_data=geography_data, job=job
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
        hidden_text = compress_lore_paragraphs(
            [{"text": hidden_text}, {"text": default_hidden}],
            max_sentences=4,
            max_sentences_per_paragraph=2,
        )
    elif not hidden_text:
        hidden_text = default_hidden

    aggregate = compress_lore_paragraphs(
        [{"text": part} for part in [regional_text, faction_text, role_text, common_text] if part],
        max_sentences=8,
        max_sentences_per_paragraph=2,
    )
    return {
        "CommonKnowledge": common_text,
        "RegionalKnowledge": regional_text,
        "FactionKnowledge": faction_text,
        "RoleKnowledge": role_text,
        "Knowledge": aggregate,
        "FactionRules": faction_rules,
        "HiddenKnowledge": hidden_text,
    }


def build_default_knowledge_paragraph(race="Unknown", faction="Unknown", job="None", context=None):
    layers = build_knowledge_layers(
        race=race,
        faction=faction,
        job=job,
        context=context,
        world_lore="",
        geography_data=load_geography_data(),
    )
    return layers.get("Knowledge") or build_role_knowledge_paragraph(
        race=race, faction=faction, job=job, context=context
    )


def build_default_knowledge_fields(
    race="Unknown", faction="Unknown", job="None", context=None, world_lore=""
):
    layers = build_knowledge_layers(
        race=race,
        faction=faction,
        job=job,
        context=context,
        world_lore=world_lore,
        geography_data=load_geography_data(),
    )
    if not layers.get("Knowledge"):
        layers["Knowledge"] = build_default_knowledge_paragraph(race, faction, job, context)
    if not layers.get("HiddenKnowledge"):
        layers["HiddenKnowledge"] = build_default_hidden_knowledge_paragraph(
            race, faction, job, context
        )
    return layers


def normalize_knowledge_fields(
    profile, race="Unknown", faction="Unknown", job="None", context=None, world_lore=""
):
    defaults = build_default_knowledge_fields(race, faction, job, context, world_lore=world_lore)
    if world_lore:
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

    public_text = str(profile.get("Knowledge", "")).strip()
    hidden_text = str(profile.get("HiddenKnowledge", "")).strip()
    faction_rules = str(profile.get("FactionRules", "")).strip()
    generic_public = (
        not public_text
        or public_text.lower().startswith("they know ")
        or public_text == build_default_knowledge_paragraph(race, faction, job, context)
    )
    generic_hidden = not hidden_text

    for key in ("CommonKnowledge", "RegionalKnowledge", "FactionKnowledge", "RoleKnowledge"):
        if not str(profile.get(key, "")).strip():
            profile[key] = defaults.get(key, "")
    profile["Knowledge"] = defaults["Knowledge"] if generic_public else public_text
    profile["FactionRules"] = defaults["FactionRules"] if not faction_rules else faction_rules
    profile["HiddenKnowledge"] = defaults["HiddenKnowledge"] if generic_hidden else hidden_text
    return profile


__all__ = [
    "build_default_hidden_knowledge_paragraph",
    "build_default_knowledge_fields",
    "build_default_knowledge_paragraph",
    "build_deterministic_faction_knowledge",
    "build_profile_world_knowledge_context",
    "build_knowledge_layers",
    "build_regional_knowledge",
    "build_role_knowledge_paragraph",
    "normalize_knowledge_fields",
]
