"""High-frequency concurrency, FTS5 search, and JSONL replay tests."""

from __future__ import annotations

import concurrent.futures
import tempfile
import unittest
from pathlib import Path

from withagent.protocol import DualAgentProtocol
from withagent.storage import HybridStore


class TestHybridStorageConcurrency(unittest.TestCase):
    def test_high_frequency_concurrent_wal_rw_and_sync_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = HybridStore(root)
            store.ensure_initialized()

            def worker(worker_id: int) -> int:
                proto = DualAgentProtocol(root, harness=f"harness-{worker_id}")
                for i in range(20):
                    proto.put_memory(
                        scope=f"mod_{worker_id}",
                        key=f"fact_{i}",
                        value=f"Worker {worker_id} observed retry policy {i} with token-cache",
                        source="builder",
                        tags=["retry", f"w{worker_id}"],
                    )
                    proto.send_message(
                        sender="builder",
                        recipient="evaluator",
                        kind="note",
                        feature_id=f"F{worker_id}",
                        body=f"update {i}",
                    )
                    # Interleaved concurrent FTS5 reads
                    proto.store.search_memories("token-cache retry", limit=5)
                return 20

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                totals = list(pool.map(worker, range(6)))

            self.assertEqual(sum(totals), 120)
            hits = store.search_memories("token-cache retry", limit=200)
            self.assertEqual(len(hits), 120)

            inbox = store.get_inbox("evaluator", unread_only=True, limit=200)
            self.assertEqual(len(inbox), 120)

            # Simulate switching machines / harnesses: delete SQLite WAL DB and rebuild from JSONL
            for p in store.runtime_dir.glob("memory.db*"):
                p.unlink()
            self.assertFalse(store.db_path.exists())

            replay_info = store.sync()
            self.assertEqual(replay_info["events_replayed"], 240)

            hits_after = store.search_memories("token-cache", limit=200)
            self.assertEqual(len(hits_after), 120)
            inbox_after = store.get_inbox("evaluator", unread_only=True, limit=200)
            self.assertEqual(len(inbox_after), 120)

    def test_fts5_sanitizes_special_characters_and_unicode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proto = DualAgentProtocol(root, harness="claude-code")
            proto.put_memory(
                scope="src/auth",
                key="oauth_pkce",
                value="处理 OAuth2 PKCE 回调路径 src/auth/callback.py 时必须校验 state",
                source="builder",
                tags=["auth", "security"],
            )
            hits = proto.store.search_memories("src/auth/callback.py + OAuth2 (PKCE)!", scope="src/auth")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["mem_key"], "oauth_pkce")


if __name__ == "__main__":
    unittest.main()
