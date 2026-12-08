"""Canonical JSON, atomic POSIX storage, and checkpoint-verifiable audit."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

GENESIS = "0" * 64
HEX = re.compile(r"[0-9a-f]{64}")


class Rejected(ValueError):
    """An operation did not update state."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf-8")


def sha(value):
    return hashlib.sha256(value).hexdigest()


def digest(value):
    return sha(canonical(value))


def unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise Rejected(f"duplicate JSON key: {key}")
        out[key] = value
    return out


def read_limited(path, maximum):
    with path.open("rb") as source:
        data = source.read(maximum + 1)
    if len(data) > maximum:
        raise Rejected(f"file exceeds {maximum} bytes: {path.name}")
    return data


def read_json(path, maximum=2_000_000):
    return json.loads(read_limited(path, maximum), object_pairs_hook=unique)


def state_body(state):
    return {key: value for key, value in state.items() if key != "audit"}


def head(state):
    if state["audit"]:
        return state["audit"][-1]["hash"]
    return GENESIS


def append_event(state, event, detail):
    previous = head(state)
    record = {"generation": state["generation"], "event": event, "detail": detail,
              "previous": previous, "state_sha256": digest(state_body(state))}
    state["audit"].append({**record, "hash": digest(record)})


def verify(state, expected_head=None):
    if not isinstance(state, dict) or set(state) != {"schema", "generation", "stable", "previous", "rollout", "audit"}:
        raise Rejected("unexpected state envelope")
    if type(state["schema"]) is not int or state["schema"] != 1:
        raise Rejected("unsupported state schema")
    if type(state["generation"]) is not int or state["generation"] < 0:
        raise Rejected("invalid generation")
    chain = state["audit"]
    if not isinstance(chain, list) or len(chain) != state["generation"] + 1:
        raise Rejected("audit length does not match state generation")
    previous = GENESIS
    for generation, entry in enumerate(chain):
        if not isinstance(entry, dict) or set(entry) != {
            "generation", "event", "detail", "previous", "state_sha256", "hash"
        }:
            raise Rejected(f"invalid audit entry {generation}")
        if (type(entry["generation"]) is not int or entry["generation"] != generation
                or entry["previous"] != previous):
            raise Rejected(f"audit linkage failed at generation {generation}")
        if not isinstance(entry["state_sha256"], str) or not HEX.fullmatch(entry["state_sha256"]):
            raise Rejected(f"invalid state digest at generation {generation}")
        core = {key: value for key, value in entry.items() if key != "hash"}
        if digest(core) != entry["hash"]:
            raise Rejected(f"audit entry digest mismatch at generation {generation}")
        previous = entry["hash"]
    if digest(state_body(state)) != chain[-1]["state_sha256"]:
        raise Rejected("current state digest mismatch")
    if expected_head is not None and (not HEX.fullmatch(expected_head) or previous != expected_head):
        raise Rejected("audit head differs from independent checkpoint")
    return previous


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = self.path.with_name(self.path.name + ".lock")

    @contextmanager
    def locked(self):
        # Lock the sibling, not the state inode that os.replace will swap.
        with self.lock.open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def read(self):
        state = read_json(self.path)
        verify(state)
        return state

    def write(self, state):
        verify(state)
        data = canonical(state) + b"\n"
        if len(data) > 2_000_000:
            raise Rejected("state exceeds the lab storage ceiling")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as out:
                temporary = out.name
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.path)
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            directory = os.open(self.path.parent, flags)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temporary is not None and os.path.exists(temporary):
                os.unlink(temporary)

    def init(self, stable):
        with self.locked():
            if self.path.exists():
                raise Rejected("state already exists")
            state = {"schema": 1, "generation": 0, "stable": stable, "previous": None,
                     "rollout": None, "audit": []}
            append_event(state, "bootstrap", {"version": stable["version"]})
            self.write(state)
            return state

    def update(self, expected_generation, transition):
        with self.locked():
            state = self.read()
            if state["generation"] != expected_generation:
                raise Rejected(f"stale generation: expected {expected_generation}, found {state['generation']}")
            event, detail = transition(state)
            state["generation"] += 1
            append_event(state, event, detail)
            self.write(state)
            return state, event
