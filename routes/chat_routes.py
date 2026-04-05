from flask import jsonify, request

from services.ambient_service import handle_ambient_event
from services.chat_service import handle_chat_request, test_llm_payload


def register_chat_routes(app, server):
    @app.route("/ambient", methods=["POST"])
    def ambient_event():
        server.debug_logger.debug("ROUTE: /ambient [POST]")
        payload, status = handle_ambient_event(server, request.json)
        return jsonify(payload), status

    @app.route("/ping", methods=["GET", "POST"])
    def ping():
        return jsonify({"status": "ok"})

    @app.route("/test_llm", methods=["GET", "POST"])
    def test_llm():
        payload, status = test_llm_payload(server)
        return jsonify(payload), status

    @app.route("/chat", methods=["POST"])
    def chat():
        server.debug_logger.debug("ROUTE: /chat [POST] (Request details omitted for security)")
        payload, status = handle_chat_request(server, request.json)
        return jsonify(payload), status
