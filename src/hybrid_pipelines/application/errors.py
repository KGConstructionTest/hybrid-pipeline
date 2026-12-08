"""Validation failures exposed by the graph pipeline and HTTP controller."""


class RDFValidationError(RuntimeError):
    def __init__(self, message: str, attempts: int, last_error: str | None = None):
        super().__init__(message)
        self.attempts = attempts
        self.last_error = last_error


class CandidateDisambiguationError(RDFValidationError):
    """A JSON generation stage exhausted its validation attempts."""
