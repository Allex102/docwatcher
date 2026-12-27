from enum import IntEnum, StrEnum


class AgentVars(IntEnum):
    MAX_CALLS = 3


class StopReason(StrEnum):
    MODEL_STOP = "model_stop"
    CONTEXT_LIMIT = "context_limit"
    CALL_LIMIT = "call_limit"
    DUPLICATE = "duplicate"
    RESERVED_SEARCH = "reserved_search"
    COMPARE_VERSIONS = "compare_versions"
    TIMEOUT = "timeout"
