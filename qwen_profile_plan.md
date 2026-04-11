# Profile Services Architecture Analysis

## Executive Summary

The profile system consists of **7 specialized services** (2,956 lines total) that manage NPC character profiles throughout their lifecycle. While well-organized by concern, there's significant opportunity for consolidation and simplification.

## Current Architecture

### Service Breakdown

| Service | Lines | Primary Responsibility |
|---------|-------|----------------------|
| `profile_access_service.py` | 637 | Main orchestrator - entry point for all profile operations |
| `profile_persistence_service.py` | 506 | File I/O, data normalization, metadata updates |
| `profile_identity_service.py` | 366 | Identity resolution, naming, animal detection, storage paths |
| `profile_generation_service.py` | 387 | Profile generation logic (LLM, deterministic, canon, fallback) |
| `profile_prompt_service.py` | 402 | Prompt construction for LLM profile generation |
| `profile_runtime_service.py` | 390 | Live context management, caching, runtime state |
| `profile_regen_service.py` | 165 | Profile regeneration/evolution from conversation history |

### Dependency Graph

```
┌─────────────────────────────────────────────────────────────┐
│                    EXTERNAL CALLERS                         │
│  (runtime_context, routes, chat_participant, query_*)       │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│              profile_access_service.py (ORCHESTRATOR)       │
│  - get_character_data() [MAIN ENTRY POINT]                  │
│  - generate_character_profile()                             │
│  - rename_character_profile()                               │
│  - seed_renamed_generic_profile()                           │
└────────────────────────┬────────────────────────────────────┘
                         │
        ┌────────────────┼────────────────┐
        │                │                │
        ▼                ▼                ▼
┌──────────────┐  ┌──────────────┐  ┌──────────────┐
│   identity   │  │  generation  │  │  persistence │
│   service    │  │   service    │  │   service    │
│              │  │              │  │              │
│ - is_animal  │  │- create_     │  │ - save_      │
│ - is_canon   │  │ deterministic│  │   character  │
│ - is_generic │  │- generate_llm│  │ - should_save│
│ - resolve_   │  │- build_canon │  │ - prepare_   │
│   storage_id │  │- build_      │  │   existing   │
│ - build_     │  │ fallback     │  │ - build_     │
│   animal_    │  │              │  │   generated_ │
│   profile    │  │              │  │   record     │
└──────────────┘  └──────┬───────┘  └──────────────┘
                         │
                         ▼
                ┌────────────────┐
                │   prompt       │
                │   service      │
                │                │
                │ - build_prompt │
                │ - deterministic│
                │   texts        │
                └────────────────┘

┌─────────────────────────────────────────────────────────────┐
│              profile_runtime_service.py (PARALLEL)          │
│  - Live context management (upsert, prune)                  │
│  - CharacterDataCache wrapper                               │
│  - Context field copying/parsing                            │
└─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────┐
│              profile_regen_service.py (STANDALONE)          │
│  - regenerate_profile() [API endpoint only]                 │
└─────────────────────────────────────────────────────────────┘
```

## Flow Analysis

### Main Flow: `get_character_data()`

This is the **primary entry point** called from:
- `runtime_context.py` (server wrapper)
- `chat_participant_service.py` (building chat context)
- `query_history.py` (history queries)
- `identity_routes.py` (rename API)
- `chat_history_service.py` (history building)

**Flow Steps:**

1. **Normalization** (`utils.py`)
   - `normalize_profile_lookup(name, char_id)` - clean name/ID

2. **Context Building** (`profile_generation_service.py`)
   - `build_profile_context(name, context, live_contexts, {})`
   - Merges live context + parsed context + animal detection

3. **Animal Check** (`profile_identity_service.py`)
   - `is_animal_entity(name, race)` - checks against ANIMAL_RACES
   - If animal: `build_animal_profile()` → return transient profile

4. **Storage ID Resolution** (`profile_identity_service.py`)
   - `resolve_existing_storage_id(characters_dir, name, char_id)`
   - Handles file existence checks, profile selection scoring

5. **Load or Generate** (`profile_access_service.py`)
   - `_load_or_generate_character_data()`
   - Branches based on file existence:
     - **Exists**: `_process_existing_character_data()`
     - **Missing**: `_generate_missing_character_data()`

6. **Existing Profile Path:**
   - `_prepare_loaded_character_data()` → `prepare_existing_character_data()` (persistence)
   - `_maybe_enhance_existing_character_data()` → `llm_enhance_profile()` → `generate_character_profile()`

7. **New Profile Path:**
   - Creates deterministic seed profile
   - If not `skip_generate`: calls LLM for enhancement
   - Saves profile with generation guard (prevents concurrent generation)

8. **Final Updates**
   - `_apply_final_updates()` - adds SourcePlatoons, conditional save

### Profile Generation Flow: `generate_character_profile()`

Called when a profile needs to be created or enhanced.

**Decision Tree:**

```
generate_character_profile()
│
├─► Resolve inputs (race, faction, job, etc.)
│
├─► Special Cases (PROFILE_FACTORIES registry):
│   │
│   ├─► is_player_squad_name() → build_player_squad_profile()
│   ├─► resolved["is_animal"] → build_animal_profile()
│   ├─► lower_name in canon_characters → build_canon_profile()
│   └─► name in (UNKNOWN, "Someone") → return None
│
├─► LLM Generation (generate_llm_profile_result()):
│   │
│   ├─► Build prompt (_build_single_profile_prompt)
│   ├─► Call LLM
│   ├─► Parse JSON response
│   └─► Normalize result
│
└─► Fallback (build_fallback_generated_profile()):
    │
    ├─► Deterministic texts (get_deterministic_profile_texts)
    ├─► Default knowledge fields
    └─► Return fallback profile
```

## Key Responsibilities & Overlaps

### Identity Resolution (3 services share this)

**profile_identity_service.py:**
- `is_animal_entity()` - animal detection
- `is_canon_character_name()` - canon check
- `is_npc_name_generic()` - generic role detection
- `resolve_effective_job()` - job resolution logic
- `recover_previous_identity()` - identity recovery
- `resolve_existing_storage_id()` - file-based resolution
- `build_character_profile_path()` - path construction

**profile_generation_service.py:**
- `resolve_profile_inputs()` - duplicates job resolution
- `build_profile_context()` - parses context, calls identity functions

**profile_access_service.py:**
- `_resolve_profile_generation_inputs()` - wrapper around generation service

**Issue:** Job resolution logic is duplicated across 3 files.

### Profile Building (4 services)

**profile_identity_service.py:**
- `build_animal_profile()` - animal profiles only

**profile_generation_service.py:**
- `build_player_squad_profile()` - player squad
- `build_canon_profile()` - canon characters
- `create_deterministic_profile()` - seed profiles
- `build_fallback_generated_profile()` - fallback profiles
- `normalize_generated_profile_result()` - normalization

**profile_persistence_service.py:**
- `build_generated_character_record()` - final record assembly
- `build_generation_context_for_existing_profile()` - context merging

**profile_access_service.py:**
- `PROFILE_FACTORIES` registry - dispatches to above

**Issue:** Profile building is fragmented across 4 files with unclear boundaries.

### Knowledge Fields (2 services)

**profile_generation_service.py:**
- Calls `build_default_knowledge_fields()` from lore_knowledge_service

**profile_persistence_service.py:**
- Calls `normalize_knowledge_fields()` from lore_knowledge_service
- Calls `build_default_knowledge_paragraph()` from lore_knowledge_service

**Issue:** Knowledge field handling is delegated to lore_knowledge_service, creating a circular dependency smell.

## Duplication Analysis

### Function Duplication

1. **Job Resolution** (3 locations):
   - `profile_identity_service.py:resolve_effective_job()`
   - `profile_generation_service.py:resolve_profile_inputs()` (calls above)
   - `profile_persistence_service.py:_update_job_field()` (similar logic)

2. **Previous Identity Recovery** (4 locations):
   - `profile_identity_service.py:recover_previous_identity()` (main)
   - `profile_generation_service.py:create_deterministic_profile()` (calls above)
   - `profile_generation_service.py:build_profile_context()` (calls above)
   - `profile_persistence_service.py:prepare_existing_character_data()` (calls above)

3. **Context Parsing** (2 locations):
   - `profile_identity_service.py:parse_context_data()`
   - `profile_runtime_service.py:parse_profile_context()` (nearly identical)

4. **Profile Path Building** (2 locations):
   - `profile_identity_service.py:build_character_profile_path()`
   - `profile_regen_service.py:_build_profile_path()` (duplicates sanitize logic)

### Logic Duplication

1. **Animal Detection**: Called from 5 different places
2. **Generic Name Detection**: Called from 7 different places
3. **Knowledge Field Normalization**: Called from 3 different services

## Simplification Opportunities

### 🎯 Priority 1: Consolidate Identity Logic

**Create `profile_identity_core.py` (merge into identity_service):**

Move all identity-related logic to ONE place:
- Animal detection
- Canon detection
- Generic name detection
- Job resolution
- Previous identity recovery
- Storage ID resolution
- Profile path building

**Eliminate:**
- `profile_generation_service.py:resolve_profile_inputs()` → move to identity
- `profile_persistence_service.py:_update_job_field()` → use identity service
- `profile_regen_service.py:_refresh_profile_identity()` → use identity service

**Savings:** ~80 lines, clearer separation of concerns

### 🎯 Priority 2: Merge Profile Building

**Create unified `profile_builder.py`:**

Combine all profile construction:
- Animal profiles
- Player squad profiles
- Canon profiles
- Deterministic seed profiles
- Fallback profiles
- Generated character records

**Current fragmentation:**
```
profile_identity_service:    build_animal_profile()
profile_generation_service:  build_player_squad_profile()
                             build_canon_profile()
                             create_deterministic_profile()
                             build_fallback_generated_profile()
profile_persistence_service: build_generated_character_record()
```

**Unified interface:**
```python
def build_profile(profile_type: str, **kwargs) -> dict:
    builders = {
        "animal": build_animal_profile,
        "player_squad": build_player_squad_profile,
        "canon": build_canon_profile,
        "deterministic": create_deterministic_profile,
        "fallback": build_fallback_generated_profile,
        "generated_record": build_generated_character_record,
    }
    return builders[profile_type](**kwargs)
```

**Savings:** ~120 lines, single source of truth

### 🎯 Priority 3: Simplify Access Service

**The `profile_access_service.py` is too large (637 lines).**

It acts as a mega-orchestrator with:
- 17 private functions
- Complex decision trees
- Mixed concerns (I/O, generation, persistence)

**Split into:**

1. **`profile_repository.py`** (file I/O):
   - `_load_existing_character_data()`
   - `_save_character_data()`
   - Profile existence checks

2. **`profile_orchestrator.py`** (main flow):
   - `get_character_data()` - simplified flow
   - `generate_character_profile()` - simplified flow
   - Decision logic only (no I/O, no building)

3. Keep `profile_access_service.py` as thin wrapper for backward compatibility

**Savings:** Better maintainability, ~100 lines moved to clearer locations

### 🎯 Priority 4: Eliminate Runtime Service Duplication

**`profile_runtime_service.py` has overlapping concerns:**

- `parse_profile_context()` duplicates `parse_context_data()`
- `CharacterDataCache` is a simple wrapper (could be inline)
- Live context management is mixed with profile lookups

**Consolidate:**
- Move `parse_profile_context()` → `profile_identity_service.py` (merge with `parse_context_data`)
- Inline `CharacterDataCache` into `runtime_context.py` (it's only used there)
- Keep live context functions separate (they're well-defined)

**Savings:** ~60 lines

### 🎯 Priority 5: Simplify Prompt Service

**`profile_prompt_service.py` (402 lines) is mostly data:**

- 38 lines: backstory data loading
- 58 lines: deterministic text generation
- 130 lines: prompt building helpers
- 176 lines: single large `_build_single_profile_prompt()`

**Suggestions:**
- Move backstory data to `config.py` (it's static configuration)
- Split `_build_single_profile_prompt()` into smaller, testable pieces
- Extract species integrity block to separate service (lore-related)

**Savings:** ~50 lines, better testability

### 🎯 Priority 6: Regen Service is Already Minimal

**`profile_regen_service.py` (165 lines) is well-scoped:**
- Single public function: `regenerate_profile()`
- All private helpers are tightly coupled
- No duplication with other services

**Keep as-is.**

## Proposed Architecture

### After Refactoring (5 files, ~2,400 lines)

```
┌─────────────────────────────────────────────────────────────┐
│              profile_orchestrator.py (~300 lines)           │
│  - get_character_data() [MAIN ENTRY]                        │
│  - generate_character_profile()                             │
│  - rename_character_profile()                               │
│  - Decision logic only (delegates to other services)        │
└────────────────────────┬────────────────────────────────────┘
                         │
        ┌────────────────┼────────────────┐
        │                │                │
        ▼                ▼                ▼
┌──────────────┐  ┌──────────────┐  ┌──────────────┐
│   identity   │  │    builder   │  │  repository  │
│   service    │  │   service    │  │   service    │
│   (~250)     │  │   (~350)     │  │   (~150)     │
│              │  │              │  │              │
│ - is_*()     │  │- build_     │  │ - load_      │
│ - resolve_   │  │  profile()  │  │   profile()  │
│ - sanitize_  │  │ (unified    │  │ - save_      │
│              │  │  interface) │  │   profile()  │
└──────────────┘  └──────────────┘  └──────────────┘
                         │
                         ▼
                ┌────────────────┐
                │   prompt       │
                │   service      │
                │   (~250)       │
                │ (simplified)   │
                └────────────────┘

┌─────────────────────────────────────────────────────────────┐
│              profile_runtime_service.py (~250 lines)        │
│  - Live context management ONLY (no profile parsing)        │
└─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────┐
│              profile_regen_service.py (165 lines)           │
│  - Unchanged                                                  │
└─────────────────────────────────────────────────────────────┘
```

### File Mapping

| Current File | New File(s) | Lines Change |
|--------------|-------------|--------------|
| `profile_access_service.py` (637) | `profile_orchestrator.py` (300) + `profile_repository.py` (150) | -187 |
| `profile_identity_service.py` (366) | `profile_identity_service.py` (250) | -116 |
| `profile_generation_service.py` (387) | `profile_builder.py` (350) | -37 |
| `profile_persistence_service.py` (506) | `profile_repository.py` (150) + `profile_builder.py` (shared) | -356 |
| `profile_prompt_service.py` (402) | `profile_prompt_service.py` (250) | -152 |
| `profile_runtime_service.py` (390) | `profile_runtime_service.py` (250) | -140 |
| `profile_regen_service.py` (165) | `profile_regen_service.py` (165) | 0 |
| **TOTAL** | **6 files** | **-988 lines** |

**Net Result:** 2,956 → ~1,968 lines (-33% reduction)

## Implementation Plan

### Phase 1: Identity Consolidation (Low Risk)

1. Move `resolve_profile_inputs()` to `profile_identity_service.py`
2. Update all callers (generation, persistence services)
3. Remove duplicate job resolution logic
4. **Tests:** All 115 tests must pass

### Phase 2: Builder Unification (Medium Risk)

1. Create `profile_builder.py` with unified `build_profile()` interface
2. Move all profile building functions
3. Update `profile_access_service.py` to use new builder
4. **Tests:** Profile generation tests, canon character tests

### Phase 3: Access Service Split (Medium Risk)

1. Extract file I/O to `profile_repository.py`
2. Simplify `profile_orchestrator.py` (decision logic only)
3. Keep `profile_access_service.py` as compatibility wrapper
4. **Tests:** Full test suite (affects all profile operations)

### Phase 4: Runtime & Prompt Cleanup (Low Risk)

1. Merge context parsing functions
2. Inline `CharacterDataCache`
3. Move backstory data to config
4. **Tests:** Runtime context tests, prompt tests

## Risks & Mitigations

### Risk 1: Breaking Changes

**Mitigation:** Keep `profile_access_service.py` as compatibility layer with deprecated warnings

### Risk 2: Test Coverage Gaps

**Mitigation:** Run full test suite after each phase, add integration tests for key flows

### Risk 3: Circular Dependencies

**Mitigation:** Carefully audit imports after each merge, use dependency graph visualization

## Conclusion

The profile system is **well-organized but over-segmented**. The 7-service architecture creates unnecessary fragmentation with:

- **4 files** handling profile building
- **3 files** handling identity resolution
- **2 files** handling context parsing
- **15+ duplicated function calls** across services

**Recommended approach:** Consolidate to 5 services with clearer boundaries:
1. **Orchestrator** - high-level flow
2. **Identity** - all resolution logic
3. **Builder** - all profile construction
4. **Repository** - all file I/O
5. **Runtime** - live context only
6. **Regen** - standalone (unchanged)
7. **Prompt** - simplified (unchanged core)

This reduces complexity by ~33% while maintaining all functionality and improving maintainability.
