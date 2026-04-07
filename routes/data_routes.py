import logging
import os

from flask import jsonify, render_template, request, send_from_directory

from services.campaign_service import (
    create_campaign,
    cull_campaign,
    list_campaigns_payload,
    reset_server_state,
    switch_campaign,
)
from services.query_history import (
    event_content_payload,
    get_context_payload,
    get_history_payload,
    list_events_payload,
    manual_synthesize,
    update_context_state,
)
from services.query_profiles import (
    get_player_profile_payload,
    list_characters_payload,
    regenerate_profile,
    save_player_profile,
    toggle_favorite_payload,
)
from services.query_settings import (
    apply_settings_update,
    build_settings_payload,
    get_models_payload,
)


def test_connection_payload(server):
    logging.info("Testing LLM connection...")
    test_prompt = [
        {
            "role": "user",
            "content": "You are a Kenshi NPC. Say 'Connection Successful!' in a very short way.",
        }
    ]
    try:
        response = server.call_llm(test_prompt, request_type="test_connection")
        if response:
            logging.info("Test Successful: %s", response)
            return f"NOTIFY: Connection Successful! AI says: {response}", 200
        return "NOTIFY: ERROR: No response from AI. Check your API key and Provider settings.", 200
    except Exception as exc:
        logging.error("Test Failed: %s", exc)
        return f"NOTIFY: ERROR: {str(exc)}", 200


def handle_web_command(server, data):
    cmd = data.get("command")
    if not cmd:
        return {"status": "error", "message": "Missing command"}, 400

    if cmd == "MANUAL_SYNTHESIZE":
        server.generate_global_narrative_thread()
        return {"status": "ok", "message": "Synthesis triggered"}, 200
    if cmd == "RESCAN_SAVES":
        server.update_world_index()
        return {"status": "ok", "message": "Save index updated"}, 200
    if cmd == "RESET_SERVER":
        server.LIVE_CONTEXTS.clear()
        server.LAST_STATE_LOG.clear()
        server.EVENT_THROTTLE.clear()
        return {"status": "ok", "message": "Server state reset"}, 200

    server.send_to_pipe(cmd)
    logging.info("WEB_CMD: Relayed command: %s", cmd)
    return {"status": "ok"}, 200


def list_missions_payload(server, data=None):
    status = data.get("status") if isinstance(data, dict) else None
    missions = server.list_missions(status=status)
    return {"status": "ok", "missions": missions, "count": len(missions)}, 200


def create_mission_payload(server, data):
    payload = data or {}
    giver_name = payload.get("giver_name") or payload.get("giver")
    giver_profile = payload.get("giver_profile") or {}
    kwargs = {
        key: value
        for key, value in payload.items()
        if key not in {"giver_name", "giver", "giver_profile"}
    }

    if not giver_name:
        return {"status": "error", "message": "Missing giver_name"}, 400

    try:
        mission = server.create_mission(giver_name, giver_profile, **kwargs)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}, 400
    except Exception as exc:
        return {"status": "error", "message": str(exc)}, 500

    return {"status": "ok", "mission": mission}, 200


def cancel_mission_payload(server, data):
    payload = data or {}
    mission_id = payload.get("mission_id") or payload.get("id")
    reason = payload.get("reason", "cancelled")

    if not mission_id:
        return {"status": "error", "message": "Missing mission_id"}, 400

    mission = server.cancel_mission(mission_id, reason=reason)
    if not mission:
        return {"status": "error", "message": "Mission not found"}, 404
    return {"status": "ok", "mission": mission}, 200


def register_data_routes(app, server):
    @app.route("/synthesize", methods=["POST"])
    def manual_synthesize_route():
        payload, status = manual_synthesize(server)
        return jsonify(payload), status

    @app.route("/events", methods=["GET", "POST"])
    def list_events():
        logging.info(f"ROUTE: /events [{request.method}]")
        payload, status = list_events_payload(server)
        return jsonify(payload), status

    @app.route("/events/content", methods=["POST"])
    def events_content():
        data = request.json or {}
        payload, status = event_content_payload(server, data.get("day", ""))
        return jsonify(payload), status

    @app.route("/context", methods=["POST"])
    def update_context():
        payload, status = update_context_state(server, request.json)
        return jsonify(payload), status

    @app.route("/context", methods=["GET"])
    def get_context():
        payload, status = get_context_payload(server)
        return jsonify(payload), status

    @app.route("/settings", methods=["GET", "POST"])
    def settings_endpoint():
        if request.method == "POST" and request.content_length:
            logging.info(f"ROUTE: /settings [{request.method}]")
        else:
            logging.debug(f"ROUTE: /settings [{request.method}]")

        server.load_configs()

        data = None
        if request.method == "POST":
            try:
                data = request.get_json(silent=True)
            except Exception:
                data = None

        if not data:
            payload, status = build_settings_payload(server)
            return jsonify(payload), status

        payload, status = apply_settings_update(server, data)
        return jsonify(payload), status

    @app.route("/campaigns/list", methods=["GET"])
    def list_campaigns_route():
        logging.info("ROUTE: /campaigns/list [GET]")
        payload, status = list_campaigns_payload(server)
        return jsonify(payload), status

    @app.route("/campaigns/create", methods=["POST"])
    def create_campaign_route():
        logging.info("ROUTE: /campaigns/create [POST]")
        payload, status = create_campaign(server, request.json)
        return jsonify(payload), status

    @app.route("/campaigns/switch", methods=["POST"])
    def switch_campaign_route():
        logging.info("ROUTE: /campaigns/switch [POST]")
        payload, status = switch_campaign(server, request.json)
        return jsonify(payload), status

    @app.route("/campaigns/cull", methods=["POST"])
    def cull_campaign_route():
        logging.info("ROUTE: /campaigns/cull [POST]")
        payload, status = cull_campaign(server)
        return jsonify(payload), status

    @app.route("/regenerate_profile", methods=["POST"])
    def regenerate_profile_route():
        logging.info("ROUTE: /regenerate_profile [POST]")
        payload, status = regenerate_profile(server, request.json)
        return jsonify(payload), status

    @app.route("/models", methods=["GET"])
    def get_models():
        payload, status = get_models_payload(server)
        return jsonify(payload), status

    @app.route("/history", methods=["POST"])
    def get_history():
        logging.info("ROUTE: /history [POST]")
        payload, status = get_history_payload(server, request.json or {})
        return jsonify(payload), status

    @app.route("/characters", methods=["GET", "POST"])
    def list_characters():
        data = request.json or {}
        if not data.get("player"):
            data["player"] = getattr(server, "PLAYER_CONTEXT", {}).get("name", "Drifter")
        payload, status = list_characters_payload(server, data)
        return jsonify(payload), status

    @app.route("/favorite", methods=["POST"])
    def toggle_favorite():
        payload, status = toggle_favorite_payload(server, request.json or {})
        return jsonify(payload), status

    @app.route("/missions", methods=["GET"])
    def list_missions():
        payload, status = list_missions_payload(server)
        return jsonify(payload), status

    @app.route("/missions/create", methods=["POST"])
    def create_mission():
        payload, status = create_mission_payload(server, request.json or {})
        return jsonify(payload), status

    @app.route("/missions/cancel", methods=["POST"])
    def cancel_mission():
        payload, status = cancel_mission_payload(server, request.json or {})
        return jsonify(payload), status

    @app.route("/player_profile", methods=["GET", "POST"])
    def player_profile_route():
        data = None
        if request.is_json:
            try:
                data = request.get_json(silent=True)
            except Exception:
                data = None

        if request.method == "GET" or not data:
            logging.info("PROMPT: Loading player profile (GUI request).")
            payload, status = get_player_profile_payload(server)
            return jsonify(payload), status

        payload, status = save_player_profile(server, data)
        return jsonify(payload), status

    @app.route("/test_connection", methods=["POST"])
    def test_connection():
        response, status = test_connection_payload(server)
        return response, status

    @app.route("/reset", methods=["POST"])
    def reset_server():
        response, status = reset_server_state(server)
        return response, status

    @app.route("/debugger")
    def serve_debugger():
        return render_template("debugger.html")

    @app.route("/api/command", methods=["POST"])
    def web_command():
        payload, status = handle_web_command(server, request.json or {})
        return jsonify(payload), status

    @app.route("/api/logs/<path:log_name>")
    def stream_logs(log_name):
        if ".." in log_name:
            return "Access Denied", 403

        if log_name in ["server.log", "llm_debug.log", "llm_debug_short.log"]:
            log_path = os.path.join(server.KENSHI_SERVER_DIR, "logs", log_name)
            if os.path.exists(log_path):
                return send_from_directory(os.path.dirname(log_path), os.path.basename(log_path))

        log_dir = os.path.join(server.get_campaign_dir(), "logs")
        if os.path.exists(os.path.join(log_dir, log_name)):
            return send_from_directory(log_dir, log_name)

        fallback_dir = os.path.join(server.KENSHI_SERVER_DIR, "logs")
        return send_from_directory(fallback_dir, log_name)
