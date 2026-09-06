# Sentient Sands — Kenshi AI Mod

> **Fan project** — This is not the original mod. I'm a fan who wanted to expand on the great work done in the [original Steam Workshop mod](https://steamcommunity.com/sharedfiles/filedetails/?id=3675880187). I'm not the author, I don't claim to be, and I'm just doing this for fun. All credit goes to the original creator.

A Flask-based LLM server that provides intelligent, dynamic NPC dialogue for [Kenshi](https://lofigames.com/). Every NPC you encounter gets a unique personality, backstory, knowledge of the world, and the ability to hold meaningful conversations — powered by large language models.

## Features

- **Dynamic NPC Dialogue** — LLM-powered conversations with talk, whisper, and yell modes
- **Auto-Generated Profiles** — Every NPC gets a unique personality, backstory, speech quirks, and faction knowledge
- **LLM-Enhanced Profiles** — Seed profiles are upgraded with rich, lore-accurate personalities
- **Race & Gender-Aware Names** — Unique name pools per race (Greenlander, Scorchlander, Shek, Hive, Skeleton)
- **Canon Character Support** — Named characters retain their canon identities
- **Ambient Banter** — Radiant conversations between nearby NPCs
- **Mission System** — Data-driven mission generation and reward handling
- **World State Tracking** — Persistent event history, character lifecycles, and narrative synthesis
- **Multi-Campaign Support** — Isolated state per campaign
- **llama.cpp Integration** — Run local models with OpenAI-compatible API

## Installation

### 1. Install the Steam Workshop Mod

Subscribe to and install [Sentient Sands on Steam Workshop](https://steamcommunity.com/sharedfiles/filedetails/?id=3675880187). Follow the workshop page instructions for initial setup and configuration.

### 2. Replace Scripts with This Version

To use this updated version:

1. Find your Workshop mod folder (typically `Steam\steamapps\workshop\content\233860\<workshop_id>\`)
2. Replace **all files** in the mod's `server/scripts/` folder with the contents of this repo
3. Start a **new Kenshi game and new mod campaign**. Previous campaign formats are not migrated.
   Campaigns created with this version can be saved, reopened, and switched normally.

### 3. Configure Providers and Models

Follow the [Steam Workshop page](https://steamcommunity.com/sharedfiles/filedetails/?id=3675880187) instructions for configuring your LLM provider and models in `config/providers.json` and `config/models.json`.

### 4. Run the Game

Launch Kenshi through **re_Kenshi** and start the mod. The server will start automatically and connect to the game.

## LLM Providers

### llama.cpp

Run llama.cpp's server with an OpenAI-compatible endpoint:

```bash
./llama-server -m your-model.gguf --host 127.0.0.1 --port 11435 --ctx-size 16384
```

Then configure `config/providers.json`:

```json
{
  "llamacpp": {
    "api_key": "none",
    "base_url": "http://127.0.0.1:11435/v1"
  }
}
```

And `config/models.json`:

```json
{
  "kenshi-qwen": {
    "provider": "llamacpp",
    "model": "Qwen3.5-9B-UD-Q6_K_XL.gguf",
    "ctx_size": 16384
  },
  "kenshi-gemma": {
    "provider": "llamacpp",
    "model": "gemma-4-E4B-it-Q8_K_XL.gguf",
    "ctx_size": 16384
  }
}
```

Set `ctx_size` to the context size used by your model server. Python reserves room
for the reply and keeps the newest player turn when trimming prompt history.
Profiles start with deterministic personalities; optional LLM enhancement runs in
a bounded background queue and preserves the latest saved identity and history.

## License

GPL-3.0 — see [LICENSE](LICENSE) for details.

---

## Development

<details>
<summary>Click to expand developer information</summary>

### Install Dependencies

```bash
# Using uv (recommended)
uv sync

# Or with pip
pip install flask requests
```

### Running Tests

```bash
mkdir -p .test-tmp
TMPDIR="$PWD/.test-tmp" SENTIENT_SANDS_TEST_MODE=1 PYTHONDONTWRITEBYTECODE=1 \
  python -B -m pytest -p no:cacheprovider --basetemp .test-tmp/pytest
```

212 tests pass in the restricted Linux checkout; three loopback socket tests skip
when sockets are blocked. Those three also pass when run with socket permission,
covering normal HTTP responses and deadlines for trickled headers/bodies. Model
responses are otherwise stubbed; Kenshi and Windows/Wine pipe delivery remain
deployment checks. See [PROJECT_MAP.md](PROJECT_MAP.md).

### Linting

```bash
uv run ruff check --no-cache services core tests tools config.py kenshi_llm_server.py
uv run ruff format --no-cache --check services core tests tools config.py kenshi_llm_server.py
```

### Structural Audit

```bash
python -B tools/structural_audit.py --strict
```

Enforces file size (600 LOC) and function size (100 LOC) limits.

### Architecture

```
Game DLL → HTTP → Flask routes → Services → LLM provider
Game DLL ← Named pipe ← Python notifications/configuration
```

Routes and C++ stay fixed. `ServerRuntime` owns dependencies and campaign state;
services own dialogue, identity, missions, and persistence. See [PROJECT_MAP.md](PROJECT_MAP.md) for a detailed module index and data flow documentation.

</details>
