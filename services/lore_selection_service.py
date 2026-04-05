import re

from services.faction_service import load_faction_metadata


def normalize_faction_key(value):
    text = re.sub(r"[^a-z0-9 ]+", " ", str(value or "").lower())
    text = re.sub(r"\bthe\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def opposing_factions_for(faction_name):
    faction_key = normalize_faction_key(faction_name)
    mapping = {
        "holy nation": ["United Cities", "Shek Kingdom", "Western Hive"],
        "united cities": ["The Holy Nation", "Shek Kingdom", "Anti-Slavers"],
        "shek kingdom": ["The Holy Nation", "United Cities"],
        "western hive": ["The Holy Nation"],
        "southern hive": ["The Holy Nation", "United Cities"],
        "skeletons": ["The Holy Nation", "United Cities"],
        "anti slavers": ["United Cities", "Slave Traders", "Traders Guild"],
        "traders guild": ["Anti-Slavers", "The Holy Nation", "Shek Kingdom"],
        "slave traders": ["Anti-Slavers", "The Holy Nation", "Shek Kingdom"],
    }
    major_factions = load_faction_metadata().keys()
    return mapping.get(
        faction_key,
        [faction for faction in major_factions if normalize_faction_key(faction) != faction_key][
            :3
        ],
    )


def split_world_lore_paragraphs(world_lore):
    if not world_lore:
        return []

    paragraphs = []
    heading = ""
    current_lines = []
    level = None
    subheading = ""
    level_prefixes = {
        "common knowledge:": "common",
        "regional knowledge:": "regional",
        "specialist knowledge:": "specialist",
        "hidden knowledge:": "hidden",
        "common:": "common",
        "regional:": "regional",
        "specialist:": "specialist",
        "hidden:": "hidden",
    }

    def classify_section_type(current_heading):
        heading_key = normalize_faction_key(current_heading)
        if heading_key in {"holy nation", "united cities", "shek kingdom", "hive", "skeletons"}:
            return "faction"
        if current_heading in ("The First Empire", "The Second Empire", "The Current Age"):
            return "history" if "empire" in current_heading.lower() else "current_age"
        if current_heading in ("Regions and Control", "Danger Zones"):
            return "region"
        if current_heading == "Creatures of Kenshi":
            return "creatures"
        if current_heading == "Technology":
            return "technology"
        if current_heading == "Minor Factions":
            return "minor_faction"
        return "general"

    def flush():
        if not current_lines:
            return
        text = re.sub(r"\s+", " ", " ".join(current_lines).replace("**", "").strip())
        if text:
            paragraphs.append(
                {
                    "heading": heading,
                    "subheading": subheading,
                    "text": text,
                    "level": level,
                    "section_type": classify_section_type(heading),
                }
            )
        current_lines.clear()

    for raw_line in str(world_lore).splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped == "---":
            flush()
            level = None
            subheading = ""
            continue
        if stripped.startswith("#"):
            flush()
            heading = stripped.lstrip("# ").strip()
            level = None
            subheading = ""
            continue
        lowered = stripped.lower()
        matched_level = None
        for prefix, label in level_prefixes.items():
            if lowered.startswith(prefix):
                matched_level = label
                stripped = stripped[len(prefix) :].strip()
                break
        if matched_level:
            flush()
            level = matched_level
            if subheading not in (
                "Faction Laws",
                "Practical Knowledge",
                "Skeleton Cultural Tendencies",
            ):
                subheading = ""
        elif stripped.endswith(":") and not stripped.startswith("- "):
            flush()
            subheading = stripped[:-1].strip()
            continue
        if stripped.startswith("- "):
            stripped = stripped[2:].strip()
        current_lines.append(stripped)

    flush()
    return paragraphs


def public_knowledge_levels(race="Unknown", faction="Unknown", job="None", context=None):
    levels = {"common"}
    context = context if isinstance(context, dict) else {}
    environment = context.get("environment", {})
    has_place = isinstance(environment, dict) and bool(
        environment.get("town_name") or environment.get("biome")
    )
    faction_lower = str(faction or "").lower()
    job_lower = str(job or "").lower()

    if has_place or faction_lower not in ("", "unknown", "none"):
        levels.add("regional")
    specialist_roles = (
        "samurai",
        "guard",
        "captain",
        "soldier",
        "sentinel",
        "paladin",
        "police",
        "trader",
        "merchant",
        "shopkeeper",
        "bartender",
        "barman",
        "scholar",
        "tech hunter",
        "noble",
        "priest",
        "mercenary",
        "scout",
    )
    if (
        any(token in job_lower for token in specialist_roles)
        or "skeleton" in str(race or "").lower()
    ):
        levels.add("specialist")
    return levels


def _environment_terms(context=None):
    context = context if isinstance(context, dict) else {}
    environment = context.get("environment", {})
    if not isinstance(environment, dict):
        return "", ""
    return str(environment.get("town_name", "")).lower(), str(environment.get("biome", "")).lower()


def _base_keywords(race="Unknown", faction="Unknown", job="None", context=None):
    town, biome = _environment_terms(context)
    return {
        str(race or "").lower(),
        str(faction or "").lower(),
        str(job or "").lower(),
        town,
        biome,
    }


def _add_faction_keywords(keywords, faction_lower, race_lower, job_lower, hidden=False):
    if "united cities" in faction_lower or "samurai" in job_lower:
        keywords.update(
            {
                "united cities",
                "emperor tengu",
                "noble lords",
                "great desert",
                "trade caravans",
                "slavers",
                "bandits",
                "slave labor",
                "merchant guild",
                "samurai",
                "skimmers",
            }
        )
        if hidden:
            keywords.update({"wealth is law", "property", "monopolies", "slave traders", "corrupt"})
    if "holy nation" in faction_lower or any(
        token in job_lower for token in ("paladin", "sentinel", "servant")
    ):
        keywords.update(
            {"holy nation", "okran", "narko", "religion", "skeletons", "non-human", "priesthood"}
        )
        if hidden:
            keywords.update({"foreigners", "imprisonment", "patriarchal", "corruption"})
    if "shek" in faction_lower or "shek" in race_lower:
        keywords.update(
            {"shek kingdom", "stenn desert", "esata", "honor", "broken ones", "strength"}
        )
        if hidden:
            keywords.update({"constant warfare", "destroy", "disagree"})
    if "hive" in faction_lower or "hive" in race_lower:
        keywords.update(
            {"hive", "queen", "princes", "soldiers", "drones", "western hive", "southern hive"}
        )
        if hidden:
            keywords.update(
                {"pheromones", "food for their king", "foreigners rarely survive", "fogmen"}
            )
    if "skeleton" in faction_lower or "skeleton" in race_lower:
        keywords.update({"skeletons", "first empire", "second empire", "cat-lon"})
        if hidden:
            keywords.update({"great lie", "hide it", "genocide", "wipe their memories"})


def _add_job_keywords(keywords, faction_lower, job_lower, hidden=False):
    if any(
        token in job_lower for token in ("trader", "merchant", "shopkeeper", "bartender", "barman")
    ):
        keywords.update(
            {
                "trade caravans",
                "merchant guild",
                "slave labor",
                "great desert",
                "slavers",
                "bandits",
            }
        )
        if hidden:
            keywords.update({"monopolies", "slave traders", "wealth is law"})
    if any(
        token in job_lower
        for token in (
            "hunter",
            "mercenary",
            "scout",
            "drifter",
            "wanderer",
            "guard",
            "soldier",
            "captain",
        )
    ):
        keywords.update(
            {
                "beak things",
                "bone dogs",
                "skimmers",
                "bandits",
                "trade routes",
                "vasts wasteland",
                "great desert",
            }
        )
        if hidden:
            keywords.update({"venge", "black desert", "fog islands", "eyes of the ancients"})
    if (
        any(token in job_lower for token in ("slave", "servant", "labor", "worker", "farmer"))
        or "slave" in faction_lower
    ):
        keywords.update({"slavery", "slave labor", "property", "plantations"})
        if hidden:
            keywords.update(
                {"poor, you become property", "operate openly and legally", "overseers"}
            )


def knowledge_keywords(race="Unknown", faction="Unknown", job="None", context=None, hidden=False):
    race_lower = str(race or "").lower()
    faction_lower = str(faction or "").lower()
    job_lower = str(job or "").lower()
    keywords = _base_keywords(race, faction, job, context)
    _add_faction_keywords(keywords, faction_lower, race_lower, job_lower, hidden=hidden)
    _add_job_keywords(keywords, faction_lower, job_lower, hidden=hidden)
    keywords.discard("")
    keywords.discard("unknown")
    keywords.discard("none")
    return keywords


def score_lore_paragraph(paragraph, keywords, heading_bonus=1):
    haystack = f"{paragraph.get('heading', '')} {paragraph.get('subheading', '')} {paragraph.get('text', '')}".lower()
    score = 0
    for keyword in keywords:
        if keyword and keyword in haystack:
            score += 3 if " " in keyword else 1
    for field_name in ("heading", "subheading"):
        field_text = paragraph.get(field_name, "").lower()
        if not field_text:
            continue
        for keyword in keywords:
            if keyword and keyword in field_text:
                score += heading_bonus
    return score


def pick_lore_paragraphs(
    world_lore, race="Unknown", faction="Unknown", job="None", context=None, hidden=False, limit=2
):
    paragraphs = split_world_lore_paragraphs(world_lore)
    if not paragraphs:
        return []

    keywords = knowledge_keywords(race, faction, job, context, hidden=hidden)
    allowed_public_levels = public_knowledge_levels(race, faction, job, context)
    faction_lower = str(faction or "").lower()
    job_lower = str(job or "").lower()
    scored = []
    for paragraph in paragraphs:
        paragraph_level = paragraph.get("level")
        subheading = paragraph.get("subheading", "")
        if hidden:
            if subheading == "Faction Laws" or paragraph_level not in (
                None,
                "hidden",
                "specialist",
            ):
                continue
        else:
            if paragraph_level == "hidden":
                continue
            if (
                paragraph_level
                and paragraph_level not in allowed_public_levels
                and subheading not in ("Faction Laws", "Skeleton Cultural Tendencies")
            ):
                continue
        score = score_lore_paragraph(paragraph, keywords, heading_bonus=2 if hidden else 1)
        heading = paragraph.get("heading", "").lower()
        text = paragraph.get("text", "").lower()
        if faction_lower and faction_lower not in ("unknown", "none"):
            score += 8 if faction_lower in heading else 4 if faction_lower in text else 0
        if (
            not hidden
            and subheading == "Faction Laws"
            and faction_lower
            and faction_lower in heading
        ):
            score += 10
        if (
            not hidden
            and subheading == "Skeleton Cultural Tendencies"
            and "skeleton" in str(race or "").lower()
        ):
            score += 8
        if job_lower and job_lower not in ("unknown", "none"):
            score += 4 if job_lower in heading else 2 if job_lower in text else 0
        if hidden and any(
            term in text
            for term in (
                "property",
                "slave",
                "monopol",
                "great lie",
                "paranoia",
                "hidden",
                "genocide",
                "madness",
            )
        ):
            score += 2
        scored.append((score, paragraph))

    scored.sort(key=lambda item: item[0], reverse=True)
    selected = [paragraph for score, paragraph in scored if score > 0][:limit]
    if selected:
        return selected[:limit]

    fallback = []
    for paragraph in paragraphs:
        heading = paragraph.get("heading", "").lower()
        text = paragraph.get("text", "").lower()
        if (
            "current age" in heading
            or "regions of note" in heading
            or "creatures of kenshi" in heading
        ):
            fallback.append(paragraph)
        elif "trade routes are dangerous" in text or "slavery is common" in text:
            fallback.append(paragraph)
        if len(fallback) >= limit:
            break
    return fallback[:limit]


def compress_lore_paragraphs(
    paragraphs, prefix=None, max_sentences=3, max_sentences_per_paragraph=2
):
    if not paragraphs:
        return ""
    sentences = []
    for paragraph in paragraphs:
        text = paragraph.get("text", "").strip()
        if not text:
            continue
        parts = re.split(r"(?<=[.!?])\s+", text)
        local_added = 0
        for part in parts:
            clean = part.strip().strip('"')
            if clean and clean not in sentences:
                sentences.append(clean)
                local_added += 1
            if len(sentences) >= max_sentences or local_added >= max_sentences_per_paragraph:
                break
        if len(sentences) >= max_sentences:
            break
    body = " ".join(sentences[:max_sentences]).strip()
    return f"{prefix} {body}".strip() if prefix and body else body


def heading_matches_faction(heading, faction_name):
    heading_key = normalize_faction_key(heading)
    faction_key = normalize_faction_key(faction_name)
    if not heading_key or not faction_key:
        return False
    if heading_key == faction_key or faction_key in heading_key or heading_key in faction_key:
        return True

    aliases = {
        "western hive": {"hive"},
        "southern hive": {"hive"},
        "hiveless hive": {"hive"},
        "slave traders": {"united cities", "traders guild"},
    }
    return any(
        alias == heading_key or alias in heading_key for alias in aliases.get(faction_key, set())
    )


def extract_faction_lore_bundle(world_lore, faction_name):
    paragraphs = split_world_lore_paragraphs(world_lore)
    if not paragraphs:
        return {}

    bundle = {
        "overview": "",
        "common": "",
        "regional": "",
        "specialist": "",
        "hidden": "",
        "rules": "",
        "practical_common": "",
        "practical_regional": "",
        "practical_specialist": "",
        "practical_hidden": "",
    }
    for paragraph in paragraphs:
        heading = paragraph.get("heading", "")
        if not heading_matches_faction(heading, faction_name):
            continue
        subheading = paragraph.get("subheading", "")
        level = paragraph.get("level")
        text = paragraph.get("text", "").strip()
        if not text:
            continue
        if subheading == "Faction Laws":
            bundle["rules"] = text
        elif subheading == "Practical Knowledge" and level in (
            "common",
            "regional",
            "specialist",
            "hidden",
        ):
            bundle[f"practical_{level}"] = text
        elif level in ("common", "regional", "specialist", "hidden"):
            if not bundle[level]:
                bundle[level] = text
        elif not bundle["overview"]:
            bundle["overview"] = text
    return bundle


__all__ = [
    "extract_faction_lore_bundle",
    "pick_lore_paragraphs",
    "compress_lore_paragraphs",
    "opposing_factions_for",
    "public_knowledge_levels",
]
