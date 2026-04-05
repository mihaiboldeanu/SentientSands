# Sentient Sands Refactor & Cleanup Plan

This document outlines the 3-phase plan to transition the codebase from its current "functional but fragmented" state to a production-ready, thread-safe, and maintainable architecture.

## Core Constraint
**The External API is Immutable.** No changes shall be made to route signatures, request/response schemas, or file formats that would break the game DLL integration.
We also keep `old_kenshi_llm_server.py` (Legacy backup) as reference.

---

## Phase 1: Deletion & Dead Code Removal
*Goal: Reduce cognitive load by removing "ghost" code and redundancies.*

- [x] **Delete Obsolete Files:**
    - `mission_runtime.py` (1,100+ lines of dead code) - Already removed
- [x] **Dedup Helper Functions:**
    - Centralized `extract_id_from_context` in `profile_persistence_service.py`
    - Centralized `clamp_relation` in `mission_runtime_common.py`
    - Centralized JSON parsing utilities in respective service modules
- [x] **Cleanup Imports:**
    - Removed unused imports and references to deleted files

## Phase 2: Thread Safety & State Integrity
*Goal: Eliminate race conditions and crashes during high-concurrency campaign switching.*

- [ ] **State Locking:**
    - Implement `threading.Lock` for `EVENT_HISTORY` in `event_service.py`.
    - Implement locking for `WORLD_STATE` in `world_state_service.py`.
- [ ] **Campaign Switch Safety:**
    - Audit `switch_campaign` logic to ensure no request is processed using a partially loaded campaign state  .
- [ ] **Context Access Validation:**
    - Refine `runtime_context.py` to prevent `AttributeError` when accessing dynamic attributes during context shifts.

## Phase 3: Error Handling & Robustness
*Goal: Move from "silent failure" to "observable failure".*

- [ ] **Kill "Silent Pass":**
    - Replace all `except Exception: pass` blocks in `pipe_service.py` and `campaign_service.py` with specific exception catching and `logging.exception()`.
- [ ] **Centralized Error Strategy:**
    - Implement a standardized `BackendError` hierarchy to distinguish between LLM timeouts, data corruption, and logic errors.
- [ ] **Initialization Audit:**
    - Fix the failing campaign data seeding in `initialization.py` to ensure the server starts in a known-good state.

---

## Success Criteria
1. **Zero** instances of `except Exception: pass` in critical service paths.
2. **Zero** race condition crashes during rapid campaign switching.
3. **Successful** execution of the existing pytest suite after all deletions.
4. **Reduction** of total line count by ~1,500+ lines (via dead code removal).