import http.client
import json
import logging
import os
import re
import socket
import threading
import time
from urllib.parse import urlsplit

import requests

from config import (
    DEFAULT_SETTINGS,
    LLM_MAX_CONCURRENCY,
    LLM_REQUEST_PROFILE_DEFAULTS,
    LLM_REQUEST_PROFILES,
)
from services.utils import _strip_reasoning_markup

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


def robust_json_parse(text):
    """Decode the first JSON object, accepting prose/code fences around it."""
    if not text:
        return None
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start() :])
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue
    raise ValueError("Model response contains no valid JSON object")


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
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    message = choices[0].get("message") or {}
    content = message.get("content") if isinstance(message, dict) else None
    if not content:
        content = choices[0].get("text")
    return content if isinstance(content, str) and content.strip() else None


def _parse_success_response(body, current_model_key, debug_logger=None):
    data = json.loads(body)
    content = _extract_choice_content(data)
    if content is None:
        logging.warning("Provider returned no usable dialogue content")
        return None
    cleaned = _strip_reasoning_markup(content, current_model_key)
    if not cleaned:
        # Everything was reasoning markup — treat as failure so callers use
        # their fallback lines instead of showing "..." as dialogue.
        logging.warning(
            "LLM response was reasoning-only after stripping (model=%s)", current_model_key
        )
        return None
    return cleaned


def _post_completion(url, headers, payload, timeout):
    """Bound connection, headers and body reads with one deadline, including trickled bytes."""
    target = urlsplit(url)
    if target.scheme not in {"http", "https"} or not target.hostname:
        raise ValueError("Provider URL must use HTTP or HTTPS")
    deadline = time.monotonic() + sum(timeout)
    connection_type = (
        http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_type(target.hostname, target.port, timeout=timeout[0])
    response = timer = None
    try:
        connection.connect()
        transport = connection.sock

        def expire():
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(max(0, deadline - time.monotonic()), expire)
        timer.daemon = True
        timer.start()

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError("Model request deadline exceeded")
            transport.settimeout(min(timeout[1], seconds))

        remaining()
        path = target.path or "/"
        if target.query:
            path += "?" + target.query
        connection.request("POST", path, json.dumps(payload).encode("utf-8"), headers)
        remaining()
        response = connection.getresponse()
        body = bytearray()
        while not response.isclosed():
            remaining()
            chunk = response.read1(65536)
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > 4 * 1024 * 1024:
                raise ValueError("Provider response exceeds 4 MiB")
        return response.status, bytes(body)
    finally:
        if timer is not None:
            timer.cancel()
        if response is not None:
            response.close()
        connection.close()


class LLMService:
    def __init__(self, debug_logger=None, max_concurrency=None):
        self.debug_logger = debug_logger
        self.player2_session_key = None
        limit = max_concurrency if max_concurrency is not None else LLM_MAX_CONCURRENCY
        self._llm_semaphore = threading.Semaphore(max(1, int(limit)))

    def _execute_llm_attempts(
        self,
        provider_name,
        request_type,
        model_entry,
        target,
        headers,
        payload,
        current_model_key,
        attempts=1,
        timeout=None,
    ):
        for attempt in range(attempts):
            started = time.monotonic()
            try:
                status, body = _post_completion(target["url"], headers, payload, timeout)
                if status == 200:
                    result = _parse_success_response(body, current_model_key, self.debug_logger)
                    if result:
                        logging.info(
                            "LLM %s completed in %.1fs", request_type, time.monotonic() - started
                        )
                        return result
                elif status == 401 and provider_name == "player2":
                    self.player2_session_key = None  # Background health loop renews the session.
                    return None
                elif status not in (429, 500, 502, 503, 504):
                    logging.error("LLM %s: HTTP %s: %s", request_type, status, body[:200])
                    return None
            except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError):
                logging.exception("LLM %s attempt %d failed", request_type, attempt + 1)
        return None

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
        from services.prompt_policy import fit_messages

        messages = fit_messages(
            messages,
            model_entry.get("ctx_size", 16384),
            request_profile["max_tokens"],
            preserve_latest=request_type in {"npc_chat", "npc_ambient"},
        )
        headers = _build_request_headers(provider_name, target["config"], self.player2_session_key)
        payload = _build_request_payload(model_entry["model"], messages, request_profile)

        queue_wait = request_profile.get("queue_wait", LLM_REQUEST_PROFILE_DEFAULTS["queue_wait"])
        if not self._llm_semaphore.acquire(timeout=queue_wait):
            logging.warning(
                "LLM queue full (%ss wait exceeded) for request_type=%s — rejecting fast.",
                queue_wait,
                request_type,
            )
            return None

        attempts = request_profile.get("attempts", LLM_REQUEST_PROFILE_DEFAULTS["attempts"])
        timeout = tuple(request_profile.get("timeout", LLM_REQUEST_PROFILE_DEFAULTS["timeout"]))
        try:
            return self._execute_llm_attempts(
                provider_name,
                request_type,
                model_entry,
                target,
                headers,
                payload,
                current_model_key,
                attempts=attempts,
                timeout=timeout,
            )
        finally:
            self._llm_semaphore.release()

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


def debug_logs_enabled(load_settings_fn=None, settings=None):
    default_enabled = bool(DEFAULT_SETTINGS.get("enable_debug_logs", True))
    if isinstance(settings, dict):
        return bool(settings.get("enable_debug_logs", default_enabled))
    if callable(load_settings_fn):
        try:
            loaded = load_settings_fn()
        except Exception:
            return default_enabled
        if isinstance(loaded, dict):
            return bool(loaded.get("enable_debug_logs", default_enabled))
    return default_enabled


def write_llm_debug_log(
    debug_log,
    primary_npc,
    mode,
    rich_prompt,
    player_message,
    messages=None,
    content=None,
    failed=False,
    content_label="RAW LLM RESPONSE",
    player_message_label="USER MESSAGE",
    request_id=None,
    enabled=True,
):
    if not enabled:
        return
    try:
        parent = os.path.dirname(debug_log)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(debug_log, "a", encoding="utf-8") as handle:
            if content is None:
                handle.write(f"\n{'=' * 50}\n")
                handle.write(f"TIMESTAMP: {time.ctime()}\n")
                if request_id:
                    handle.write(f"REQUEST ID: {request_id}\n")
                handle.write(f"REQUEST FOR: {primary_npc} (Mode: {mode})\n")
                if messages:
                    handle.write("LLM INPUT:\n")
                    for index, message in enumerate(messages, start=1):
                        if not isinstance(message, dict):
                            continue
                        role = str(message.get("role", "unknown")).upper()
                        content_text = str(message.get("content", ""))
                        handle.write(f"- MESSAGE {index} [{role}]\n")
                        handle.write(f"{content_text}\n")
                else:
                    handle.write(f"PROMPT:\n{rich_prompt}\n")
                    handle.write(f"{player_message_label}: {player_message}\n")
                handle.write(f"{'-' * 30}\n")
            elif failed:
                handle.write("LLM RESPONSE FAILED (None)\n")
                handle.write(f"{'=' * 50}\n")
            else:
                handle.write(f"{content_label}:\n{content}\n")
                handle.write(f"{'=' * 50}\n")
    except Exception:
        logging.exception("Failed to write debug log file")
