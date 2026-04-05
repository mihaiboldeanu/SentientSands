# Sentient Sands — Kenshi AI Mod

A Flask-based LLM server that provides intelligent, dynamic NPC dialogue for the [Kenshi](https://lofigames.com/) game. It uses large language models to generate conversations, manage character profiles, handle missions, and create ambient world events.

## Features

- **Dynamic NPC Dialogue** — LLM-powered conversations with talk, whisper, and yell modes
- **Character Profiles** — Auto-generated personalities, backstories, and knowledge for every NPC encountered
- **Ambient Banter** — Radiant multi-speaker conversations between nearby NPCs
- **Mission System** — Data-driven mission generation, tracking, and reward handling
- **World State Tracking** — Persistent event history, world events, and narrative synthesis
- **Multi-Campaign Support** — Isolated state per campaign
- **Multiple LLM Providers** — OpenAI-compatible API, including local Player2 instances
- **Named Pipe Communication** — Direct integration with the Kenshi game DLL

## Architecture

Service-oriented architecture with dependency injection via `ServerRuntime`.

```
Game DLL → Named Pipe → Flask Routes → Services → LLM Provider
```

Key layers:

- **Routes** — Flask API endpoints (`routes/`)
- **Services** — Business logic, 50+ modules (`services/`)
- **Core** — Runtime context, initialization, background tasks (`core/`)
- **Data** — Static game data: geography, factions, canon characters, mission items (`data/`)
- **Config** — Model/provider configs, names, localization (`config/`)

## Requirements

- Python 3.11+
- Flask 3.0+
- A running LLM provider (Player2, OpenAI-compatible API, etc.)

## Installation

```bash
# Install dependencies
uv sync

# Or with pip
pip install flask requests
```

## Configuration

### LLM Providers

Edit `config/providers.json` to configure your LLM provider:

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

### Models

Edit `config/models.json` to define available models:

```json
{
  "player2-default": {
    "provider": "player2",
    "model": "local-model-name"
  }
}
```

### Settings

User settings are stored in `SentientSands_Config.ini` (managed by the game mod). Key settings include:

| Setting | Default | Description |
|---|---|---|
| `EnableAmbientConversations` | `True` | Enable ambient NPC banter |
| `RadiantDelay` | `240` | Seconds between ambient conversations |
| `SynthesisIntervalMinutes` | `15` | World event synthesis interval |
| `TalkRadius` | `100` | Range for talk interactions |
| `YellRadius` | `200` | Range for yell interactions |
| `EnableDebugLogs` | `True` | Enable verbose debug logging |
| `Language` | `English` | Dialogue language |

## Running

```bash
python kenshi_llm_server.py
```

Server starts on `127.0.0.1:5000` by default.

For test mode (no background threads, no port cleanup):

```bash
SENTIENT_SANDS_TEST_MODE=1 python kenshi_llm_server.py
```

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
├── services/                  # Business logic (50+ modules)
│   ├── llm_service.py         # LLM API calls, retry logic
│   ├── chat_service.py        # Main chat request handler
│   ├── ambient_service.py     # Ambient banter/radiant dialogue
│   ├── profile_*.py           # Character profile management
│   ├── mission_*.py           # Mission system
│   ├── lore_*.py              # Lore & geography
│   ├── prompt_*.py            # Prompt construction
│   └── ...                    # Utilities, queries, infrastructure
│
├── data/                      # Static game data
│   ├── geography.json
│   ├── canon_characters.json
│   ├── factions.json
│   └── mission_items.json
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
│       ├── world_events.txt
│       ├── world_state.json
│       └── logs/
│
├── templates/                 # Prompt templates
├── tools/                     # Audit utilities
└── tests/                     # Test suite (111 passing tests)
```

## Development

### Running Tests

```bash
python -m pytest tests/ -v
```

111 tests pass, 5 skipped (bootstrap and route smoke tests require a running server).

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

## License

GPL-3.0 — see [LICENSE](LICENSE) for details.
