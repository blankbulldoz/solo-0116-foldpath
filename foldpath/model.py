from dataclasses import dataclass

class Rejected(Exception):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status = status
        self.details = details

@dataclass(frozen=True)
class Edge:
    root: str
    coverage: int
    name: str

@dataclass(frozen=True)
class Change:
    kind: str
    revision: int
    before: Edge | None = None
    after: Edge | None = None
    root: str | None = None
    coverage: int | None = None
    reason: str | None = None
