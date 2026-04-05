# Sentient Sands — Project Map & Code Audit

> For the current improvement plan, see [IMPROVEMENT_PLAN.md](IMPROVEMENT_PLAN.md).

## Executive Summary

Flask-based AI server for Kenshi NPC dialogue. Service-oriented architecture with dependency injection via `ServerRuntime`. 50+ service modules, 111 tests, ~30 API endpoints.

## Architecture

```
Game DLL → Named Pipe → Flask Routes → Services → LLM Provider
```

- **Routes** — `chat_routes.py`, `identity_routes.py`, `data_routes.py`
- **Core** — `runtime_context.py`, `initialization.py`, `background_tasks.py`
- **Services** — 50+ modules: LLM, chat, profiles, missions, lore, prompts, world state
- **Data** — `geography.json`, `canon_characters.json`, `factions.json`, `mission_items.json`
- **Config** — `models.json`, `providers.json`, `names.json`, `localization.json`

## Test Status

111 passed, 5 skipped (bootstrap and route smoke tests require a running server).

## Known Issues (post-fix)

- Thread safety: `EVENT_HISTORY`, `WORLD_STATE`, `switch_campaign`, and `PLAYER_CONTEXT` writes are not fully locked
- `CharacterDataCache` has no eviction (per-request in current usage, so low impact)
- `enable_debug_logs` now exposed in settings API (fixed)
- Mission item family matching now handles substring aliases like "Rum" → "Cactus Rum" (fixed)
- Snapshot mode for mission transfers now functional (fixed)

*Last updated: 2026-04-05*
