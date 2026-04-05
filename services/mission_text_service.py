def _describe_requested_items(requested_items, *, limit=4):
    bits = []
    for entry in (requested_items or [])[:limit]:
        name = str(entry.get("name", "")).strip()
        count = max(0, int(entry.get("required", 0) or 0))
        if name and count > 0:
            bits.append(f"{count}x {name}")
    return ", ".join(bits)


def default_title(giver_profile, mission_type):
    faction = str((giver_profile or {}).get("Faction", "Faction")).strip() or "Faction"
    if mission_type == "payment":
        return f"{faction} Payment Contract"
    if mission_type == "purchase_order":
        return f"{faction} Purchase Order"
    if mission_type == "donation":
        return f"{faction} Supply Request"
    return f"{faction} Delivery Contract"


def default_description(
    giver_name,
    giver_profile,
    mission_type,
    requested_items,
    requested_cats,
    *,
    player_context=None,
    world_state_note="",
):
    env = (player_context or {}).get("environment", {}) or {}
    town = str(env.get("town_name", "")).strip()
    place = f" around {town}" if town else ""
    item_desc = _describe_requested_items(requested_items) or "supplies"
    if mission_type == "payment":
        text = f"{giver_name} expects {requested_cats} cats{place} and will look the other way."
    elif mission_type == "purchase_order":
        text = f"{giver_name} wants you to procure {item_desc}{place}."
    elif mission_type == "donation":
        text = f"{giver_name} is collecting {item_desc}{place}."
    else:
        text = f"{giver_name} wants {item_desc} delivered{place}."
    if world_state_note:
        text = f"{text} {world_state_note}"
    return text.strip()


def reward_summary(mission, *, cash_rewards_enabled=True):
    rewards = (mission or {}).get("rewards", {}) or {}
    parts = []
    cats = max(0, int(rewards.get("cats", 0) or 0))
    if cats > 0 and cash_rewards_enabled:
        parts.append(f"{cats} cats")
    reward_items = rewards.get("items", []) or []
    if reward_items:
        item_bits = []
        for item in reward_items[:4]:
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            count = max(1, int(item.get("count", 1) or 1))
            item_bits.append(f"{count}x {name}" if count != 1 else name)
        if item_bits:
            parts.append("items: " + ", ".join(item_bits))
    faction_delta = int(rewards.get("faction_relation", 0) or 0)
    if faction_delta:
        parts.append(f"+{faction_delta} faction favor")
    return ", ".join(parts) if parts else "No reward configured."


def format_mission_brief(mission, heading="CURRENT MISSION STATE", *, cash_rewards_enabled=True):
    if not mission:
        return ""

    lines = [
        f"[{heading}]",
        f"Mission: {mission.get('title', mission.get('id', 'Unknown Mission'))}",
        f"Status: {str(mission.get('status', 'unknown')).capitalize()}",
    ]
    description = str(mission.get("description", "")).strip()
    if description:
        lines.append(f"Details: {description}")

    for entry in mission.get("requested_items", []) or []:
        required = max(0, int(entry.get("required", 0) or 0))
        delivered = max(0, int(entry.get("delivered", 0) or 0))
        remaining = max(0, required - delivered)
        lines.append(
            f"- Item: {entry.get('name', 'Unknown')} | "
            f"Delivered: {delivered}/{required} | Remaining: {remaining}"
        )

    requested_cats = max(0, int(mission.get("requested_cats", 0) or 0))
    if requested_cats > 0:
        paid = max(0, int(mission.get("paid_cats", 0) or 0))
        lines.append(
            f"- Cats: Paid {paid}/{requested_cats} | Remaining: {max(0, requested_cats - paid)}"
        )

    lines.extend(
        [
            "MISSION UPDATE:",
            "- Use [ACTION: MISSION_UPDATE] when discussing or resolving this mission.",
            "- The server will inspect the player's inventory and money, apply any valid hand-in,"
            " and emit the real transfer and reward actions.",
            f"Reward Summary: {reward_summary(mission, cash_rewards_enabled=cash_rewards_enabled)}",
        ]
    )

    pending = mission.get("pending_transfers", []) or []
    if pending:
        lines.append(
            f"- Transfer Confirmation: Awaiting snapshot confirmation "
            f"for {len(pending)} planned transfer(s)"
        )

    return "\n".join(lines)


__all__ = ["default_description", "default_title", "format_mission_brief", "reward_summary"]
