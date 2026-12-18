"""S05: one snapshot, no full SQLite row materialization, legacy hash semantics."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import tracemalloc
import unittest

from xiaoba_agentos.store import EventStore


_GENESIS = "0" * 64
_SCHEMA = """CREATE TABLE events (
    sequence INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL,
    task_id TEXT,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    prev_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL
)"""


def _init(conn):
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)


def _legacy_append(conn, sequence, prev, payload, task_id=None, *, stamp=1729000152.123456789):
    event_id = f"synthetic-{sequence}"
    # Old entries are hashed over the original serialized payload; do not
    # parse or canonicalize whitespace, Unicode or legacy null task IDs.
    body = f"{prev}|{event_id}|{task_id or ''}|historical.event|{payload}|{stamp:.6f}"
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                 (sequence, event_id, task_id, "historical.event", payload, stamp, prev, digest))
    return digest


class StreamingEventChainTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        _init(self.conn)

    def verify(self):
        return EventStore.verify_event_chain_tx(self.conn)

    def test_empty_and_legacy_raw_bytes_keep_the_same_count_head_and_holes(self):
        self.assertEqual(self.verify(), {"ok": True, "events": 0, "head": _GENESIS})
        previous = _legacy_append(self.conn, 17, _GENESIS, '{ "中文" : "\\u4e8b" }')
        head = _legacy_append(self.conn, 42, previous, '{"b": 2, "a": 1}', "old-task")
        self.assertEqual(self.verify(), {"ok": True, "events": 2, "head": head})

    def test_previous_link_hash_and_malformed_row_keep_the_original_semantics(self):
        previous = _legacy_append(self.conn, 1, _GENESIS, '{}')
        _legacy_append(self.conn, 2, previous, '{}')
        self.conn.execute("UPDATE events SET payload_json=? WHERE sequence=1", ('{"edited": true}',))
        self.conn.execute("UPDATE events SET prev_hash=? WHERE sequence=2", (_GENESIS,))
        self.assertEqual(self.verify(), {"ok": False, "sequence": 1, "reason": "event_hash mismatch"})
        self.conn.execute("UPDATE events SET payload_json='{}' WHERE sequence=1")
        self.assertEqual(self.verify(), {"ok": False, "sequence": 2, "reason": "prev_hash mismatch"})
        self.conn.execute("UPDATE events SET prev_hash=?, created_at='invalid date' WHERE sequence=2", (previous,))
        with self.assertRaises(ValueError):
            self.verify()

    def test_late_read_failure_is_not_hidden_by_an_early_hash_mismatch(self):
        previous = _legacy_append(self.conn, 1, _GENESIS, '{}')
        _legacy_append(self.conn, 2, previous, '{}')
        self.conn.execute("UPDATE events SET event_hash=? WHERE sequence=1", ("a" * 64,))

        def fail_late(cursor, values):
            if values[0] == 2:
                raise sqlite3.OperationalError("synthetic read failure on the second row")
            return sqlite3.Row(cursor, values)

        self.conn.row_factory = fail_late
        with self.assertRaisesRegex(sqlite3.OperationalError, "second row"):
            self.verify()
        self.conn.row_factory = sqlite3.Row
        self.assertEqual(self.verify(), {"ok": False, "sequence": 1, "reason": "event_hash mismatch"})

    def test_one_sqlite_statement_keeps_a_consistent_snapshot_during_concurrent_append(self):
        with tempfile.TemporaryDirectory(prefix="xb-chain-") as directory:
            path = Path(directory) / "events.sqlite3"
            with closing(sqlite3.connect(path)) as writer, closing(sqlite3.connect(path)) as reader:
                writer.execute("PRAGMA journal_mode=WAL")
                _init(writer)
                prev = _legacy_append(writer, 1, _GENESIS, '{}')
                first_head = _legacy_append(writer, 2, prev, '{}')
                writer.commit()
                append_heads = []

                def append_from_separate_connection(cursor, values):
                    if not append_heads:
                        append_heads.append(_legacy_append(writer, 3, first_head, '{}'))
                        writer.commit()
                    return sqlite3.Row(cursor, values)

                reader.row_factory = append_from_separate_connection
                self.assertEqual(EventStore.verify_event_chain_tx(reader),
                                 {"ok": True, "events": 2, "head": first_head})
                reader.row_factory = sqlite3.Row
                self.assertEqual(EventStore.verify_event_chain_tx(reader),
                                 {"ok": True, "events": 3, "head": append_heads[0]})

    def test_python_peak_does_not_scale_with_the_full_eight_mib_of_rows(self):
        payload = '{"text":"' + ("x" * 4096) + '"}'
        head = _GENESIS
        for index in range(1, 2049):
            head = _legacy_append(self.conn, index, head, payload)
        self.conn.commit()

        # Use a fresh trace where possible; with an existing trace, measure
        # only growth above the current allocation level.
        trace_was_active = tracemalloc.is_tracing()
        if not trace_was_active:
            tracemalloc.start()
        try:
            initial, _ = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            output = self.verify()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            if not trace_was_active:
                tracemalloc.stop()
        self.assertEqual(output, {"ok": True, "events": 2048, "head": head})
        self.assertLess(peak - initial, 512 * 1024, "the verifier buffered the full event chain")


if __name__ == "__main__":
    unittest.main()
