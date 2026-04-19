import json
import logging
import re
import time
import traceback

import requests

from config import LLM_REQUEST_PROFILES

PLAYER2_GAME_ID = "019c93fc-7a93-7ac4-8c6e-df0fd09bec01"

DEFAULT_LLM_REQUEST_PROFILE = "npc_chat"


def resolve_llm_request_profile(request_type=None, **overrides):
    profile = dict(
        LLM_REQUEST_PROFILES.get(
            request_type or DEFAULT_LLM_REQUEST_PROFILE,
            LLM_REQUEST_PROFILES[DEFAULT_LLM_REQUEST_PROFILE],
        )
    )
    for key, value in overrides.items():
        if value is not None:
            profile[key] = value
    return profile


def sanitize_llm_text(text):
    if not text:
        return ""

    replacements = {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)

    text = text.replace("\r\n", "\n")
    text = text.replace("\\n", "\n")
    text = text.replace("\\r", "")
    return text


def robust_json_parse(text):
    """Attempt to parse JSON while handling common LLM formatting errors."""
    if not text:
        return None

    text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        return None

    json_str = text[start : end + 1]
    json_str = re.sub(r",\s*([}\]])", r"\1", json_str)
    json_str = re.sub(r"//.*?\n", "\n", json_str)
    json_str = re.sub(r"/\*.*?\*/", "", json_str, flags=re.DOTALL)

    try:
        return json.loads(json_str)
    except Exception as first_error:
        try:
            sanitized = re.sub(r'(?<=[a-zA-Z0-9])"(?=[a-zA-Z0-9\s])', "'", json_str)
            return json.loads(sanitized)
        except Exception:
            logging.error(f"ROBUST_JSON_PARSE: Final failure on string: {json_str[:200]}...")
            raise first_error from None


def _resolve_model_target(current_model_key, models_config, providers_config):
    model_entry = models_config.get(current_model_key)
    if not model_entry:
        logging.error("Model Error: %s not configured.", current_model_key)
        return None, None, None
    provider_name = model_entry.get("provider")
    provider_config = providers_config.get(provider_name)
    if not provider_config:
        logging.error("Provider Error: %s not configured.", provider_name)
        return model_entry, None, None
    base_url = provider_config.get("base_url", "").rstrip("/")
    return (
        model_entry,
        provider_name,
        {"config": provider_config, "url": f"{base_url}/chat/completions"},
    )


def _resolve_provider_api_key(provider_name, provider_config, player2_session_key):
    if provider_name == "player2" and player2_session_key:
        return player2_session_key
    return provider_config.get("api_key")


def _build_request_headers(provider_name, provider_config, player2_session_key):
    headers = {
        "Authorization": f"Bearer {
            _resolve_provider_api_key(provider_name, provider_config, player2_session_key)
        }",
        "Content-Type": "application/json",
    }
    base_url = provider_config.get("base_url", "").rstrip("/")
    if "openrouter.ai" in base_url:
        headers["X-Title"] = "Sentient Sands Mod"
        headers["HTTP-Referer"] = "https://github.com/harvicusdev-glitch/SentientSands"
    if provider_name == "player2":
        headers["player2-game-key"] = PLAYER2_GAME_ID
    return headers


def _build_request_payload(model_name, messages, request_profile):
    payload = {
        "model": model_name,
        "messages": messages,
        "max_tokens": request_profile["max_tokens"],
        "temperature": request_profile["temperature"],
        "top_p": request_profile["top_p"],
    }
    for key in ("top_k", "enable_thinking"):
        if request_profile.get(key) is not None:
            payload[key] = request_profile[key]
    return payload


def _extract_choice_content(data):
    choices = data.get("choices", [])
    if not choices:
        logging.warning("API Success but empty choices: %s", data)
        return None
    msg_obj = choices[0].get("message", {})
    return msg_obj.get("content") or msg_obj.get("reasoning_content") or choices[0].get("text")


def _strip_reasoning_markup(content, current_model_key):
    if not content:
        return ""
    for tag in ("thought", "think"):
        if f"</{tag}>" in content:
            content = content.split(f"</{tag}>")[-1]
        content = re.sub(rf"<{tag}>.*?</{tag}>", "", content, flags=re.DOTALL | re.IGNORECASE)
        content = re.sub(rf"<{tag}>.*", "", content, flags=re.DOTALL | re.IGNORECASE)
        content = re.sub(rf"</{tag}>", "", content, flags=re.IGNORECASE)
    if "\n\n" in content and (
        "thought" in current_model_key.lower() or content.strip().lower().startswith("thought:")
    ):
        parts = content.split("\n\n")
        if "thought" in parts[0].lower() or "reasoning" in parts[0].lower():
            content = "\n\n".join(parts[1:])
    return content.strip()


def _parse_success_response(response, current_model_key, debug_logger=None):
    if not response.text.strip():
        logging.error("Provider returned 200 OK but the response body is EMPTY.")
        raise Exception("Empty response from provider (possible content filter or token limit?)")
    try:
        data = response.json()
    except json.JSONDecodeError as exc:
        logging.error("JSON Error: Provider returned non-JSON content despite 200 OK status.")
        logging.error("RESPONSE PREVIEW (200 OK): %s", response.text[:500])
        raise Exception(f"Invalid JSON response from provider: {str(exc)}") from exc

    content = _extract_choice_content(data)
    if content is None:
        logging.warning(
            "API Success but no content found in message. Message body: %s",
            data.get("choices", [{}])[0].get("message", {}),
        )
        if debug_logger:
            debug_logger.warning("EMPTY RESPONSE DETAIL: %s", data)
        return "... (Empty Response)"
    if debug_logger:
        debug_logger.debug("RAW LLM response received (Length: %s)", len(content))
    cleaned = _strip_reasoning_markup(content, current_model_key)
    return "..." if not cleaned else sanitize_llm_text(cleaned)


def _log_attempt_failure(attempt, elapsed, error_text):
    logging.error("Attempt %s failed after %.1fs: %s", attempt, elapsed, error_text)


class LLMService:
    def __init__(self, debug_logger=None):
        self.debug_logger = debug_logger
        self.player2_session_key = None

    def call_llm(
        self,
        messages,
        current_model_key,
        models_config,
        providers_config,
        *,
        request_type="npc_chat",
        max_tokens=None,
        temperature=None,
        top_p=None,
        top_k=None,
        enable_thinking=None,
    ):
        model_entry, provider_name, target = _resolve_model_target(
            current_model_key, models_config, providers_config
        )
        if not model_entry or not target:
            return None

        request_profile = resolve_llm_request_profile(
            request_type,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            enable_thinking=enable_thinking,
        )
        headers = _build_request_headers(provider_name, target["config"], self.player2_session_key)
        payload = _build_request_payload(model_entry["model"], messages, request_profile)

        last_error = None
        for attempt in range(3):
            try:
                logging.info(
                    "LLM [%s] request_type=%s model=%s attempt=%d url=%s messages=%d payload_keys=%s",
                    provider_name,
                    request_type,
                    model_entry.get("model", "?"),
                    attempt + 1,
                    target["url"],
                    len(payload.get("messages", [])),
                    list(payload.keys()),
                )
                for i, msg in enumerate(payload.get("messages", [])):
                    role = msg.get("role", "?")
                    content = str(msg.get("content", ""))
                    logging.info(
                        "LLM [%s] msg[%d] role=%s content_len=%d preview=%s",
                        provider_name,
                        i,
                        role,
                        len(content),
                        content[:300].replace("\n", " ") if len(content) > 300 else content,
                    )
                start_time = time.time()
                response = requests.post(target["url"], headers=headers, json=payload, timeout=120)
                elapsed = time.time() - start_time

                if response.status_code == 200:
                    logging.info("API Success in %.1fs (Attempt %s)", elapsed, attempt + 1)
                    result = _parse_success_response(
                        response, current_model_key, debug_logger=self.debug_logger
                    )
                    logging.info(
                        "LLM [%s] response text_len=%d preview=%s",
                        provider_name,
                        len(result) if result else 0,
                        (result or "")[:500].replace("\n", " "),
                    )
                    return result

                if response.status_code == 401 and provider_name == "player2":
                    last_error = "API ERROR 401: Unauthorized - attempting local token refresh"
                    logging.warning("Player2 token expired/invalid (401). Attempting re-auth...")
                    if self.refresh_player2_session(log_success=True):
                        headers["Authorization"] = f"Bearer {self.player2_session_key}"
                    _log_attempt_failure(attempt + 1, elapsed, last_error)
                    if attempt < 2:
                        time.sleep(1)
                    continue

                last_error = f"API ERROR {response.status_code}: {response.text[:200]}"
                _log_attempt_failure(attempt + 1, elapsed, last_error)
                if attempt < 2:
                    time.sleep(1)

            except Exception as exc:
                last_error = str(exc)
                logging.error("Attempt %s Exception: %s", attempt + 1, exc)
                if self.debug_logger:
                    self.debug_logger.error(
                        "LLM EXCEPTION STACK (Attempt %s):\n%s",
                        attempt + 1,
                        traceback.format_exc(),
                    )
                if attempt < 2:
                    time.sleep(1)

        logging.warning(
            "LLM [%s] ALL %d ATTEMPTS FAILED for request_type=%s, last_error=%s",
            provider_name,
            3,
            request_type,
            last_error or "unknown",
        )
        return None

    def refresh_player2_session(self, log_success=False):
        try:
            auth_url = f"http://localhost:4315/v1/login/web/{PLAYER2_GAME_ID}"
            response = requests.post(auth_url, timeout=5)
            if response.status_code == 200:
                new_key = response.json().get("p2Key")
                if new_key:
                    self.player2_session_key = new_key
                    if log_success:
                        logging.info("Successfully refreshed Player2 token locally.")
                    return True
        except Exception as exc:
            logging.error(f"Failed to refresh Player2 token: {exc}")
        return False

    def ensure_player2_session(self):
        return self.player2_session_key or self.refresh_player2_session()

    def ping_player2_health(self, providers_config):
        provider_config = providers_config.get("player2")
        if not provider_config:
            return

        base_url = provider_config.get("base_url", "").rstrip("/")
        try:
            headers = {
                "player2-game-key": PLAYER2_GAME_ID,
                "Authorization": f"Bearer {self.player2_session_key}"
                if self.player2_session_key
                else "",
            }
            response = requests.get(f"{base_url}/health", headers=headers, timeout=5)
            if response.status_code == 200:
                logging.debug("HEALTH: Player2 server is UP")
            else:
                logging.warning(f"HEALTH: Player2 server returned status {response.status_code}")
        except Exception as exc:
            logging.error(f"HEALTH: Player2 server is DOWN or unreachable: {exc}")
