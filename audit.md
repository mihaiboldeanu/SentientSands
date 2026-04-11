# Profile Services Audit

**Audit Date:** April 11, 2026  
**Auditor:** opencode  
**Scope:** Profile generation, identity management, persistence, and querying services

---

## 1. Executive Summary

The profile services are distributed across **4 primary modules** (not 7 as initially suggested):

| File | Lines | Primary Responsibility |
|------|-------|----------------------|
| `profile_generation_service.py` | 1,240 | LLM-based profile generation, fallback generation, profile regeneration |
| `profile_identity_service.py` | 975 | Identity resolution, live context management, naming/conversion |
| `profile_store.py` | 400 | File I/O, normalization, metadata updates |
| `query_profiles.py` | 155 | Character listing, favorites, player profile management |
| `prompt_service.py` | 838 | NPC profile embedding in chat prompts |

**Key Findings:**
- **High coupling** between generation and identity services (bidirectional imports)
- **Missing separation of concerns**: Persistence logic mixed with generation logic
- **Inconsistent naming**: `profile_store.py` handles persistence but is not named `profile_persistence_service.py`
- **Animal handling**: Scattered across multiple files with duplicate logic
- **Memory management**: No centralized memory service; memory logic embedded in store and generation

---

## 2. Architecture Overview

```mermaid
graph TD
    A[Game Event] --> B[prompt_service.py]
    B --> C[prompt_action_service.py]
    B --> D[profile_generation_service.py]
    D --> E[profile_identity_service.py]
    E --> F[profile_store.py]
    F --> G[File System]
    D --> H[lore_knowledge_service.py]
    D --> I[LLM Service]
    H --> J[Faction/Race Knowledge]
    
    K[query_profiles.py] --> G
    K --> L[UI/Client]
```

**Data Flow:**
1. **Entry Point**: `prompt_service.py` initiates character data requests
2. **Context Resolution**: `profile_identity_service.py` resolves live context and storage IDs
3. **Generation**: `profile_generation_service.py` generates or retrieves profiles
4. **Persistence**: `profile_store.py` handles file I/O and normalization
5. **Querying**: `query_profiles.py` provides listing and user-facing operations

---

## 3. Detailed Service Audit

### 3.1 profile_generation_service.py (1,240 lines)

**Purpose:** Core profile generation engine handling LLM-based generation, deterministic fallbacks, and profile regeneration.

**Key Functions:**

| Function | Lines | Description |
|----------|-------|-------------|
| `generate_character_profile()` | 487-554 | Main entry point for profile generation |
| `get_character_data()` | 815-945 | Orchestrates retrieval, generation, and persistence |
| `generate_llm_profile_result()` | 948-1017 | LLM call and JSON parsing for profile generation |
| `create_deterministic_profile()` | 557-624 | Fallback generation without LLM |
| `regenerate_profile()` | 1087-1144 | API endpoint for profile evolution |
| `build_fallback_generated_profile()` | 1147-1192 | Deterministic fallback data structure |

**Critical Concerns:**

1. **Line 557-624 `create_deterministic_profile()`**: Creates profiles without LLM. This is a heavy function with multiple dependencies on `profile_identity_service.py`, creating circular imports.

2. **Line 815-945 `get_character_data()`**: This is a **god function** that orchestrates the entire profile lifecycle. It handles:
   - Normalization (line 830)
   - Animal detection (line 841)
   - File I/O (line 853)
   - Metadata updates (line 868)
   - LLM generation (line 877)
   - Fallback creation (line 906)
   
   **Recommendation:** Split into `retrieve_character_data()` and `ensure_character_profile()`.

3. **Line 1087-1144 `regenerate_profile()`**: This is an API endpoint (returns HTTP-style tuples like `({"status": "ok"}, 200)`). This suggests the file mixes service logic with API handlers.

4. **Line 1147-1192 `build_fallback_generated_profile()`**: Creates deterministic fallbacks. The function takes 8 parameters, indicating high coupling to the world state.

**Code Quality Issues:**
- **Line 252-284 `_special_generated_profile()`**: Uses Python's `...` (Ellipsis) as a sentinel value (line 284), which is unconventional but functional for "not handled yet" semantics.
- **Line 987 `call_llm()`**: Direct LLM call without error handling for the specific `npc_profile` request type.

---

### 3.2 profile_identity_service.py (975 lines)

**Purpose:** Identity resolution, live context management, and character metadata extraction.

**Key Functions:**

| Function | Lines | Description |
|----------|-------|-------------|
| `resolve_profile_context()` | 377-443 | Central context resolution with live context merging |
| `upsert_live_context()` | 157-182 | Updates in-memory character state |
| `prune_live_contexts()` | 185-227 | Garbage collection for stale non-canon NPCs |
| `resolve_effective_job()` | 538-555 | Resolves character job from multiple sources |
| `recover_previous_identity()` | 562-581 | Recovers original generic role before naming |
| `build_animal_profile()` | 596-625 | Creates simplified animal profiles |

**Critical Concerns:**

1. **Line 377-443 `resolve_profile_context()`**: This is the **heart of identity resolution**. It merges:
   - Live contexts (runtime state)
   - Provided context (JSON string or dict)
   - File system resolution (storage IDs)
   - Identity attributes (race, faction, job, etc.)
   
   **Conc**ern:** The function is 66 lines long and handles too many responsibilities. It should be split into:
   - `merge_contexts()` - combines live and provided context
   - `resolve_storage_id()` - finds or creates storage ID
   - `enrich_context()` - adds derived fields (is_animal, is_canon, etc.)

2. **Line 185-227 `prune_live_contexts()`**: Handles garbage collection with configurable limits (`LIVE_CONTEXT_MAX_NONCANON` = 400, line 32). The logic is complex: it handles stale entries (line 211), overflow (line 222), and protected names (line 196).

3. **Line 538-555 `resolve_effective_job()`**: Determines a character's job from explicit values, previous identities, or generic name detection. This is called from both `profile_generation_service.py` and `profile_store.py`, creating tight coupling.

4. **Line 596-625 `build_animal_profile()`**: Creates simplified profiles for animals. **Issue:** This logic is duplicated in `profile_generation_service.py` line 841-849.

**Code Quality Issues:**
- **Line 32-37**: Module-level constants `PLACEHOLDER_PERSONALITIES` and `PLACEHOLDER_BACKSTORIES` imported from config but not clearly documented.
- **Line 105-129**: Helper functions `_meaningful_character_state()` and `_resolve_live_character_state()` handle lifecycle state (alive/dead/etc.) but this logic is not centralized.

---

### 3.3 profile_store.py (400 lines)

**Purpose:** File persistence, normalization, and metadata updates.

**Key Functions:**

| Function | Lines | Description |
|----------|-------|-------------|
| `save_character_data()` | 39-65 | Writes normalized profile to JSON file |
| `prepare_existing_character_data()` | 159-219 | Patches existing data with canonical values |
| `update_existing_character_metadata_from_context()` | 320-330 | Updates metadata from runtime context |
| `profile_generation_guard()` | 337-361 | Context manager preventing concurrent generation |
| `try_migrate_renamed_profile_file()` | 362-389 | Handles file migration on rename |

**Critical Concerns:**

1. **Line 39-65 `save_character_data()`**: Normalizes data using `normalize_character_record()` (from `domain_records.py`) before saving. **Concern:** This introduces a dependency on `domain_records.py` which is not imported in the generation service, suggesting inconsistent normalization.

2. **Line 159-219 `prepare_existing_character_data()`**: This function handles **canonical character patching** (lines 162-168). It checks if a character is canon and applies patches from `canon_characters`. **Issue:** The logic for detecting "broken" profiles (line 135-142 `_profile_needs_canonical_patch()`) is internal and not exposed.

3. **Line 337-361 `profile_generation_guard()`**: A context manager that prevents concurrent generation for the same character. Uses a timeout (`PROFILE_GENERATION_TIMEOUT` from config, line 36). **Concern:** The stale entry cleanup (line 343-347) runs every time a guard is acquired, which is inefficient.

4. **Line 362-389 `try_migrate_renamed_profile_file()`**: Handles file system migration when a character is renamed. This is a **side effect** that belongs in the identity service, not the store.

**Code Quality Issues:**
- **Line 88-90**: `MAX_CONVERSATION_HISTORY` is used to truncate history on save, but the limit is hardcoded from config without documentation of what the limit represents (e.g., "last 50 lines").
- **Line 98-118**: The function `_prepare_data_for_save()` sets default values for knowledge fields. This is **data mutation** that should be documented.

---

### 3.4 query_profiles.py (155 lines)

**Purpose:** User-facing operations: listing characters, managing favorites, player profile.

**Key Functions:**

| Function | Lines | Description |
|----------|-------|-------------|
| `list_characters_payload()` | 8-68 | Lists characters with sorting and filtering |
| `toggle_favorite_payload()` | 98-109 | Manages favorite character list |
| `get_player_profile_payload()` | 111-123 | Retrieves player bio and faction |
| `save_player_profile()` | 124-148 | Updates player profile files |

**Critical Concerns:**

1. **Line 8-68 `list_characters_payload()`**: This function filters characters by whether they have a "direct conversation" (line 27, `_has_direct_conversation()`). **Issue:** This filters out characters that have been generated but not yet interacted with, which may be unexpected behavior.

2. **Line 48-50**: Deduplication logic keeps the latest file if there are multiple files with the same display name (line 49 checks for `_` in storage ID). This is a **hack** that assumes underscore indicates a duplicate.

3. **Line 111-148**: Player profile functions are mixed with character list functions. **Recommendation:** Split into `query_player.py` and `query_characters.py`.

---

### 3.5 prompt_service.py (838 lines) - Profile Integration

**Purpose:** Builds LLM prompts, including NPC profile embedding.

**Profile-Related Functions:**

| Function | Lines | Description |
|----------|-------|-------------|
| `_build_npc_profiles_block()` | 590-641 | Embeds NPC profiles into chat prompts |
| `_merge_mission_giver_profile()` | 64-94 | Merges mission context with character profile |

**Critical Concerns:**

1. **Line 590-641 `_build_npc_profiles_block()`**: This function constructs the NPC profile text embedded in chat prompts. It includes:
   - Basic attributes (Race, Faction, Job)
   - Personality and Backstory
   - Knowledge fields (Common, Regional, Faction, Role)
   - HiddenKnowledge (conditional on relation score, line 624)
   - Live context (location, distance, etc.)
   
   **Concern:** This is a **huge string builder** with conditional logic scattered throughout. The function is 51 lines long and handles too many concerns.

2. **Line 64-94 `_merge_mission_giver_profile()`**: Merges mission context into character profile. This creates a **hidden dependency** between mission service and profile service.

---

## 4. Code Quality Analysis

### 4.1 Duplication

1. **Animal Detection**: 
   - `profile_identity_service.py:583-589` `is_animal_entity()`
   - `profile_generation_service.py:841-849` duplicates the check
   - `prompt_service.py:649` checks again with different logic

2. **Previous Identity Recovery**:
   - `profile_identity_service.py:562-581` `recover_previous_identity()`
   - Called from `profile_generation_service.py:567`, `profile_store.py:195`, `profile_store.py:237`
   - **Recommendation:** Make this a centralized utility.

3. **Job Resolution**:
   - `profile_identity_service.py:538-555` `resolve_effective_job()`
   - Called from 6+ locations across files
   - **Recommendation:** Extract to `utils.py` or keep in identity but document as public API.

### 4.2 Complexity

| File | Cyclomatic Complexity (Est.) | Concern Level |
|------|------------------------------|---------------|
| `profile_generation_service.py` | High (1,240 lines, 30+ functions) | 🔴 Critical |
| `profile_identity_service.py` | Medium-High (975 lines, 25+ functions) | 🟠 High |
| `profile_store.py` | Medium (400 lines, 12 functions) | 🟡 Moderate |
| `query_profiles.py` | Low (155 lines, 5 functions) | 🟢 Low |

**Highest Complexity Functions:**
- `get_character_data()` (lines 815-945): 70+ lines, multiple nested conditionals
- `resolve_profile_context()` (lines 377-443): 66 lines, complex merging logic
- `_build_npc_profiles_block()` (lines 590-641): 51 lines, string concatenation hell

### 4.3 Coupling

**Bidirectional Dependencies:**
```python
# profile_generation_service imports from profile_identity_service
from services.profile_identity_service import (
    build_animal_profile,
    recover_previous_identity,
    resolve_effective_job,
    # ... 8 more imports
)

# profile_identity_service imports from profile_generation_service
from services.profile_generation_service import create_deterministic_profile
```
**Issue:** This creates a circular import risk and tight coupling.

**Cross-Cutting Concerns:**
- **LLM Service**: Called from `profile_generation_service.py:987` and `prompt_service.py`
- **File Service**: Called from all 4 files
- **Lore Knowledge Service**: Called from `profile_generation_service.py` and `profile_store.py`

---

## 5. Risk Assessment

| Risk | Severity | Impact | Mitigation |
|------|----------|--------|------------|
| **Circular Imports** | 🔴 High | Generation and identity services import each other | Extract common utilities to `utils.py` or create `profile_common.py` |
| **God Function** | 🔴 High | `get_character_data()` handles retrieval, generation, and persistence | Split into separate concerns |
| **Missing Persistence Service** | 🟠 Medium | `profile_store.py` is not named as a service, causing confusion | Rename to `profile_persistence_service.py` |
| **Memory Leaks** | 🟠 Medium | `prune_live_contexts()` runs infrequently (line 185) | Add scheduled pruning or on-access pruning |
| **Concurrent Generation** | 🟡 Low | `profile_generation_guard()` prevents concurrent generation | Document timeout behavior |
| **String Concatenation** | 🟡 Low | `_build_npc_profiles_block()` uses string concatenation | Use f-strings or template formatting |

---

## 6. Recommendations for Improvement

### 6.1 Immediate (High Priority)

1. **Extract Common Utilities** (lines 538-625 in `profile_identity_service.py`):
   - Move `resolve_effective_job()`, `recover_previous_identity()`, `is_animal_entity()` to `utils.py`
   - This breaks the circular import between generation and identity services.

2. **Split `get_character_data()`** (line 815):
   ```python
   # Split into:
   def retrieve_character_data(name, context, ...):  # Just retrieval
   def ensure_character_profile(name, data, ...):    # Generation if needed
   ```

3. **Rename `profile_store.py`** to `profile_persistence_service.py` to match the naming convention of other services.

### 6.2 Short-Term (Medium Priority)

4. **Centralize Memory Management**:
   - Create `profile_memory_service.py` to handle:
     - `ConversationHistory` truncation (currently in `profile_store.py:88`)
     - `MemorySummary` generation (currently in `context_render_service.py`)
     - Memory merging (currently in `profile_store.py:279-318`)

5. **Consolidate Animal Handling**:
   - Create `build_animal_profile()` in `profile_identity_service.py` as the single source of truth
   - Remove duplicate logic in `profile_generation_service.py:841-849`

6. **Add Type Hints**:
   - The codebase uses Python 3.12+. Add type hints to the 30+ functions in `profile_generation_service.py` to improve code clarity.

### 6.3 Long-Term (Low Priority)

7. **Create Profile Tier System**:
   - The code mentions `ProfileTier` (lines 622, 683, 1199 in `profile_generation_service.py`) with values: `seed`, `llm`, `canon`, `extended`.
   - Document this clearly and ensure consistent usage across services.

8. **Add Unit Tests**:
   - Test `prune_live_contexts()` with edge cases (empty, full, mixed canon/non-canon)
   - Test `profile_generation_guard()` timeout behavior

---

## 7. Consolidation Plan

If consolidation is desired, consider this structure:

```
services/
├── profile_service.py          # Core generation logic (was profile_generation_service.py)
├── profile_identity.py          # Identity resolution (was profile_identity_service.py)
├── profile_persistence.py       # File I/O (was profile_store.py)
├── profile_query.py             # Listing/Querying (was query_profiles.py)
└── profile_context.py           # Shared context builders (NEW - extracts common context building)
```

**Migration Steps:**
1. Move `resolve_effective_job()` and `recover_previous_identity()` to `profile_context.py`
2. Split `get_character_data()` into `retrieve()` and `ensure_generated()`
3. Move `regenerate_profile()` to `profile_service.py` (it's already there, but ensure it's documented as public API)
4. Add a `ProfileService` class to encapsulate the main entry points (optional, if class-based structure is preferred)

---

## Appendix: Key Line References

### Critical Functions
- `profile_generation_service.py:487` - Main generation entry point
- `profile_generation_service.py:815` - God function for character data
- `profile_identity_service.py:377` - Context resolution
- `profile_store.py:39` - Persistence entry point

### Configuration Constants
- `profile_identity_service.py:32` - `LIVE_CONTEXT_MAX_NONCANON` (400)
- `profile_identity_service.py:33` - `LIVE_CONTEXT_STALE_DAYS` (2)
- `profile_store.py:36` - `PROFILE_GENERATION_TIMEOUT` (from config)
- `profile_store.py:35` - `MAX_CONVERSATION_HISTORY` (from config)

### Error Prone Areas
- `profile_generation_service.py:987` - LLM call without specific error handling
- `profile_store.py:135-142` - Canonical patch detection logic
- `query_profiles.py:48-50` - Deduplication logic (underscore check)

---

**End of Audit**
