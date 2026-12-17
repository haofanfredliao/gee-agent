class WorkflowError(Exception):
    """An actionable workflow failure with a stable code and HTTP status."""

    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.status = status
