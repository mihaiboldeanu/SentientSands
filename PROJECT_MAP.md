# Sentient Sands — Project Map

## Snapshot

Sentient Sands is a Flask server that sits between the Kenshi DLL and one or more LLM backends. The external game-facing API is fixed, so most of the important work in this repo happens in internal service boundaries: identity resolution, profile persistence, prompt construction, mission state, memory rollup, and world-state reconciliation.

Current verified state on this branch:
- `148` tests passing
- `37` top-level service modules under `services/`
- `29` Flask routes registered across `routes/`
- no import-boundary violations from `tools/structural_audit.py`

## Top-Level Architecture

```text
Kenshi DLL
  -> pipe / request ingress
  -> Flask routes
  -> service layer
  -> persistence + LLM providers
```

Main entrypoint:
- [kenshi_llm_server.py](/home/mihai/Projects/SentientSands/kenshi_llm_server.py)

Core runtime:
- [core/runtime_context.py](/home/mihai/Projects/SentientSands/core/runtime_context.py) binds the service layer onto the runtime object and is the central dependency hub.
- [core/initialization.py](/home/mihai/Projects/SentientSands/core/initialization.py) loads configs, campaign data, lore, canon data, and runtime state.
- [core/background_tasks.py](/home/mihai/Projects/SentientSands/core/background_tasks.py) runs synthesis and monitoring loops.

HTTP route registration:
- [routes/chat_routes.py](/home/mihai/Projects/SentientSands/routes/chat_routes.py)
- [routes/data_routes.py](/home/mihai/Projects/SentientSands/routes/data_routes.py)
- [routes/identity_routes.py](/home/mihai/Projects/SentientSands/routes/identity_routes.py)

## Current Route Surface

Chat and ambient:
- `/chat`
- `/ambient`
- `/ping`
- `/test_llm`

Identity:
- `/log`
- `/get_unique_identity`
- `/get_batch_identities`
- `/rename`

Data and runtime:
- `/synthesize`
- `/events`
- `/events/content`
- `/context` `GET/POST`
- `/settings` `GET/POST`
- `/campaigns/list`
- `/campaigns/create`
- `/campaigns/switch`
- `/campaigns/cull`
- `/regenerate_profile`
- `/models`
- `/history`
- `/characters` `GET/POST`
- `/favorite`
- `/player_profile` `GET/POST`
- `/test_connection`
- `/reset`
- `/debugger`
- `/api/command`
- `/api/logs/<path:log_name>`

## Service Map

### Identity and profiles
- [services/profile_identity_service.py](/home/mihai/Projects/SentientSands/services/profile_identity_service.py)
  Main owner for identity normalization, generic detection, canon handling, live-context tracking, rename handling, and canonical role preservation.
- [services/profile_generation_service.py](/home/mihai/Projects/SentientSands/services/profile_generation_service.py)
  Main owner for `get_character_data`, deterministic seed profiles, generation context building, LLM enhancement, and regeneration.
- [services/profile_store.py](/home/mihai/Projects/SentientSands/services/profile_store.py)
  Persistence, normalization, save decisions, history trimming, metadata repair.
- [services/profile_factory.py](/home/mihai/Projects/SentientSands/services/profile_factory.py)
  Storage ID resolution and deterministic profile construction helpers.
- [services/query_profiles.py](/home/mihai/Projects/SentientSands/services/query_profiles.py)
  Route payloads for listing, favoriting, player profile, and manual regen.

### Chat and prompt stack
- [services/chat_service.py](/home/mihai/Projects/SentientSands/services/chat_service.py)
  Main request parse and orchestration path for chat.
- [services/chat_participant_service.py](/home/mihai/Projects/SentientSands/services/chat_participant_service.py)
  Listener detection, participant loading, live-context registration.
- [services/chat_history_service.py](/home/mihai/Projects/SentientSands/services/chat_history_service.py)
  Chat persistence and post-chat history updates.
- [services/prompt_service.py](/home/mihai/Projects/SentientSands/services/prompt_service.py)
  Prompt bundle assembly and policy shaping.
- [services/context_render_service.py](/home/mihai/Projects/SentientSands/services/context_render_service.py)
  Rendering of memory, world, faction, player, and NPC context blocks.
- [services/prompt_action_service.py](/home/mihai/Projects/SentientSands/services/prompt_action_service.py)
  Action guidance and mission-related prompt notes.

### Missions, world, and ambient behavior
- [services/mission_service.py](/home/mihai/Projects/SentientSands/services/mission_service.py)
  Mission grant/update/apply logic and reward handling.
- [services/mission_catalog_service.py](/home/mihai/Projects/SentientSands/services/mission_catalog_service.py)
  Item catalogs, value estimation, request pools.
- [services/mission_store.py](/home/mihai/Projects/SentientSands/services/mission_store.py)
  Campaign mission persistence.
- [services/world_state_service.py](/home/mihai/Projects/SentientSands/services/world_state_service.py)
  Lifecycle state, faction leaders, world state reconciliation and prompt blocks.
- [services/event_service.py](/home/mihai/Projects/SentientSands/services/event_service.py)
  Event recording and rumor synthesis.
- [services/ambient_service.py](/home/mihai/Projects/SentientSands/services/ambient_service.py)
  Ambient multi-NPC banter and instance-aware history attribution.

### Lore, data, settings, and support
- [services/lore_knowledge_service.py](/home/mihai/Projects/SentientSands/services/lore_knowledge_service.py)
- [services/lore_geography_service.py](/home/mihai/Projects/SentientSands/services/lore_geography_service.py)
- [services/query_history.py](/home/mihai/Projects/SentientSands/services/query_history.py)
- [services/query_settings.py](/home/mihai/Projects/SentientSands/services/query_settings.py)
- [services/settings_store.py](/home/mihai/Projects/SentientSands/services/settings_store.py)
- [services/llm_service.py](/home/mihai/Projects/SentientSands/services/llm_service.py)
- [services/pipe_service.py](/home/mihai/Projects/SentientSands/services/pipe_service.py)
- [services/file_service.py](/home/mihai/Projects/SentientSands/services/file_service.py)
- [services/domain_records.py](/home/mihai/Projects/SentientSands/services/domain_records.py)
- [services/types.py](/home/mihai/Projects/SentientSands/services/types.py)
- [services/utils.py](/home/mihai/Projects/SentientSands/services/utils.py)

## Important Current Invariants

These are the rules the current code is trying to preserve and that future changes should not casually break.

### 1. External API shape is constrained by the game DLL

Do not change request/response payload formats just to make the Python side cleaner. Internal cleanup should happen behind the route and runtime boundaries.

### 2. Numeric profile identity matters more than visible NPC name

Profiles should bind to numeric IDs whenever available. Same-name NPC collisions are a real risk in Kenshi, so name-only logic is a fallback, not a source of truth.

Current shared resolver:
- [services/profile_identity_service.py](/home/mihai/Projects/SentientSands/services/profile_identity_service.py) `resolve_character_id(...)`

### 3. Renamed generics must preserve their canonical original role

Once a renamed generic is saved with `OriginalGenericRole`, later reloads, mission checks, prompt merges, and regeneration should not let the visible renamed string overwrite that role.

Current preservation path:
- [services/profile_identity_service.py](/home/mihai/Projects/SentientSands/services/profile_identity_service.py) `preserve_canonical_profile_identity(...)`
- [services/profile_identity_service.py](/home/mihai/Projects/SentientSands/services/profile_identity_service.py) `merge_live_context_profile(...)`

### 4. Live context is shared runtime state and must be handled carefully

Multiple paths read and update live NPC context. The safer internal pattern is to go through the helpers in `profile_identity_service` rather than doing raw `LIVE_CONTEXTS.get(name)` lookups.

## Recent Internal Cleanup Already Landed

The current branch has already moved several duplicated paths onto shared logic:
- chat, history, and identity routes now share ID resolution more consistently
- mission and prompt paths now share live-context profile merging
- profile-store metadata repair now leans on canonical identity preservation instead of duplicating role logic
- role preservation for renamed generics is stronger across regen, mission, and prompt flows

## Known Hotspots

These are the main structural problems still visible in the repo today.

### Files over 600 lines
- [services/profile_identity_service.py](/home/mihai/Projects/SentientSands/services/profile_identity_service.py)
- [services/profile_generation_service.py](/home/mihai/Projects/SentientSands/services/profile_generation_service.py)
- [services/mission_service.py](/home/mihai/Projects/SentientSands/services/mission_service.py)
- [services/context_render_service.py](/home/mihai/Projects/SentientSands/services/context_render_service.py)
- [services/prompt_service.py](/home/mihai/Projects/SentientSands/services/prompt_service.py)
- [services/lore_knowledge_service.py](/home/mihai/Projects/SentientSands/services/lore_knowledge_service.py)
- [services/types.py](/home/mihai/Projects/SentientSands/services/types.py)

### Functions over 100 lines
- [routes/identity_routes.py](/home/mihai/Projects/SentientSands/routes/identity_routes.py) `register_identity_routes(...)`
- [services/profile_generation_service.py](/home/mihai/Projects/SentientSands/services/profile_generation_service.py) `get_character_data(...)`
- [routes/data_routes.py](/home/mihai/Projects/SentientSands/routes/data_routes.py) `register_data_routes(...)`
- [services/mission_service.py](/home/mihai/Projects/SentientSands/services/mission_service.py) `apply_mission_actions(...)`
- [services/llm_service.py](/home/mihai/Projects/SentientSands/services/llm_service.py) `call_llm(...)`
- [services/prompt_service.py](/home/mihai/Projects/SentientSands/services/prompt_service.py) `build_chat_prompt_policy(...)`

## Highest-Value Next Refactors

If we keep cleaning, these are the best next targets:

1. Split `get_character_data(...)` into smaller stages.
   It currently mixes identity resolution, persistence, generation, cache behavior, and save logic.

2. Break `profile_identity_service.py` into smaller modules.
   It owns too many concerns: live context, rename logic, generic detection, canonical role preservation, and naming.

3. Shrink route registration functions.
   `register_identity_routes(...)` and `register_data_routes(...)` still bundle too much orchestration inline.

4. Keep pushing raw field-copy logic onto shared helpers.
   Repeated `Race/Sex/Faction/OriginFaction/Job/OriginalGenericRole` patching is where drift tends to reappear.

## Data and Config

Main repo-owned data sources:
- `data/world_lore.json`
- `data/geography.json`
- `data/canon_characters.json`
- `data/factions.json`
- `data/mission_items.json`
- `data/generic_names.json`
- `data/static_profiles.json`
- `data/story_hooks.json`
- `data/names.json`

Main config entrypoint:
- [config.py](/home/mihai/Projects/SentientSands/config.py)

## Tests

Current test files:
- [tests/test_bootstrap.py](/home/mihai/Projects/SentientSands/tests/test_bootstrap.py)
- [tests/test_markov_naming.py](/home/mihai/Projects/SentientSands/tests/test_markov_naming.py)
- [tests/test_mission_catalog.py](/home/mihai/Projects/SentientSands/tests/test_mission_catalog.py)
- [tests/test_routes_smoke.py](/home/mihai/Projects/SentientSands/tests/test_routes_smoke.py)
- [tests/test_save_reader.py](/home/mihai/Projects/SentientSands/tests/test_save_reader.py)
- [tests/test_services_logic.py](/home/mihai/Projects/SentientSands/tests/test_services_logic.py)
- [tests/test_settings_store.py](/home/mihai/Projects/SentientSands/tests/test_settings_store.py)

Current full-suite status:
- `148 passed`

## Bottom Line

The repo is in a healthier state than the old analysis docs suggested, especially around renamed-generic role preservation and shared identity resolution. The biggest remaining problems are structural concentration and a few still-large orchestration functions, not one obvious broken subsystem.

Last updated: 2026-04-30
