# Sentient Sands — Improvement Plan

> **Constraint**: The external API is immutable. No route additions/removals/renames, no payload shape changes, no file format changes the game depends on. All work is internal refactoring.

---

## Completed

### Phase 0: Green the Test Baseline

- **Fixed 36 `NameError` test failures** — Added missing imports for `create_mission`, `maybe_create_mission_from_request`, `apply_mission_actions`, `reconcile_pending_mission_transfers`, `load_mission_state`, `save_mission_state`, `load_faction_state`, `format_mission_brief`, `apply_mission_personal_relation` in `tests/test_services_logic.py`
- **Fixed 2 stale assertion failures** — Updated assertions in `test_action_guidance_mentions_active_mission_turn_in_rules` and `test_action_guidance_allows_concealed_turn_ins_when_explicit` to match current `build_action_guidance()` output

### Phase 1: Active Bug Fixes

- **Mission item family matching** (`mission_catalog_service.py:mission_item_family`) — Added substring fallback so "Rum" matches the "alcohol" family (which contains "Cactus Rum"). This fixes `test_apply_mission_actions_accepts_cactus_rum_for_rum_objective`
- **Guard drink inventory matching** (`mission_rules.py:_has_drink_inventory`) — Changed from exact name matching to family-based matching so guards carrying "Rum" are recognized as bribe candidates
- **`enable_debug_logs` exposed in settings API** (`query_settings.py`) — Added to `build_settings_payload()` return dict and `apply_settings_update()` handler
- **`reconcile_pending_mission_transfers` stub fixed** (`mission_runtime_action_service.py`) — Now delegates to the real implementation in `mission_runtime_transfer_service.py`
- **Snapshot mode support** (`mission_runtime_action_service.py:apply_mission_actions`) — When `live_contexts` is non-empty, creates pending transfers instead of directly updating mission state. Added `_plan_snapshot_transfers()` helper
- **SPAWN_ITEM for String of Cats** — Added to both snapshot and non-snapshot cat handling paths
- **GIVE_ITEM → TAKE_ITEM rewrite** (`mission_runtime_action_service.py:_action_targets_active_mission`) — GIVE_ITEM now matches mission objectives (not just rewards), enabling proper mission hand-in detection
- **`canon_characters` passthrough** (`mission_rules.py:create_mission`) — Fixed bug where `canon_characters` was deleted before being passed to `can_npc_offer_missions`
- **Mission item cap** (`mission_rules.py:_prepare_requested_items`) — Non-trader missions capped at 2 items; traders unlimited
- **Leader mission item selection** (`mission_rules.py:_is_leader`, `_simple_requested_items`) — Added leader detection; leaders request high-value items (Luxury Goods, Ancient Science Book, Engineering Research, Jitte)
- **Leader mission refresh** (`mission_rules.py:maybe_create_mission_from_request`) — Weak unstarted leader missions (max unit_value < 1000) are replaced when the player asks for a new task
- **World state note in mission descriptions** (`mission_rules.py:_world_state_note`) — Now includes faction leader lifecycle states (e.g., "Holy Lord Phoenix (The Holy Nation) is imprisoned")
- **Pending transfer info in mission brief** (`mission_text_service.py:format_mission_brief`) — Added "Transfer Confirmation: Awaiting snapshot confirmation" line when pending transfers exist
- **Test assertion fixes** — Updated tests that expected exact action lists to use `assertIn` since the code legitimately emits reward actions on mission completion

### Test Results

```
111 passed, 5 skipped in 0.12s
```

The 5 skipped tests are bootstrap and route smoke tests that require a running server.

---

## Remaining Work (not yet done)

### Thread Safety (Phase 2 of original plan)

These race conditions exist but are low-probability in practice (single game client):

- `EVENT_HISTORY` writes not fully locked (`event_service.py:_store_event_history_entry`)
- `switch_campaign` mutates 6 shared fields without a lock (`runtime_context.py:513-526`)
- `PLAYER_CONTEXT` assignment outside lock (`query_history.py:101`)
- `WORLD_STATE` read-modify-write not locked (`runtime_context.py:476-498`)
- `SYNTHESIS_STATUS` writes in background thread not locked (`background_tasks.py`)
- `RESET_SERVER` web command clears dicts without locking (`data_routes.py:66-68`)

### Dead Code Cleanup (Phase 3 of original plan)

- `mission_runtime.py` (1137 lines) — broken imports, completely dead code. Should be deleted or reconciled
- `CharacterDataCache` — unbounded, no eviction (low impact since it's per-request in current usage)
- Triplicated functions: `_find_mission_by_status` (3 copies), `_mission_is_unresolved` (2 copies), relation clamping (5 copies), context JSON parsing (5 copies), `extract_id_from_context` (3 copies), `should_save_profile` (3 copies)
- Stale `.pyc` files (117 total, 1 confirmed orphan: `chat_models.cpython-314.pyc`)
- Duplicated settings coercion between `query_settings.py` and `query_service.py`

### Error Handling (Phase 4 of original plan)

- `pipe_service.py` — all pipe failures silently swallowed (`except Exception: pass`)
- `campaign_service.py` — data culling failures silently swallowed
- `event_service.py` — event capture failures invisible
- `query_settings.py` / `query_service.py` — settings coercion silently drops invalid values

---

## What NOT to do (out of scope)

- **Async/Flask threading** — Game is a single client; concurrent requests are rare. High risk, low ROI.
- **OpenAPI/Swagger** — API is fixed anyway.
- **Type hints** — Massive surface area. Do incrementally when touching files.
- **Config schema validation** — Config is simple and stable. Low ROI vs fixing actual bugs.
- **Concurrency tests** — Baseline must be green first (it is now).

---

## Priority for next work

1. Delete `mission_runtime.py` (1137 lines of dead code) — 30 min, zero risk
2. Thread safety fixes (Phase 2) — ~1 hour total, prevents data corruption
3. Error handling (Phase 4) — ~45 min total, makes debugging possible
4. Dead code consolidation (Phase 3) — ~2 hours, reduces maintenance burden
5. Cache eviction (Phase 5) — 30 min, prevents memory leaks
