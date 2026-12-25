from docwatcher.exceptions.base import AppError


class LLMUnavailable(AppError):
    status_code = 503
    code = "llm_unavailable"
    detail = "Local language model unavailable"


class SearchUnavailable(AppError):
    status_code = 503
    code = "search_unavailable"
    detail = "Document search unavailable"


class ContextChanged(AppError):
    status_code = 409
    code = "context_changed"
    detail = "Document context changed, retry the question"
