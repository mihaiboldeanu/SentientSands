import logging
import os

from services.domain_records import normalize_character_record
from services.file_service import read_json_file, write_json_file
from services.llm_service import robust_json_parse
from services.profile_identity_service import resolve_effective_job


def regenerate_profile(server, data):
    sid = (data or {}).get("sid")
    if not sid:
        return {"status": "error", "message": "Missing NPC ID (sid)"}, 400

    path = _build_profile_path(server, sid)
    if not os.path.exists(path):
        logging.error("REGEN: Profile not found at %s", path)
        return {"status": "error", "message": "Profile not found"}, 404

    try:
        char_data = _load_profile(path, sid)
        _refresh_profile_identity(server, char_data, sid)

        history = char_data.get("ConversationHistory", [])
        if not history:
            logging.warning("REGEN: No history for %s", sid)
            return {
                "status": "error",
                "message": "No conversation history to build from. Talk to the NPC first!",
            }, 400

        response_text = server.call_llm(
            _build_regen_messages(char_data, history, sid),
            request_type="npc_profile_regen",
        )
        if not response_text or "Empty Response" in response_text:
            logging.error(
                "REGEN: LLM returned empty/null response for %s.", char_data.get("Name", sid)
            )
            return {
                "status": "error",
                "message": (
                    "LLM returned an empty response. The model may have run out of "
                    "tokens. Try again or use an NPC with fewer memories."
                ),
            }, 500

        result = robust_json_parse(response_text)
        if not result:
            logging.error(
                "REGEN: JSON parse failed for %s. Raw response: %s", sid, response_text[:300]
            )
            return {
                "status": "error",
                "message": "LLM response was not valid JSON. Try again.",
            }, 500

        _apply_regen_result(char_data, result)
        write_json_file(
            path,
            normalize_character_record(char_data).to_dict(),
            indent=2,
            ensure_ascii=False,
            log_label=f"profile:{sid}",
        )
        logging.info("REGEN: Successfully evolved profile for %s.", char_data.get("Name", sid))
        return {
            "status": "ok",
            "message": f"Successfully evolved {char_data.get('Name', sid)}'s profile.",
        }, 200
    except Exception as exc:
        logging.error("REGEN: Failed for %s: %s", sid, exc)
        return {"status": "error", "message": str(exc)}, 500


def _build_profile_path(server, sid):
    safe_filename = "".join(
        [char for char in str(sid) if char.isalnum() or char in (" ", "_", "-")]
    ).strip()
    return os.path.join(server.CHARACTERS_DIR, f"{safe_filename}.json")


def _load_profile(path, sid):
    char_data = read_json_file(path, default=None, log_label=f"profile:{sid}")
    if not isinstance(char_data, dict):
        raise ValueError("Profile not found or invalid")
    return char_data


def _refresh_profile_identity(server, char_data, sid):
    live_ctx = server.LIVE_CONTEXTS.get(char_data.get("Name", sid), {}) or {}
    original_generic_role = (
        char_data.get("OriginalGenericRole") or live_ctx.get("original_generic_role") or ""
    )
    original_name = str(char_data.get("OriginalName", "")).strip()

    if not original_generic_role and original_name:
        recovered_role = resolve_effective_job(
            original_name,
            "None",
            "",
            getattr(server, "GENERIC_CONFIG", None),
        )
        if recovered_role not in ("None", "Unknown"):
            original_generic_role = recovered_role

    resolved_job = resolve_effective_job(
        char_data.get("Name", sid),
        live_ctx.get("job", char_data.get("Job", "None")),
        original_generic_role,
        getattr(server, "GENERIC_CONFIG", None),
    )
    if resolved_job not in ("None", "Unknown"):
        char_data["Job"] = resolved_job
    if original_generic_role:
        char_data["OriginalGenericRole"] = original_generic_role


def _build_regen_messages(char_data, history, sid):
    name = char_data.get("Name", sid)
    logging.info(
        "REGEN: Evolving profile for %s based on %s lines of memory...",
        name,
        len(history),
    )
    system_msg = (
        "You are an expert on Kenshi lore and character growth. "
        "You write NPC profiles in a grounded, cynical tone. "
        "You ALWAYS respond ONLY with a valid JSON object."
    )
    user_msg = f"""Rewrite the Personality and Backstory for the Kenshi NPC "{name}"
based on their conversation history.

CURRENT PROFILE:
Personality: {char_data.get("Personality", "Unknown")}
Backstory: {char_data.get("Backstory", "Unknown")}
Race: {char_data.get("Race", "Unknown")} | Faction: {char_data.get("Faction", "Unknown")} "
"| Job: {char_data.get("Job", "None")}

CONVERSATION HISTORY:
{"\n".join(history)}

Instructions:
- EVOLVE the profile to reflect their experiences with the player.
- Maintain the Kenshi world's grounded, cynical tone.
- Preserve core identity facts like race, faction, and job/role unless the history
  explicitly proves a real change.
- If they've bonded with the player, reflect that. If there was conflict, reflect that too.
- Response MUST be ONLY a JSON object with keys: "Personality", "Backstory", "SpeechQuirks"."""
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def _apply_regen_result(char_data, result):
    char_data["Personality"] = result.get("Personality", char_data.get("Personality", "Unknown"))
    char_data["Backstory"] = result.get("Backstory", char_data.get("Backstory", "Unknown"))
    char_data["SpeechQuirks"] = result.get(
        "SpeechQuirks",
        char_data.get("SpeechQuirks", ""),
    )


__all__ = ["regenerate_profile"]
