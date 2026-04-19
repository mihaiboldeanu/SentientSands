import logging
import re

from services.action_registry import (
    ITEM_COUNT_ACTION_CANONICALS,
    format_action_tag,
    judgment_to_faction_delta,
    resolve_parse_alias,
)
from services.utils import (
    append_unique_action,
    dedupe_actions,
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


def extract_action_keyword(action):
    text = str(action or "").strip()
    if not (text.startswith("[") and text.endswith("]")):
        return ""
    keyword, _ = _parse_bracket_tag(text)
    return keyword


def split_speaker_line(line):
    match = re.match(r"^([^:]+):\s*(.*)$", str(line or "").strip())
    if not match:
        return None, str(line or "").strip()
    return match.group(1).strip(), match.group(2).strip()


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
        speaker, payload = split_speaker_line(raw_line)
        if not speaker:
            continue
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
                    logging.debug("Failed to parse judgment value for %s", speaker)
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
                    logging.debug("Failed to parse global judgment value: %s", j_val)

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


def extract_actions_and_judgments(content, mode, primary_data, primary_npc):
    per_speaker_actions = []
    speaker_judgments = {}
    if mode == "yell":
        per_speaker_actions, speaker_judgments = _extract_yell_speaker_tags(content)

    actions, global_judgment = _extract_global_actions_and_judgment(content, mode, primary_data)
    judges = speaker_judgments if speaker_judgments else {primary_npc: global_judgment}
    return actions, judges, per_speaker_actions


def _filter_yell_line(line, player_name, name_to_id):
    actor_name, actor_speech = split_speaker_line(line)
    if not actor_name:
        return None
    if actor_name.lower() == player_name.lower():
        logging.info("Hallucination Filter: Discarded LLM attempt to speak as %s", player_name)
        return []
    # Create reverse lookup: id -> name
    id_to_name = {v: k for k, v in name_to_id.items()}
    # If actor_name is a numeric ID, look up the name
    full_actor = id_to_name.get(actor_name, actor_name)
    return [f"{full_actor}: {actor_speech}"]


def _strip_known_single_speaker_prefix(line, npcs, primary_npc):
    actor_name, actor_speech = split_speaker_line(line)
    if not actor_name:
        return line
    known_names = {name.lower() for name in (npcs or [])}
    known_names.add(str(primary_npc or "").lower())
    if actor_name.lower() in known_names:
        return actor_speech
    return line


def _should_skip_visible_line(line, player_name):
    lower_line = line.lower()
    if any(lower_line.startswith(prefix) for prefix in IGNORED_RESPONSE_PREFIXES):
        return True
    if line.startswith("=") or line.startswith("-") or len(set(line)) <= 2:
        return True
    prefix_match = re.match(r"^([A-Za-z0-9 _\-.]+):\s*", line)
    if prefix_match and prefix_match.group(1).strip().lower() == player_name.lower():
        logging.info("Hallucination Filter: Discarded player entry %s", line)
        return True
    return False


def _filter_single_speaker_line(line, player_name, primary_npc):
    prefix_match = re.match(r"^([A-Za-z0-9 _\-.]+):\s*", line)
    if prefix_match:
        persona = prefix_match.group(1).strip().lower()
        if persona == player_name.lower():
            logging.info("Hallucination Filter: Discarded player entry %s", line)
            return None
        if persona != primary_npc.lower():
            logging.info(
                "Hallucination Filter: Discarded line from %s (expected %s)",
                persona,
                primary_npc,
            )
            return None
    return re.sub(r"^[A-Za-z0-9 _\-.]+:\s*", "", line)


def _extract_multi_speaker_submatches(line, player_name, name_to_id):
    pattern = r"([A-Z][a-z0-9 \-.]+):\s*([^:]+?)(?=\s+[A-Z][a-z0-9 \-.]+:\s*|$)"
    sub_matches = re.findall(pattern, line)
    if not sub_matches:
        return None

    # Create reverse lookup: id -> name
    id_to_name = {v: k for k, v in name_to_id.items()}
    filtered = []
    for actor, speech in sub_matches:
        actor_clean = actor.strip()
        if actor_clean.lower() == player_name.lower():
            continue
        # If actor_clean is a numeric ID, look up the name
        full_actor = id_to_name.get(actor_clean, actor_clean)
        filtered.append(f"{full_actor}: {speech.strip()}")
    return filtered


def _sanitize_visible_content(content):
    clean_content = re.sub(r"\[\s*(?:[^\[\]]|\[[^\[\]]*\])+\s*\]", "", content).strip()
    return clean_content.replace('"', "").strip()


def _filter_visible_line(line, mode, npcs, player_name, primary_npc, name_to_id):
    if not line:
        return []

    if mode == "yell":
        yell_lines = _filter_yell_line(line, player_name, name_to_id)
        if yell_lines is not None:
            return yell_lines

    if mode != "yell":
        line = _strip_known_single_speaker_prefix(line, npcs, primary_npc)

    if _should_skip_visible_line(line, player_name):
        return []

    if len(npcs) <= 1:
        filtered = _filter_single_speaker_line(line, player_name, primary_npc)
        if filtered is None:
            return []
        return [filtered]

    sub_lines = _extract_multi_speaker_submatches(line, player_name, name_to_id)
    if sub_lines is not None:
        return sub_lines

    return [line]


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
    clean_content = _sanitize_visible_content(content)

    filtered_lines = []
    for line in clean_content.split("\n"):
        line = re.sub(r"\[\s*[^\]]+\s*\]", "", line.strip()).strip()
        filtered_lines.extend(
            _filter_visible_line(line, mode, npcs, player_name, primary_npc, name_to_id)
        )

    if not filtered_lines:
        return "..."

    visible = " ".join(filtered_lines) if mode != "yell" else "\n".join(filtered_lines)
    if len(visible) > 500:
        visible = visible[:497] + "..."
    return visible


__all__ = [
    "apply_judgment_effects",
    "extract_action_keyword",
    "extract_actions_and_judgments",
    "filter_visible_response",
    "split_speaker_line",
]
