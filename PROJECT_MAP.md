# Sentient Sands architecture

The Kenshi DLL sends HTTP requests to Flask. Python builds dialogue and returns
speech/actions in the existing JSON format. Python also sends notifications and
configuration through the existing Windows named pipe. The DLL contract is fixed:
route paths, JSON payloads, pipe commands, and INI keys are preserved. The old
`routes/`/`dll_src/` hash baseline predates this tree; payload compatibility is
verified by the route-smoke and runtime-contract tests.

## Ownership

| Area | Owner | Responsibility |
| --- | --- | --- |
| Composition | `core/runtime_context.py` | Direct runtime state, dependencies, campaign snapshots, service entry points |
| Startup | `core/initialization.py`, `kenshi_llm_server.py` | Configs, campaign loading, Flask registration |
| Background work | `core/background_tasks.py` | One bounded profile/memory queue; synthesis and process/session monitoring |
| Chat | `services/chat_service.py` | Request normalization, model call, response/action orchestration |
| Live context + participants | `services/live_context_service.py` | Serial-aware lookup/update/pruning, raw context normalization, listener radii, profile loading |
| Ambient | `services/ambient_service.py` | Nearby NPC banter using shared parsing and persistence |
| Dialogue | `services/dialogue.py` | Action catalog, known speakers, visible speech, action extraction |
| Prompts | `services/prompt_service.py` | Assemble identity, context, memory, and instructions |
| Prompt policy | `services/prompt_policy.py` | Action guidance, mode/species rules, section + provider context budgets |
| Live context | `services/live_context_service.py` | Serial-aware lookup/update/pruning and raw context normalization |
| Identity | `services/identity_resolver_service.py` | ID precedence, original roles, canonical/generic identity |
| Records | `services/domain_records.py` | Character/mission/faction/world-state record normalization |
| Names | `services/profile_identity_service.py` | Rename flow and affixes; name construction in `profile_store.py` |
| Profiles | `services/profile_generation_service.py` | Load/seed, profile prompts, enhance, merge latest save |
| Profile storage | `services/profile_store.py` | Save normalization, paths, IDs, deterministic profiles, name pools |
| History + memory | `services/chat_history_service.py` | Shared history transactions, prompt history rendering, memory rollup |
| Missions | `services/mission_service.py` | Eligibility, creation, grant, mission descriptions |
| Mission actions | `services/mission_service_actions.py` | Progress, transfers, one-time rewards |
| Mission data | `services/mission_data.py` | Item catalogs and campaign state |
| World | `services/world_state_service.py`, `services/event_service.py` | Lifecycle observations, event history, narrative synthesis |
| Lore | `services/lore_knowledge_service.py`, `services/world_places.py` | Knowledge entries plus places/factions reference data and prompt blocks |
| Context rendering | `services/context_render_service.py` | Player/NPC state, inventories, nearby context, relevant events |
| Provider | `services/llm_service.py` | One concurrency gate, request profiles, HTTP failures, reasoning/JSON handling, debug logging |
| Pipe | `services/pipe_service.py` | Bounded Windows writer queue and cancellable overlapped I/O |
| Disk/settings | `services/file_service.py`, `services/settings_store.py` | Atomic writes and shared transaction lock |
| Shared helpers | `services/utils.py` | ID parsing, history trimming, text and config helpers |
| UI payloads | `services/query_*.py`, `services/campaign_service.py` | History, profile, settings, campaign operations, save scanning behind fixed routes |

## Chat and profile lifecycle

1. Normalize the request once. Explicit serials take precedence over visible names.
   A missing serial lookup never borrows a same-name NPC's context; ambiguous
   name-only lookups return no match. Crowd members with duplicate names use `Name|ID`.
2. Load or save a deterministic profile under a short transaction. A direct chat
   returns that profile immediately and queues enhancement when needed.
3. Assemble a prompt with the current identity, voice, game context, and recent
   history. Reserve reply space using optional `ctx_size` in the model config
   (default 16384). Oversized latest messages return the existing error shape.
4. Call the provider outside save/state locks. Parse known speakers and registered
   game actions. Ordinary colons, refusals, quotes, and animal gestures remain speech.
5. Apply mission/judgment changes and append history to the latest saved profile.
   Crowd actions are emitted once with the acting NPC's identity. Add an explicit
   speaker header when a literal colon would confuse the DLL's first-colon parser.
6. Background enhancement merges voice/knowledge into the latest save, preserving
   renamed identity, relation, history, memories, and additional saved fields.
   Automatic and manual generation use the same revision-checked commit.
   Memory rollup saves only when its captured history still matches, processes one
   chunk, then queues remaining work behind other NPC jobs.

## Concurrency and persistence

- Campaign snapshots capture paths/config references and player time/location.
  Mutable campaign collections remain shared until a campaign switch replaces them.
  Work already queued keeps its original campaign paths.
- State, prompt cache, settings, history, mission, and file transactions share one
  reentrant lock. Separate small locks protect queue/progress bookkeeping. Inference
  runs outside transactions; no model call holds the shared save lock.
- Profile/memory work uses one daemon worker, a 32-job queue, and coalesced keys per
  campaign/NPC/task. Full or busy queues defer optional enhancement to a later turn.
- JSON/text writes use a temporary file in the destination directory and atomic
  replacement. Missing files receive defaults; unreadable files and failed writes
  raise errors. Campaign loading rebuilds the interaction index from current profiles.
- Culling advances a campaign revision, rejecting work started before the rewind.
  Mission checkpoints preserve same-day progress; relation deltas are timestamped.
  Future histories/rumors are removed, summaries cleared, mission rewards rewound,
  and world state rebuilt from retained observations. The lock prevents concurrent
  writes, but a crash midway through several file replacements is not crash-atomic.
- Pipe commands retain the DLL format. A 64-entry queue prevents unbounded writer
  threads. A cancelled write retains at most one pending buffer/handle set until
  Windows signals completion. Non-Windows calls return failure without creating a fake pipe file.

## Deliberate removals

Deleted duplicated identity/live-context implementations, unused mission-generation
and lore/render helper modules, dynamic runtime forwarding, keyword-driven intent
classification, phrase blacklists, and fallback paths that masked programming errors.
Helpers now have one owner; call sites import that owner instead of retaining old copies.
Only new games/campaigns are supported: no root-directory campaign migration, old log
import, alternate installation layout lookup, old profile field/summary aliases,
canonical-profile patching, or name-based adoption of serial-owned missions.
Reopening a campaign created by this version remains supported.

## Verification

Tests are divided by subsystem (`uv run pytest`: **226 passed**).
`tests/test_runtime_contract.py` exercises real services and temporary campaign
saves while stubbing the model/pipe dependencies. `tests/test_routes_smoke.py`
locks the DLL route payloads. See `README.md` for the commands. Structural audit
(`python tools/structural_audit.py --strict`) checks 600-line modules, 100-line
functions, and imports between routes, runtime, and services; ruff covers lint
and formatting.

All model requests share context budgeting at the provider boundary. Completion
requests use direct HTTP(S), response-size limits, and a socket shutdown deadline
that also interrupts trickled headers/bodies. OS hostname resolution remains outside
that socket deadline; use a local IP for the local server. Redirect/proxy discovery
is not implicit: configure the provider endpoint directly.

Windows/Wine pipe delivery and actual Kenshi/local-model behavior require deployment
checks (not covered by Linux tests):
- Exercise chat, whisper, yell, and ambient dialogue against the installed model in Kenshi.
- Confirm same-name NPC speech/actions, renames, mission transfers/rewards, and campaign switching in game.
- Verify Windows/Wine named-pipe delivery across game disconnects and restarts.

The DLL does not acknowledge action completion, so Python cannot guarantee
exactly-once in-game effects after a network failure. Culling cannot restore arbitrary
profile edits or previously regenerated voice fields; its checkpoints cover mission
progress and recorded relation changes, while summaries rebuild from retained history.
