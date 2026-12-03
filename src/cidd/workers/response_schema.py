"""JSON Schema for CIDD structured worker responses."""

WORKER_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "schema": {
            "type": "string",
            "enum": ["cidd.worker-response/0.2"],
        },
        "contract_id": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["completed", "blocked", "failed"],
        },
        "imports": {
            "type": "array",
            "items": {"type": "string"},
        },
        "dependencies": {
            "type": "array",
            "items": {"type": "string"},
        },
        "code": {"type": "string"},
        "issues": {
            "type": "array",
            "items": {"type": "string"},
        },
        "comments": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": [
        "schema",
        "contract_id",
        "status",
        "imports",
        "dependencies",
        "code",
        "issues",
        "comments",
    ],
    "additionalProperties": False,
}
