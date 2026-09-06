"""Prompt budgeting and action guidance for the fixed DLL contract."""

from services.dialogue import ACTION_SPECS, format_action_tag


def _truncate_text(text, max_chars, keep="start"):
    text = text or ""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]

    if keep == "end":
        return "..." + text[-(max_chars - 3) :]
    return text[: max_chars - 3] + "..."


def budget_prompt_sections(sections, total_budget):
    prepared = []
    for section in sections:
        text = section.get("text", "") or ""
        max_chars = int(section.get("max_chars", len(text)))
        min_chars = max(0, int(section.get("min_chars", 0)))
        keep = section.get("keep", "start")
        clipped = _truncate_text(text, max_chars, keep=keep)
        prepared.append(
            {
                **section,
                "keep": keep,
                "min_chars": min_chars,
                "text": clipped,
            }
        )

    current_total = sum(len(section["text"]) for section in prepared)
    if current_total <= total_budget:
        return {section["name"]: section["text"] for section in prepared}

    trim_order = sorted(
        prepared, key=lambda section: section.get("trim_priority", 100), reverse=True
    )
    overflow = current_total - total_budget
    for respect_minimum in (True, False):
        for section in trim_order:
            if overflow <= 0:
                break
            current_len = len(section["text"])
            floor = section["min_chars"] if respect_minimum else 0
            cut = min(max(0, current_len - floor), overflow)
            section["text"] = _truncate_text(
                section["text"], current_len - cut, keep=section["keep"]
            )
            overflow -= cut

    return {section["name"]: section["text"] for section in prepared}


def _merge_consecutive_roles(messages):
    merged = []
    for message in messages:
        if merged and message.get("role") == merged[-1]["role"]:
            merged[-1] = {
                "role": message["role"],
                "content": f"{merged[-1]['content']}\n{message.get('content', '')}",
            }
        else:
            merged.append(dict(message))
    return merged


def _build_chat_messages(rich_prompt, history_messages, full_player_entry):
    messages = [{"role": "system", "content": rich_prompt}]
    messages.extend(message for message in (history_messages or []) if isinstance(message, dict))
    messages.append({"role": "user", "content": full_player_entry})
    return messages


def fit_messages(messages, context_size=16384, max_tokens=1024, *, preserve_latest=True):
    """One provider-boundary UTF-8 budget for every request type."""
    available = int(context_size) - int(max_tokens) - 256
    if available < 256 or not messages:
        raise ValueError("Invalid model context or empty messages")
    if any(
        not isinstance(m, dict)
        or not isinstance(m.get("content"), str)
        or m.get("role") not in {"system", "user", "assistant"}
        for m in messages
    ):
        raise ValueError("Invalid model messages")

    def clip(text, budget):
        return text.encode("utf-8")[: max(0, budget)].decode("utf-8", errors="ignore")

    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    if not turns:
        return [{"role": "system", "content": clip(system, available - 32)}]
    latest = dict(turns[-1])
    if not preserve_latest:
        latest["content"] = clip(latest["content"], available - (256 if system else 32))
    remaining = available - len(latest["content"].encode("utf-8")) - 32
    if remaining < (128 if system else 0):
        raise ValueError("Message exceeds the configured model context")
    history, used = [], 0
    for message in reversed(turns[:-1]):
        cost = len(message["content"].encode("utf-8")) + 32
        if used + cost > remaining // 3:
            break
        history.append(message)
        used += cost
    prefix = [{"role": "system", "content": clip(system, remaining - used - 32)}] if system else []
    return _merge_consecutive_roles([*prefix, *reversed(history), latest])


ACTION_ARGS = {
    "GIVE_ITEM": "Item Name:Count",
    "TAKE_ITEM": "Item Name:Count",
    "SPAWN_ITEM": "Item Name:Count",
    "DROP_ITEM": "Item Name",
    "GIVE_CATS": "Amount",
    "TAKE_CATS": "Amount",
    "FACTION_RELATIONS": "Faction:Delta",
    "NOTIFY": "Message",
    "TRAVEL_TO_TARGET_TOWN": "Town",
    "RAID_TOWN": "Town",
    "ATTACK_TOWN": "Town",
}


SPEECH_STYLE_CONSTRAINTS = {
    "COLLECTIVE": (
        "\n[CRITICAL SPEECH CONSTRAINT]\n"
        "You are a node in a hive mind. You MUST speak in the first-person plural "
        "('We', 'Us', 'Our') at all times. Your tone must be monotone, devoid of "
        "individuality, and strictly obedient to the Hive."
    ),
    "BROKEN": (
        "\n[CRITICAL SPEECH CONSTRAINT]\n"
        "You are a primitive, savage entity. Your speech MUST be broken, guttural, "
        "and minimal. Use short, fragmented phrases and avoid complex grammar or "
        "sophisticated vocabulary."
    ),
}


def build_action_guidance(mode, *, mission=None, can_offer_mission=False):
    if mode == "ambient":
        return ""
    lines = [
        "AVAILABLE ACTIONS (optional):",
        "Append tags only for actions the character commits to now. Use none for ordinary speech.",
        "Put executable tags after all spoken text. Quoted tags are discussion, not commands.",
        "Use exact inventory names and positive counts. A promise alone does not transfer goods.",
        "Visible equipment is observable; CONCEALED inventory is known only when offered or shown.",
    ]
    for spec in ACTION_SPECS:
        if spec.canonical in {"JUDGMENT", "GRANT_MISSION", "UPDATE_MISSION"}:
            continue
        lines.append(format_action_tag(spec.canonical, ACTION_ARGS.get(spec.canonical, "")))
    if mission:
        lines.append(build_active_mission_runtime_notes(mission))
    elif can_offer_mission:
        lines.append("Offer a mission with [ACTION: GRANT_MISSION].")
    return "\n".join(lines)


def build_active_mission_runtime_notes(mission):
    if not mission:
        return ""
    return (
        "ACTIVE MISSION: Use [ACTION: UPDATE_MISSION] to check or turn in the listed requirements. "
        "The server calculates transfers and rewards. Do not emit TAKE_ITEM, TAKE_CATS, "
        "GIVE_ITEM, GIVE_CATS, SPAWN_ITEM, or FACTION_RELATIONS for mission hand-ins or "
        "mission rewards. Describe only the mission state shown."
    )


def _build_animal_chat_policy(primary_npc, primary_race):
    dynamic_system_prompt = (
        f"CRITICAL: {primary_npc} is an ANIMAL ({primary_race}). "
        "Animals in Kenshi CANNOT speak human languages. "
        "They do not use words, symbols, or telegram-style speech. "
        "They ONLY react with brief physical actions, sounds, or "
        "gestures described within asterisks."
    )
    final_instruction = (
        f"Respond as {primary_npc} (the animal). "
        "Provide a single, BRIEF action description or sound in asterisks "
        "(e.g. *Growls*, *Tilts head*, *Nuzzles hand*). "
        "DO NOT USE WORDS OR SPEECH. Keep it under 6 words."
    )
    return dynamic_system_prompt, "", final_instruction


def _build_mode_specific_chat_rules(mode, primary_npc, npcs, memory_sections):
    if mode == "yell":
        return (
            f"The player addresses this group: {', '.join(npcs)}. "
            "Respond as relevant nearby characters, each on a separate Name: Dialogue line. "
            "Put any action tags on the acting character's own line."
        )
    if mode == "whisper":
        return f"This is a private whisper to {primary_npc}; only that character hears and replies."
    return "The player speaks at normal conversational volume."


def _build_non_ambient_chat_rules(
    live_ctx,
    safe_handoff_distance,
    primary_mission,
):
    notes = [
        "\nJUDGMENT: At the end of your response, "
        "you MUST judge the player's tone and the quality of this "
        "interaction on a scale of -5 (extremely aggressive/hostile/insulting) to 5 "
        "(extremely friendly/helpful/respectful). 0 is neutral. Format this judgment as a tag like "
        "[JUDGMENT: n] at the very end."
    ]
    try:
        current_player_dist = float(live_ctx.get("player_dist"))
    except Exception:
        current_player_dist = None
    if current_player_dist is not None and current_player_dist > safe_handoff_distance:
        notes.append(
            f"\nDISTANCE LIMIT: The player is about {current_player_dist:.1f}m away, "
            "which is too far for a direct handoff. "
            "Do not use TAKE_ITEM, GIVE_ITEM, TAKE_CATS, GIVE_CATS, or UPDATE_MISSION right now. "
            "If the player tries to hand something over, "
            "tell them to come closer or confirm when they are nearby."
        )
    notes.append(
        build_active_mission_runtime_notes(
            primary_mission,
        )
    )
    return "".join(note for note in notes if note)


def _build_chat_final_instruction(mode, primary_npc, npcs):
    speaker = f"the nearby characters ({', '.join(npcs)})" if mode == "yell" else primary_npc
    return (
        f"Respond as {speaker} to the player's latest line. "
        "Use a few concise sentences in the character's own voice. "
        "Continue the conversation using their memories, motives, and present situation."
    )


def build_prompt_budget_summary(section_defs, budgeted_sections, total_budget):
    if not isinstance(section_defs, list):
        section_defs = []
    if not isinstance(budgeted_sections, dict):
        budgeted_sections = {}

    section_bits = []
    trimmed = []
    actual_total = 0
    for section in section_defs:
        name = str(section.get("name", "")).strip()
        if not name:
            continue
        original_text = str(section.get("text", "") or "")
        final_text = str(budgeted_sections.get(name, "") or "")
        actual_total += len(final_text)
        section_bits.append(f"{name}={len(final_text)}")
        if len(final_text) < len(original_text):
            trimmed.append(name)

    parts = [f"PROMPT: total={actual_total}/{int(total_budget or 0)}"]
    if section_bits:
        parts.append("sections=" + " ".join(section_bits))
    if trimmed:
        parts.append("trimmed=" + ",".join(trimmed))
    return " ".join(parts)
