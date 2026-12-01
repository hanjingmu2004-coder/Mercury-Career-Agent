"""Errors reported by the local agent runtime."""


class HarnessError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class IncompleteModelResponse(HarnessError):
    def __init__(self, message):
        super().__init__(message, 502)


class ModelOutputLimit(IncompleteModelResponse):
    """The provider ended generation at its output limit."""


class ModelContextLimit(IncompleteModelResponse):
    """The provider rejected the input context size."""
