class ApiError(Exception):
    """An expected, user-correctable API error."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message
