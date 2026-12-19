"""One focused field, in memory only. Async callers must recheck the ticket before use."""
from dataclasses import dataclass
from time import monotonic

from eval.context import compose


@dataclass(frozen=True)
class Scope:
    app: str
    window: str
    field: str
    conversation: str = ""


@dataclass(frozen=True)
class Grant:
    app: str
    surrounding: bool = False
    messages: bool = False
    topics: bool = False


class Session:
    def __init__(self, *, clock=monotonic, ttl=5.0):
        self.clock, self.ttl = clock, ttl
        self.version = 0
        self.clear()

    def clear(self):
        self.version += 1
        self.scope = None
        self.grant = None
        self.current = self.previous = self.topic = ""
        self.expires = 0

    def begin(self, scope, grant, current, *, sensitive=None):
        """Every new input/focus event invalidates all older callbacks, even in the same app."""
        self.clear()
        if (sensitive is not False or not grant or not grant.surrounding or not scope
                or grant.app != scope.app or not all((scope.app, scope.window, scope.field))
                or not isinstance(current, str)):
            return None
        self.scope, self.grant = scope, grant
        self.current = current[-48:].rsplit("\n", 1)[-1].rsplit("\r", 1)[-1]
        self.expires = self.clock() + self.ttl
        return self.version

    def valid(self, ticket):
        if self.scope and self.clock() >= self.expires:
            self.clear()
        return self.scope is not None and ticket == self.version

    def collect(self, ticket, *, message=None, topic=None):
        """Readers are lazy and run outside the key handler. Never access disabled sources."""
        if not self.valid(ticket) or not self.scope.conversation:
            return
        # Keep an informative current clause intact, especially after changing subjects.
        if len(self.current.strip()) > 5:
            return
        if self.grant.messages and message:
            value = message()
            if not self.valid(ticket):
                return
            self.previous = (value or "")[-64:].strip()
        if not self.previous and self.grant.topics and topic:
            value = topic()
            if self.valid(ticket):
                self.topic = (value or "")[:24].strip()

    def prefix(self, ticket):
        if not self.valid(ticket):
            return None
        return compose(self.current, self.previous, self.topic)

    def rank(self, ticket, worker, menu, *, unchanged=lambda: True, measure=False):
        def fallback():
            self.clear()
            return {"winner": 0, "reason": "context_invalid"}
        prefix = self.prefix(ticket)
        if prefix is None:
            return {"winner": 0, "reason": "context_invalid"}
        if not unchanged():
            return fallback()
        result = worker.rank(prefix, menu, "compact", measure=measure)
        if not self.valid(ticket):
            return {"winner": 0, "reason": "context_invalid"}
        if not unchanged():
            return fallback()
        return result
