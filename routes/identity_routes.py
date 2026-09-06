from routes.identity_handlers import (
    handle_get_batch_identities,
    handle_get_unique_identity,
    handle_log_dialogue,
    handle_rename_character,
)


def register_identity_routes(app, server):
    @app.route("/log", methods=["POST"])
    def log_dialogue():
        return handle_log_dialogue(server)

    @app.route("/get_unique_identity", methods=["POST"])
    def get_unique_identity():
        return handle_get_unique_identity(server)

    @app.route("/get_batch_identities", methods=["POST"])
    def get_batch_identities():
        return handle_get_batch_identities(server)

    @app.route("/rename", methods=["POST"])
    def rename_character():
        return handle_rename_character(server)
