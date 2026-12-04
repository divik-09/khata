class LedgerError(Exception):
    """A request the ledger refuses for a business reason. The refusal is a final answer:
    it is stored against the idempotency key and replayed if the client retries."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


class Retryable(Exception):
    """A temporary failure (lock wait timed out, deadlock victim). Nothing was written;
    the client should retry with the same idempotency key."""
