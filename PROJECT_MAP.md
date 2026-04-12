# Sentient Sands — Project Map

## Executive Summary

Flask-based AI server for Kenshi NPC dialogue. Service-oriented architecture with ~50 service modules, 115 tests, ~30 API endpoints. Communicates with the Kenshi game DLL via Windows named pipe (run through Wine).

**Current Architecture State:** Mission, profile, prompt, and lore scopes have already been consolidated heavily. The active profile stack is `services/profile_factory.py` (central utilities), `profile_generation_service.py` (generation/prompt/regen), `profile_identity_service.py` (identity/naming), `profile_store.py` (persistence), and `query_profiles.py` (payloads). Prompt assembly is centered in `prompt_service.py` + `context_render_service.py`, and mission runtime is centered in `mission_service.py`.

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

- **Test Suite**: core service and route smoke suite currently passes. Added specialized tests for Markov naming and mission catalog.
- **Lore System**: Fully migrated from text templates to structured JSON (`data/world_lore.json`)
- **Profile System**: Resolved circular dependencies by introducing `profile_factory.py`. Current shape:
  - `services/profile_factory.py`: Centralized deterministic profile creation and identity/storage utilities.
  - `profile_generation_service.py`: High-level profile generation, LLM integration, and regeneration flow.
  - `profile_identity_service.py`: Identity resolution, live context, and Markov chain-based unique name generation.
  - `profile_store.py`: Persistence, normalization, and memory summary generation.
  - renamed-generic profiles now use `OriginalGenericRole` + `IsRenamedGeneric` as the canonical preserved rename state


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
| `services/profile_factory.py` | Central utility hub: deterministic profile creation, storage ID resolution, and identity/path utilities. |
| `services/profile_generation_service.py` | Main profile generation owner: `get_character_data`, deterministic fallback (SHA-256), LLM generation, regen flow, profile prompt assembly. |
| `services/profile_identity_service.py` | Identity resolution: race/gender/faction/job, generic/canon/animal detection, rename rules, live context registration/pruning, Markov chain-based unique name generation. |
| `services/profile_store.py` | File I/O: normalization, save/load status helpers, conversation history trimming, memory summary generation, metadata patching. |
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
| `services/llm_service.py` | LLM API client: OpenRouter, Player2, etc. Retries, token refresh, health checks, response parsing. `LLMService` class. |
| `services/pipe_service.py` | Windows named pipe communication with Kenshi DLL. `send_to_pipe`, `push_generic_names_to_dll`. |

### Utilities & Support
| File | Purpose |
|------|---------|
| `services/file_service.py` | File I/O utilities: read/write JSON and text, load canon characters, resolve mod file paths. |
| `services/settings_store.py` | Settings INI file: load, normalize, save, flatten changes, config radii. |
| `services/query_settings.py` | Payload builders for `/settings`, `/models` endpoints. Model switching, radius/language/timer updates. |
| `services/faction_service.py` | Faction metadata from `data/factions.json`. `get_faction_info` for formatted descriptions. |
| `services/domain_records.py` | Typed normalization records: CharacterSnapshot, MissionRecord, FactionRecord, WorldStateRecord with from_dict/to_dict. |
| `services/action_registry.py` | Action specs (ATTACK, JOIN_PARTY, TAKE_ITEM, etc.), categories, tag formatting/parsing, deduplication. |
| `services/action_intent_service.py` | Detect player intent flags (trade, recruit, violent, rescue) from conversation text. |
| `services/conversation_support.py` | Conversation utilities: action/judgment extraction, speaker parsing, response filtering. |
| `services/memory_service.py` | Roll up conversation history into memory summaries and long/short-term memory codes via LLM. |
| `services/ambient_service.py` | Ambient/radiant NPC banter: generate atmospheric multi-NPC conversations. |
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
| `config.py` | Path resolution, runtime config loader, constants (animal races, generic names, Kenshi name pool, profile config). |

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
2. Deterministic seed profile created with JSON lore knowledge, story-hook personality, and canonical rename-role preservation when relevant
3. LLM enhancement attempted (uses species integrity block + faction-scoped world knowledge)
4. Falls back to deterministic profile if LLM fails
5. Profile saved to campaign/characters/

### Chat Request
1. Game DLL sends chat via named pipe → Flask `/chat`
2. Participants determined (primary NPC + listeners by radius)
3. Profiles loaded/generated for all participants
4. Prompt bundle assembled (system prompt + NPC profiles + memory + context + action guidance + prior message history)
5. LLM called, response parsed for actions/judgments
6. Mission effects applied, history persisted, memory rollup triggered

### Lore Knowledge
- All faction knowledge sourced from `data/world_lore.json` (no text templates)
- Knowledge layers: common → regional → specialist → hidden, unlocked by job/context
- Opposition mapping from faction relations in JSON
- Profile generation uses faction-scoped knowledge bundles

*Last updated: 2026-04-12*
