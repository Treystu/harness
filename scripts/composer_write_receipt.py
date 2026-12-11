"""A typed receipt proves a composer write; similar prose proves no ownership."""
import hashlib

from .driver_state_store import KIND_RECEIPT, SHA_RE, Store


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ComposerWriteReceipt:
    """Per-duty proof, using the driver's existing atomic SHA-stamped store.

    Intent is persisted before input. Only an exact post-action observation
    upgrades it to observed; a crash in between leaves an uncertain intent.
    A submit attempt consumes proof before input, even if submit later fails.
    """
    def __init__(self, root, binding):
        required = ("task", "lane", "payload", "epoch", "pin", "renderer", "editor")
        if not all(binding.get(key) for key in required):
            raise RuntimeError("composer-write-binding-unavailable")
        if not SHA_RE.fullmatch(str(binding["pin"])):
            raise RuntimeError("composer-write-pin-unavailable")
        self.binding = dict(binding)
        self.store = Store(root=root, sha=binding["pin"])

    def record(self, state, *, observed="", posted=0):
        return self.store.write(KIND_RECEIPT, "composer-write", {
            "dispatch": self.binding["task"], "state": "deferred",
            "binding": self.binding, "write_state": state,
            "observed_sha256": digest(observed) if observed else "",
            "posted": posted})

    def current(self):
        return self.store.read(KIND_RECEIPT, "composer-write") or {}

    def start(self):
        current = self.current()
        binding = current.get("binding") or {}
        if (current.get("write_state") == "submit-attempted"
                and all(binding.get(key) == self.binding[key]
                        for key in ("task", "lane", "payload"))):
            raise RuntimeError("composer-submit-already-attempted")
        self.record("intent")

    def observe(self, text, posted, reading):
        current = self.current()
        if current.get("write_state") != "intent" or current.get("binding") != self.binding:
            raise RuntimeError("composer-write-intent-unavailable")
        if (0 < posted <= len(text) and self.binding["payload"] == digest(text)
                and reading == text[:posted]):
            return self.record("observed", observed=reading, posted=posted)
        return self.record("uncertain")

    def owns(self, text, reading):
        record = self.current()
        posted = record.get("posted")
        return bool(record.get("write_state") == "observed"
                    and record.get("sha") == self.binding["pin"]
                    and record.get("binding") == self.binding
                    and isinstance(posted, int) and 0 < posted <= len(text)
                    and self.binding["payload"] == digest(text)
                    and reading == text[:posted]
                    and record.get("observed_sha256") == digest(reading))
