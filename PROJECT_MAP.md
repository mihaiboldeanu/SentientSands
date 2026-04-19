# Sentient Sands — Project Map

## Executive Summary

Flask-based AI server for Kenshi NPC dialogue. Service-oriented architecture with ~50 service modules, 140 tests, ~30 API endpoints. Communicates with the Kenshi game DLL via Windows named pipe (run through Wine).

**Current Architecture State:** Mission, profile, prompt, and lore scopes have already been consolidated heavily. The active profile stack is `services/profile_factory.py` (central utilities), `profile_generation_service.py` (generation/prompt/regen), `profile_identity_service.py` (identity/naming), `profile_store.py` (persistence), and `query_profiles.py` (payloads). Prompt assembly is centered in `prompt_service.py` + `context_render_service.py`, and mission runtime is centered in `mission_service.py`.

**Recent Completed Work (April 2026):**
- Feature 3 Phase 1: Ambient history attribution fixed — ambient service now uses instance keys (`name|id`) to prevent same-named NPCs from sharing conversation history
- Memory system deduplication: `render_memory_summary()` helper created; `MemorySummary` legacy field no longer written; data stored only in `memories.summary_bullets` array
- LLM debug logging added to `llm_service.py` and `profile_generation_service.py`
- Faction lore display fixed — factions without leaders no longer show "(Led by None)"
- Profile token limits increased: `npc_profile` 768→2048, `npc_chat` 512→1024
- Profile storage uses numeric IDs (not name-based)
- 17 unused imports removed, `__all__` and duplicate function fixes, 140 tests passing

## Architecture

```
Game DLL → Named Pipe → Flask Routes → Services → LLM Provider
```

- **Routes** — `chat_routes.py`, `identity_routes.py`, `data_routes.py`
- **Core** — `runtime_context.py`, `initialization.py`, `background_tasks.py`
- **Services** — ~34 active service modules organized into: profiles, lore, missions, chat, prompts, world state, utilities
- **Data** — `data/*.json` (world lore, geography, canon characters, factions, mission items, story hooks, names)
- **Config** — `config.py` + runtime JSON configs (models, providers, names, generic, localization)

## Current Status

- **Test Suite**: 140 tests passing across all modules
- **Lore System**: Fully migrated from text templates to structured JSON (`data/world_lore.json`)
- **Profile System**: Resolved circular dependencies by introducing `profile_factory.py`. Current shape:
  - `services/profile_factory.py`: Centralized deterministic profile creation and identity/storage utilities.
  - `profile_generation_service.py`: High-level profile generation, LLM integration, and regeneration flow.
  - `profile_identity_service.py`: Identity resolution, live context, and Markov chain-based unique name generation.
  - `profile_store.py`: Persistence, normalization, and memory summary generation.
  - renamed-generic profiles now use `OriginalGenericRole` + `IsRenamedGeneric` as the canonical preserved rename state
- **Ambient System**: Fixed critical bug — multiple same-named NPCs now tracked by instance key (`name|id`) instead of name-only
- **Memory System**: Deduplicated — `memories.summary_bullets` is the canonical source; legacy `MemorySummary` field read-only fallback for old profiles

## Pending Features

### Feature 1: Recruitment Resistance (Not Started)
**Status**: Planned — not implemented
**What's planned**: Trust meter, recruitment resistance calculation, stronger roleplay rules, faction-based difficulty
**Files to modify**: `action_intent_service.py`, `prompt_action_tags.txt`, `prompt_service.py`, `config.py`, `mission_service.py`
**Estimate**: 4-5 days

### Feature 2: Auto NPC Evolution (Not Started)
**Status**: Planned — not implemented
**What's planned**: Auto-trigger profile evolution based on memory accumulation, location tracking, encounter tracking, knowledge growth
**Files to modify**: `memory_service.py`, `profile_generation_service.py`, `profile_store.py`, `lore_knowledge_service.py`, `config.py`
**Estimate**: 8-12 days

### Feature 3: Lazy Naming — Phase 2-3 (Not Started)
**Status**: Phase 1 done ✅, Phase 2-3 planned
**What's planned**: Instance-aware profile storage (char_id in filename), template inheritance from generic roles, on-demand unique name generation
**Files to modify**: `profile_factory.py`, `profile_generation_service.py`, `chat_participant_service.py`, `config.py`
**Estimate**: 3-4 days

### Feature 4: Mission System Enhancements (Not Started)
**Status**: Planned — not implemented
**What's planned**: Shop type detection, military prefix detection, elite rewards, mission timers/urgency, relation-based action filtering
**Files to modify**: `mission_service.py`, `mission_items.json`, `config.py`, `action_intent_service.py`, `prompt_action_service.py`
**Estimate**: 4-7 days

### Pre-Work Items (Not Started)
- **Knowledge merge logic** — `lore_knowledge_service.py`: avoid duplicate paragraphs, cap field length
- **Event hooks** — background task integration for evolution triggers
- **Schema extensions** — `TrustMeter`, `VisitedLocations`, `NotableEncounters`, `ShopType` fields in profiles and `domain_records.py`
- **Config additions** — `TRUST_METER_CONFIG`, `AUTO_EVOLUTION_CONFIG`, `SHOP_TYPE_CONFIG`

## Module Index

### Entry Point
| File | Purpose |
|------|---------|
| `kenshi_llm_server.py` | Flask app + `ServerRuntime` state manager. Wires routes, services, core init, background threads. Named pipe listener. |

### Core
| File | Purpose |
|------|---------|
| `core/runtime_context.py` | `ServerRuntime` class — central state, dependency injection, service method binding. |
| `core/initialization.py` | Bootstrap sequence: load configs, migrate to campaigns, seed campaign dirs, build world index, populate registry. |
| `core/background_tasks.py` | Daemon threads: narrative synthesis loop, Player2 health ping, Kenshi process monitor (Windows/Wine). |

### Routes
| File | Purpose |
|------|---------|
| `routes/chat_routes.py` | `/chat`, `/chat/test` — main NPC dialogue endpoint, handles participant detection, prompt building, LLM calls, action/mission processing. |
| `routes/identity_routes.py` | `/identify`, `/identify/batch` — generic NPC detection, lore-based renaming, canon character preservation. |
| `routes/data_routes.py` | `/characters`, `/favorite`, `/events`, `/history`, `/context`, `/events/synthesize`, `/settings`, `/models`, `/campaigns`, `/campaigns/create`, `/campaigns/switch`, `/campaigns/cull`, `/player_profile`, `/regen_profile` — data access, settings, campaign management. |

### Profile System
| File | Purpose |
|------|---------|
| `services/profile_factory.py` | Central utility hub: deterministic profile creation, storage ID resolution (numeric ID preferred), and identity/path utilities. |
| `services/profile_generation_service.py` | Main profile generation owner: `get_character_data`, deterministic fallback (SHA-256), LLM generation, regen flow, profile prompt assembly, debug logging. |
| `services/profile_identity_service.py` | Identity resolution: race/gender/faction/job, generic/canon/animal detection, rename rules, live context registration/pruning, Markov chain-based unique name generation. |
| `services/profile_store.py` | File I/O: normalization, save/load status helpers, conversation history trimming, metadata patching. |
| `services/query_profiles.py` (155 lines) | Payload builders for `/characters`, `/favorite`, `/player_profile`, `/regen_profile` endpoints. |

### Lore & Knowledge System
| File | Purpose |
|------|---------|
| `services/lore_knowledge_service.py` | Faction knowledge from `data/world_lore.json`: knowledge layers (common/regional/specialist/hidden), faction rules, practical knowledge, opposition mapping, profile world knowledge context. |
| `services/lore_geography_service.py` | Geography data from `data/geography.json`: location lookup, faction context resolution, geography summaries, text mention detection. |

### Chat System
| File | Purpose |
|------|---------|
| `services/chat_service.py` | Main chat handler: parse request, prepare participants, build prompts, call LLM, process response actions/judgments, apply mission effects. |
| `services/chat_participant_service.py` | Determines which NPCs participate in chat (primary, listeners, radius-based), loads profiles, manages live context registration. |
| `services/chat_history_service.py` | Persists chat responses to conversation history, records events, triggers memory rollup. |

### Ambient System
| File | Purpose |
|------|---------|
| `services/ambient_service.py` | Ambient/radiant NPC banter: generate atmospheric multi-NPC conversations. **Fixed**: Uses instance keys (`name|id`) for per-NPC history tracking. `_find_banter_target()` disambiguates same-named NPCs. |

### Prompt System
| File | Purpose |
|------|---------|
| `services/prompt_service.py` | Builds chat/system prompt bundles, budgets/truncates sections, loads prompt template components, assembles final LLM message arrays. |
| `services/prompt_action_service.py` | Action guidance blocks for LLM prompts, mission-specific guidance, intent-aware action catalogs. |
| `services/context_render_service.py` | Renders chat context blocks: player status, inventory, recent history messages, memory summaries, geography, faction lore, events, and detailed NPC context strings. |

### Mission System
| File | Purpose |
|------|---------|
| `services/mission_service.py` | Core mission owner: grant/update runtime, mission lifecycle orchestration, rewards, role inference, mission formatting. |
| `services/mission_catalog_service.py` | Mission item catalog: normalize names, resolve item families, estimate values from `data/mission_items.json`. |
| `services/mission_store.py` | Load/save mission state JSON per campaign. Ensures mission files exist. |

### World State & Events
| File | Purpose |
|------|---------|
| `services/world_state_service.py` | Character lifecycle tracking (dead/imprisoned/enslaved), faction leaders, world state file (JSON), reconciliation, prompt blocks. |
| `services/event_service.py` | Record game events to history, throttle duplicates, generate global narrative rumors via LLM synthesis. |
| `services/query_history.py` | Payload builders for `/history`, `/events`, `/context`, `/events/synthesize` endpoints. |

### LLM & Communication
| File | Purpose |
|------|---------|
| `services/llm_service.py` | LLM API client: OpenRouter, Player2, etc. Retries, token refresh, health checks, response parsing. `LLMService` class. **Added**: Detailed debug logging for all LLM calls. |
| `services/pipe_service.py` | Windows named pipe communication with Kenshi DLL. `send_to_pipe`, `push_generic_names_to_dll`. |

### Utilities & Support
| File | Purpose |
|------|---------|
| `services/file_service.py` | File I/O utilities: read/write JSON and text, load canon characters, resolve mod file paths. |
| `services/settings_store.py` | Settings INI file: load, normalize, save, flatten changes, config radii. |
| `services/query_settings.py` | Payload builders for `/settings`, `/models` endpoints. Model switching, radius/language/timer updates. |
| `services/faction_service.py` | Faction metadata from `data/factions.json`. `get_faction_info` for formatted descriptions. **Fixed**: No longer shows "(Led by None)" for factions without leaders. |
| `services/domain_records.py` | Typed normalization records: CharacterSnapshot, MissionRecord, FactionRecord, WorldStateRecord with from_dict/to_dict. |
| `services/action_registry.py` | Action specs (ATTACK, JOIN_PARTY, TAKE_ITEM, etc.), categories, tag formatting/parsing, deduplication. |
| `services/action_intent_service.py` | Detect player intent flags (trade, recruit, violent, rescue) from conversation text. |
| `services/conversation_support.py` | Conversation utilities: action/judgment extraction, speaker parsing, response filtering. |
| `services/memory_service.py` | Roll up conversation history into memory summaries and long/short-term memory codes via LLM. **Added**: `render_memory_summary()` helper. Deduplicated storage. |
| `services/debug_log_service.py` | LLM debug logging: detailed and compact logs, prompt budget summaries, mission debug blocks. |
| `services/save_reader.py` | Parse Kenshi save files to build world index of character names from platoon data. |
| `services/campaign_service.py` | Campaign lifecycle: list, create, switch, cull campaigns, reset server state. |
| `services/utils.py` | Shared utilities: normalization, coercion, text clipping, seed helpers, distance/format helpers, general-purpose small utilities. |

### Data Files
| File | Purpose |
|------|---------|
| `data/world_lore.json` | Structured Kenshi lore: overview, history (First/Second Empire), current age, factions (knowledge/practical/laws/leaders/relations), regions, creatures, technology, minor factions. |
| `data/story_hooks.json` | Profile generation seeds: 69 story hooks, 30 personalities, 30 speech quirks, 32 backstory templates. |
| `data/names.json` | Race/gender-based name pools: Male (Greenlander/Scorchlander/Shek/Hive/Skeleton), Female (Greenlander/Scorchlander/Shek), Prefixes, Suffixes. |
| `data/geography.json` | Location data: towns, regions, controlling factions, connections, trade routes. |
| `data/canon_characters.json` | Named canon characters with pre-written profiles. |
| `data/factions.json` | Faction metadata and descriptions. |
| `data/mission_items.json` | Mission item catalog with families and values. |
| `data/generic_names.json` | Generic NPC detection data: generic names, prefixes, keywords, animal races, fallback Kenshi name pool. |

### Config
| File | Purpose |
|------|---------|
| `config.py` | Path resolution, runtime config loader, constants (animal races, generic names, Kenshi name pool, profile config). **Updated**: `npc_profile` max_tokens 768→2048, `npc_chat` max_tokens 512→1024. |

### Tests
| File | Coverage |
|------|----------|
| `tests/test_bootstrap.py` | Server bootstrap sequence. |
| `tests/test_routes_smoke.py` | Basic route endpoint smoke tests. |
| `tests/test_save_reader.py` | Save file parsing and world index building. |
| `tests/test_services_logic.py` | Comprehensive service logic tests (profile generation, lore knowledge, missions, world state, prompts, context rendering, renaming, identity). |
| `tests/test_settings_store.py` | Settings INI load/save/normalization. |
| `tests/test_mission_catalog.py` | Mission item catalog and value estimation. |
| `tests/test_markov_naming.py` | Markov chain name generation and uniqueness. |

## Key Data Flows

### Profile Creation
1. NPC identity resolved (race/gender/faction/job) from live context or game data
2. Storage ID resolved — **numeric ID preferred over name** (see `profile_factory.py:resolve_id`)
3. Deterministic seed profile created with JSON lore knowledge, story-hook personality, and canonical rename-role preservation when relevant
4. LLM enhancement attempted (uses species integrity block + faction-scoped world knowledge)
5. Falls back to deterministic profile if LLM fails
6. Profile saved to campaign/characters/

### Chat Request
1. Game DLL sends chat via named pipe → Flask `/chat`
2. Participants determined (primary NPC + listeners by radius)
3. Profiles loaded/generated for all participants (instance-aware via `name|id`)
4. Prompt bundle assembled (system prompt + NPC profiles + memory + context + action guidance + prior message history)
5. LLM called, response parsed for actions/judgments
6. Mission effects applied, history persisted, memory rollup triggered

### Ambient Banter (Fixed)
1. Game DLL sends ambient request with nearby NPCs (each with `name|id`)
2. LLM generates multi-NPC banter with `Name|ID: Message` format
3. **Instance-aware storage**: `_find_banter_target()` resolves banter to correct NPC instance
4. Each NPC's conversation history updated independently (no more shared profiles)

### Profile Regeneration (Manual)
1. `/regen_profile` endpoint called with NPC ID
2. Full `ConversationHistory` sent to LLM via `regenerate_profile()`
3. LLM returns updated Personality/Backstory/SpeechQuirks
4. Profile saved with new content
5. **TODO**: Switch to MemorySummary-based regeneration (saves ~95% tokens)

### Memory Rollup
1. After each chat, `maybe_rollup_character_memory()` processes new history lines
2. Lines summarized into bullet points, stored in `memories.summary_bullets`
3. Bullets compressed when limit exceeded (via LLM)
4. `render_memory_summary()` reads bullets (with legacy `MemorySummary` fallback)

*Last updated: 2026-04-19*
