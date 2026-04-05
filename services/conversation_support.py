import logging
import re

from services.action_registry import (
    ITEM_COUNT_ACTION_CANONICALS,
    append_unique_action,
    dedupe_actions,
    format_action_tag,
    judgment_to_faction_delta,
    resolve_command_alias,
    resolve_parse_alias,
)

IGNORED_RESPONSE_PREFIXES = [
    "thought:",
    "thinking:",
    "observation:",
    "note:",
    "(thinking",
    "<think",
    "</think",
    "<thought",
    "</thought",
    "*",
    "as an ai",
    "i cannot",
    "here is",
    "raw llm response:",
    "timestamp:",
    "request for:",
    "prompt:",
    "user message:",
    "history:",
    "character:",
    "personality:",
    "backstory:",
    "current condition",
]


def trim_history(data_obj, limit=250):
    if len(data_obj.get("ConversationHistory", [])) > limit:
        data_obj["ConversationHistory"] = data_obj["ConversationHistory"][-limit:]


def append_history_line(data_obj, line, limit=250):
    data_obj.setdefault("ConversationHistory", []).append(line)
    trim_history(data_obj, limit=limit)


def build_debug_command_response(player_message, player_context):
    cmd_parts = player_message[1:].split(" ", 1)
    cmd = cmd_parts[0].lower()
    args = cmd_parts[1].strip() if len(cmd_parts) > 1 else ""

    if cmd in {"help", "commands"}:
        help_text = (
            "[DEBUG] Available test commands:\n"
            + "/take, /attack, /follow, /idle, /patrol, /join, /leave, /free, /breakout,\n"
            + "/move, /movefast, /home, /shop, /raid [Town], "
            + "/travel [Town], /medic, /rescue, /repair,\n"
            + "/notify [msg], /give_cats [n], /take_cats [n], /drop [item],\n"
            + "/take_item [item], /spawn [Templ|Name|Desc], /relations [Fact] [n], /task [TASK]"
        )
        return {"text": help_text, "actions": []}, 200

    if cmd == "take":
        inventory = player_context.get("inventory", [])
        if inventory:
            item_name = inventory[0].get("name", "Unknown Item")
            action = format_action_tag("TAKE_ITEM", item_name, prefer_command_format=True)
            return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200
        return {
            "text": "[DEBUG] Error: Player inventory is empty or unknown. "
            + "Call /context to refresh.",
            "actions": [],
        }, 200

    if cmd == "relations":
        relation_parts = args.rsplit(" ", 1)
        if len(relation_parts) == 2:
            action = format_action_tag(
                "FACTION_RELATIONS",
                f"{relation_parts[0].strip()}: {relation_parts[1].strip()}",
                prefer_command_format=True,
            )
            return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200
        return None

    if cmd == "task":
        action = f"[TASK: {args.upper()}]"
        logging.info(f"TEST COMMAND: {cmd} -> {action}")
        return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200

    canonical = resolve_command_alias(cmd)
    if not canonical:
        return None

    action = format_action_tag(canonical, args, prefer_command_format=True)
    logging.info(f"TEST COMMAND: {cmd} -> {action}")
    return {"text": f"[DEBUG] Executing test command: {action}", "actions": [action]}, 200


def build_mode_action(mode, primary_npc, history_str):
    if mode == "whisper":
        return f" [ACTION: WHISPERS TO {primary_npc}]"
    if mode == "yell":
        return " [ACTION: ADDRESSES GROUP]"
    if "[ACTION: ADDRESSES GROUP]" in history_str:
        return " [ACTION: TALKS NORMALLY]"
    return ""


def _normalize_item_action_args(args):
    text = re.sub(r"\s+", " ", str(args or "").strip())
    if not text:
        return ""

    parts = [part.strip() for part in text.split(":")]
    if len(parts) >= 2 and re.fullmatch(r"-?\d+", parts[-1]):
        name = ":".join(parts[:-1]).strip()
        count = max(1, int(parts[-1]))
        return f"{name}:{count}" if name else ""

    match = re.match(r"^(.*?)(?:\s+|:\s*)x?(\d+)$", text, flags=re.IGNORECASE)
    if match:
        name = match.group(1).strip(" :")
        count = max(1, int(match.group(2)))
        return f"{name}:{count}" if name else ""

    return f"{text}:1"


def _extract_yell_speaker_tags(content):
    per_speaker_actions = []
    speaker_judgments = {}
    for raw_line in content.split("\n"):
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        match = re.match(r"^([^:]+):\s*(.*)$", raw_line)
        if not match:
            continue
        speaker = match.group(1).strip()
        payload = match.group(2).strip()
        for speaker_tag in re.findall(r"\[\s*[^\]]+\s*\]", payload):
            per_speaker_actions.append(f"{speaker}: {speaker_tag}")
            logging.info(f"YELL ATTRIBUTION: {speaker} took action {speaker_tag}")
            if "JUDGMENT" not in speaker_tag.upper():
                continue
            judgment_match = re.search(r"-?\d+", speaker_tag)
            if judgment_match:
                try:
                    val = int(judgment_match.group(0))
                    speaker_judgments[speaker] = max(-5, min(5, val))
                except Exception:
                    pass
    return dedupe_actions(per_speaker_actions), speaker_judgments


def _parse_bracket_tag(raw):
    clean = raw.strip("[] \t")
    while True:
        previous = clean
        clean = re.sub(r"^(ACTION|TASK|TAG):\s*", "", clean, flags=re.IGNORECASE).strip()
        if clean == previous:
            break

    if ":" in clean:
        keyword, args = clean.split(":", 1)
        keyword = keyword.strip().upper()
        args = args.strip()
        if args.upper().startswith(keyword):
            args = re.sub(rf"^{re.escape(keyword)}\s*:?\s*", "", args, flags=re.IGNORECASE).strip()
    else:
        keyword = clean.upper()
        args = ""
    return keyword, args


def _extract_global_actions_and_judgment(content, mode, primary_data):
    actions = []
    global_judgment = 0
    all_bracketed = re.findall(r"\[\s*(?:[^\[\]]|\[[^\[\]]*\])+\s*\]", content)
    for raw in all_bracketed:
        keyword, args = _parse_bracket_tag(raw)

        if keyword == "JUDGMENT" or "JUDGMENT" in keyword:
            j_val = args or re.search(r"-?\d+", keyword)
            if j_val:
                try:
                    j_str = j_val.group(0) if hasattr(j_val, "group") else str(j_val)
                    global_judgment = max(-5, min(5, int(j_str)))
                    logging.info(f"RELATION: Interaction judged as {global_judgment}")
                except Exception:
                    pass

        matched = resolve_parse_alias(keyword)
        if not matched:
            continue

        if matched in ITEM_COUNT_ACTION_CANONICALS:
            args = _normalize_item_action_args(args)
            if not args:
                continue

        final_tag = format_action_tag(matched, args, profile=primary_data)
        if not final_tag:
            continue

        if mode != "yell" and final_tag.startswith("[TASK:"):
            continue

        if "TASK:" in final_tag:
            last_hist = (
                primary_data["ConversationHistory"][-1]
                if primary_data["ConversationHistory"]
                else ""
            )
            if final_tag in last_hist:
                continue

        actions.append(final_tag)
    return dedupe_actions(actions), global_judgment


def extract_actions_and_judgments(content, mode, primary_data, char_datas, primary_npc):
    per_speaker_actions = []
    speaker_judgments = {}
    if mode == "yell":
        per_speaker_actions, speaker_judgments = _extract_yell_speaker_tags(content)

    actions, global_judgment = _extract_global_actions_and_judgment(content, mode, primary_data)
    judges = speaker_judgments if speaker_judgments else {primary_npc: global_judgment}
    return actions, judges, per_speaker_actions


def apply_judgment_effects(actions, judges, char_datas):
    for judge_name, judgment in judges.items():
        if judgment == 0:
            continue

        judge_data = char_datas.get(judge_name)
        if not judge_data:
            continue

        current_rel = judge_data.get("Relation", 0)
        try:
            current_rel = int(current_rel)
        except Exception:
            current_rel = 0

        new_rel = max(-100, min(100, current_rel + judgment))
        if new_rel != current_rel:
            judge_data["Relation"] = new_rel
            logging.info(
                f"RELATION: {judge_name} personal relation updated "
                f"{current_rel} -> {new_rel} (judgment={judgment})"
            )

        faction_delta = judgment_to_faction_delta(judgment)
        if faction_delta != 0:
            npc_faction = judge_data.get("Faction", "None")
            if npc_faction and npc_faction not in ["None", "Nameless", "No Faction"]:
                faction_tag = format_action_tag(
                    "FACTION_RELATIONS", f"{npc_faction}: {faction_delta}"
                )
                append_unique_action(actions, faction_tag)
                logging.info(
                    f"RELATION: Scheduled faction relation change via {judge_name} "
                    f"for {npc_faction}: {faction_delta}"
                )


def filter_visible_response(content, mode, npcs, player_name, primary_npc, name_to_id):
    clean_content = re.sub(r"\[\s*(?:[^\[\]]|\[[^\[\]]*\])+\s*\]", "", content).strip()
    clean_content = clean_content.replace('"', "").strip()

    filtered_lines = []
    for line in clean_content.split("\n"):
        line = re.sub(r"\[\s*[^\]]+\s*\]", "", line.strip()).strip()
        if not line:
            continue

        if mode == "yell":
            match = re.match(r"^([^:]+):\s*(.*)$", line)
            if match:
                actor_name = match.group(1).strip()
                actor_speech = match.group(2).strip()
                if actor_name.lower() != player_name.lower():
                    full_actor = name_to_id.get(actor_name, actor_name)
                    filtered_lines.append(f"{full_actor}: {actor_speech}")
                    continue
                logging.info(
                    f"Hallucination Filter: Discarded LLM attempt to speak as {player_name}"
                )
                continue

        if mode != "yell":
            match = re.match(r"^([^:]+):\s*(.*)$", line)
            if match:
                actor_name = match.group(1).strip()
                actor_speech = match.group(2).strip()
                known_names = {name.lower() for name in (npcs or [])}
                known_names.add(str(primary_npc or "").lower())
                if actor_name.lower() in known_names:
                    line = actor_speech

        lower_line = line.lower()
        if any(lower_line.startswith(prefix) for prefix in IGNORED_RESPONSE_PREFIXES):
            continue

        if line.startswith("=") or line.startswith("-") or len(set(line)) <= 2:
            continue

        if len(npcs) <= 1:
            prefix_match = re.match(r"^([A-Za-z0-9 _\-.]+):\s*", line)
            if prefix_match:
                persona = prefix_match.group(1).strip().lower()
                if persona == player_name.lower():
                    logging.info(f"Hallucination Filter: Discarded player entry {line}")
                    continue
                if persona != primary_npc.lower():
                    logging.info(
                        f"Hallucination Filter: Discarded line from {persona} "
                        f"(expected {primary_npc})"
                    )
                    continue
            line = re.sub(r"^[A-Za-z0-9 _\-.]+:\s*", "", line)

        if len(npcs) > 1:
            pattern = r"([A-Z][a-z0-9 \-.]+):\s*([^:]+?)(?=\s+[A-Z][a-z0-9 \-.]+:\s*|$)"
            sub_matches = re.findall(pattern, line)
            if sub_matches:
                for actor, speech in sub_matches:
                    actor_clean = actor.strip()
                    if actor_clean.lower() != player_name.lower():
                        full_actor = name_to_id.get(actor_clean, actor_clean)
                        filtered_lines.append(f"{full_actor}: {speech.strip()}")
                continue

        filtered_lines.append(line)

    if not filtered_lines:
        return "..."

    visible = " ".join(filtered_lines) if mode != "yell" else "\n".join(filtered_lines)
    if len(visible) > 500:
        visible = visible[:497] + "..."
    return visible
