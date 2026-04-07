# Sentient Sands — Kenshi AI Mod

A Flask-based LLM server that provides intelligent, dynamic NPC dialogue for [Kenshi](https://lofigames.com/). Every NPC you encounter gets a unique personality, backstory, knowledge of the world, and the ability to hold meaningful conversations — powered by large language models.

## Features

- **Dynamic NPC Dialogue** — LLM-powered conversations with talk, whisper, and yell modes
- **Auto-Generated Profiles** — Every NPC gets a deterministic personality, backstory, speech quirks, and faction knowledge from structured Kenshi lore
- **LLM-Enhanced Profiles** — Seed profiles are upgraded with rich, lore-accurate personalities via LLM generation
- **Race & Gender-Aware Names** — Unique name pools per race (Greenlander, Scorchlander, Shek, Hive, Skeleton) and gender
- **Canon Character Support** — Named characters like Holy Lord Phoenix or Esata retain their canon identities
- **Ambient Banter** — Radiant multi-speaker conversations between nearby NPCs
- **Mission System** — Data-driven mission generation, tracking, and reward handling
- **World State Tracking** — Persistent character lifecycle tracking (dead, imprisoned, enslaved), faction leaders, event history, and narrative synthesis
- **Multi-Campaign Support** — Isolated state per campaign
- **Multiple LLM Providers** — OpenAI-compatible API, OpenRouter, local Player2 instances
- **Named Pipe Communication** — Direct integration with the Kenshi game DLL via Wine

## Installation

### Step 1 — Install the Steam Workshop Mod

Subscribe to and install [Sentient Sands on Steam Workshop](https://steamcommunity.com/sharedfiles/filedetails/?id=3675880187). Follow the workshop page instructions for initial setup and configuration.

### Step 2 — Replace Scripts with This Version

To use this updated version, replace the script files in your Workshop mod installation with the files from this repository:

1. Find your Workshop mod folder (typically `Steam\steamapps\workshop\content\233860\<workshop_id>\`)
2. Replace **all files** in the mod's `scripts/` folder with the contents of this repo
3. The mod path in Kenshi should point to this mod's folder

### Step 3 — Install Python Dependencies

```bash
# Using uv (recommended)
uv sync

# Or with pip
pip install flask requests
```

### Step 4 — Configure LLM Provider

Edit the config files in the mod's `config/` folder:

**`config/providers.json`** — your LLM provider:
```json
{
  "player2": {
    "base_url": "http://localhost:4315/v1",
    "api_key": ""
  },
  "openai": {
    "base_url": "https://api.openai.com/v1",
    "api_key": "sk-..."
  }
}
```

**`config/models.json`** — available models:
```json
{
  "player2-default": {
    "provider": "player2",
    "model": "local-model-name"
  }
}
```

### Step 5 — Run the Server

```bash
python kenshi_llm_server.py
```

Server starts on `127.0.0.1:5000` by default. Launch Kenshi and the mod will connect automatically.

For test mode (no background threads, no port cleanup):
```bash
SENTIENT_SANDS_TEST_MODE=1 python kenshi_llm_server.py
```

## How NPC Profiles Work

When you first encounter an NPC, a **deterministic seed profile** is created using:

- **Personality** — picked from 30 templates based on the NPC's name, race, faction, and job
- **Backstory** — picked from 32 templates with race/faction context
- **Speech Quirks** — picked from 30 verbal habit descriptions
- **Knowledge** — faction rules, common knowledge, hidden lore, and regional info from structured Kenshi lore JSON

The same NPC always gets the same seed profile. If LLM generation is enabled, the seed is then enhanced into a rich, lore-accurate profile. Animals, player squad members, and canon characters skip generation entirely.

## Configuration

Settings are managed through `SentientSands_Config.ini` (handled by the game mod):

| Setting | Default | Description |
|---|---|---|
| `EnableAmbientConversations` | `True` | Enable ambient NPC banter |
| `RadiantDelay` | `240` | Seconds between ambient conversations |
| `SynthesisIntervalMinutes` | `15` | World event synthesis interval |
| `TalkRadius` | `100` | Range for talk interactions |
| `YellRadius` | `200` | Range for yell interactions |
| `EnableDebugLogs` | `True` | Enable verbose debug logging |
| `Language` | `English` | Dialogue language |

## API Endpoints

### Chat
| Endpoint | Method | Purpose |
|---|---|---|
| `/chat` | POST | Main NPC dialogue |
| `/ambient` | POST | Ambient banter generation |
| `/ping` | GET/POST | Health check |
| `/test_llm` | GET/POST | Test LLM connection |

### Identity & Profiles
| Endpoint | Method | Purpose |
|---|---|---|
| `/log` | POST | Log dialogue to history |
| `/get_unique_identity` | POST | Generate unique NPC name |
| `/get_batch_identities` | POST | Generate batch NPC identities |
| `/rename` | POST | Rename character profile |
| `/regenerate_profile` | POST | Force profile regeneration |

### Data & Campaigns
| Endpoint | Method | Purpose |
|---|---|---|
| `/context` | GET/POST | Get/update live context |
| `/events` | GET/POST | Read/write event content |
| `/events/content` | POST | Replace world events |
| `/settings` | GET/POST | Get/update settings |
| `/campaigns/list` | GET | List campaigns |
| `/campaigns/create` | POST | Create campaign |
| `/campaigns/switch` | POST | Switch active campaign |
| `/campaigns/cull` | POST | Cull history/log size |
| `/models` | GET | List model/provider config |
| `/favorite` | POST | Save favorite selections |
| `/player_profile` | GET/POST | Get/update player profile |

### Missions & Characters
| Endpoint | Method | Purpose |
|---|---|---|
| `/missions` | GET | List active missions |
| `/missions/create` | POST | Create new mission |
| `/missions/cancel` | POST | Cancel mission |
| `/characters` | GET/POST | List/manage characters |
| `/history` | POST | Get event history |
| `/synthesize` | POST | Trigger narrative synthesis |

### Debug
| Endpoint | Method | Purpose |
|---|---|---|
| `/test_connection` | POST | Provider connectivity test |
| `/reset` | POST | Reset runtime state |
| `/debugger` | GET | Browser debugger page |
| `/api/command` | POST | Debug command bridge |
| `/api/logs/<path>` | GET | Read log files |

## Project Structure

```
SentientSands/
├── kenshi_llm_server.py      # Main entry point & Flask app factory
├── config.py                  # Configuration, constants, defaults
├── pyproject.toml             # Project dependencies & tool config
│
├── core/                      # Infrastructure & runtime
│   ├── runtime_context.py     # ServerRuntime, central state manager
│   ├── initialization.py      # Server bootstrap & campaign setup
│   └── background_tasks.py    # Background threads (synthesis, health)
│
├── routes/                    # Flask API endpoints
│   ├── chat_routes.py         # /chat, /ambient, /ping, /test_llm
│   ├── identity_routes.py     # /log, /get_unique_identity, /rename
│   └── data_routes.py         # Campaigns, settings, missions, profiles
│
├── services/                  # Business logic (45 modules)
│   ├── llm_service.py         # LLM API calls, retry logic
│   ├── chat_service.py        # Main chat request handler
│   ├── ambient_service.py     # Ambient banter/radiant dialogue
│   ├── profile_*.py           # Character profile management
│   ├── mission_*.py           # Mission system
│   ├── lore_*.py              # Lore & geography (JSON-based)
│   ├── prompt_*.py            # Prompt construction
│   └── ...                    # Utilities, queries, infrastructure
│
├── data/                      # Static game data (JSON)
│   ├── world_lore.json        # Faction knowledge, history, regions
│   ├── story_hooks.json       # Personalities, backstories, speech quirks
│   ├── names.json             # Race/gender-based name pools
│   ├── geography.json         # Locations, regions, connections
│   ├── canon_characters.json  # Pre-written canon character profiles
│   ├── factions.json          # Faction metadata
│   └── mission_items.json     # Mission item catalog
│
├── config/                    # Model & provider configs
│   ├── models.json
│   ├── providers.json
│   ├── names.json
│   ├── generic_names.json
│   └── localization.json
│
├── campaigns/                 # Per-campaign data (created at runtime)
│   └── [CampaignName]/
│       ├── characters/        # Character profiles
│       ├── missions/          # Active missions
│       ├── event_history.json
│       ├── world_state.json
│       └── logs/
│
├── tools/                     # Audit utilities
└── tests/                     # Test suite (115 passing tests)
```

## Development

### Running Tests

```bash
python -m pytest tests/ -v
```

115 tests pass, 0 skipped.

### Linting

```bash
uv run ruff check .
uv run ruff format .
```

### Structural Audit

```bash
python tools/structural_audit.py
```

Enforces file size (600 LOC) and function size (100 LOC) limits.

## Architecture

```
Game DLL → Named Pipe → Flask Routes → Services → LLM Provider
```

Service-oriented architecture with dependency injection via `ServerRuntime`. See [PROJECT_MAP.md](PROJECT_MAP.md) for a detailed module index and data flow documentation.

## License

GPL-3.0 — see [LICENSE](LICENSE) for details.
