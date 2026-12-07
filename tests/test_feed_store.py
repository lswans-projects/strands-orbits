import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from strands_orbits import FeedFetcher, FetchResult, SourceRegistry, SourceSpec, TransportResponse, ValidatedFeedStore
from tests.helpers import FAKE_TLE_LINE1, FAKE_TLE_LINE2


class FeedStoreTest(unittest.TestCase):
    def test_agent_reads_validated_records_from_local_store(self) -> None:
        class Transport:
            def request(self, request):
                return TransportResponse(
                    status=200,
                    headers={},
                    body=f"FAKE-SAT\n{FAKE_TLE_LINE1}\n{FAKE_TLE_LINE2}\n".encode(),
                    remote_address="93.184.216.34",
                )

        registry = SourceRegistry([SourceSpec(host="feed.test")])
        result = FeedFetcher(
            registry=registry,
            resolver=lambda host: ["93.184.216.34"],
            transport=Transport(),
        ).fetch("https://feed.test/tle")

        with tempfile.TemporaryDirectory() as directory:
            store = ValidatedFeedStore(Path(directory))
            path = store.write(result, fetched_at=datetime(2024, 1, 1, tzinfo=UTC))
            stored = store.read(path)
            self.assertEqual(stored.source_host, "feed.test")
            self.assertEqual(stored.records[0].name, "FAKE-SAT")
            self.assertEqual(stored.records[0].line1, FAKE_TLE_LINE1)

    def test_store_refuses_paths_outside_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ValidatedFeedStore(Path(directory))
            with self.assertRaises(ValueError):
                store.read(Path(directory).parent / "outside.json")

    def test_store_rejects_naive_fetched_at(self) -> None:
        result = FetchResult(
            source_host="feed.test",
            url="https://feed.test/tle",
            pinned_address="93.184.216.34",
            records=(),
        )
        with tempfile.TemporaryDirectory() as directory:
            store = ValidatedFeedStore(Path(directory))
            with self.assertRaises(ValueError):
                store.write(result, fetched_at=datetime(2024, 1, 1))

    def test_store_rejects_invalid_source_host(self) -> None:
        result = FetchResult(
            source_host="bad host",
            url="https://feed.test/tle",
            pinned_address="93.184.216.34",
            records=(),
        )
        with tempfile.TemporaryDirectory() as directory:
            store = ValidatedFeedStore(Path(directory))
            with self.assertRaises(ValueError):
                store.write(result, fetched_at=datetime(2024, 1, 1, tzinfo=UTC))

    def test_store_rejects_non_datetime_fetched_at(self) -> None:
        result = FetchResult(
            source_host="feed.test",
            url="https://feed.test/tle",
            pinned_address="93.184.216.34",
            records=(),
        )
        with tempfile.TemporaryDirectory() as directory:
            store = ValidatedFeedStore(Path(directory))
            with self.assertRaises(ValueError):
                store.write(result, fetched_at="2024-01-01")  # type: ignore[arg-type]

    def test_store_rejects_malformed_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ValidatedFeedStore(Path(directory))
            path = Path(directory) / "bad.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "source_host": "feed.test",
                        "fetched_at": 123,
                        "records": [],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                store.read(path)

    def test_store_rejects_non_integer_version(self) -> None:
        for version in (True, 1.0, "1"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                store = ValidatedFeedStore(Path(directory))
                path = Path(directory) / "bad.json"
                path.write_text(
                    json.dumps(
                        {
                            "version": version,
                            "source_host": "feed.test",
                            "fetched_at": "2024-01-01T00:00:00+00:00",
                            "records": [],
                        }
                    ),
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    store.read(path)

    def test_store_rejects_non_text_record_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ValidatedFeedStore(Path(directory))
            path = Path(directory) / "bad.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "source_host": "feed.test",
                        "fetched_at": "2024-01-01T00:00:00+00:00",
                        "records": [{"name": "FAKE-SAT", "line1": 123, "line2": "2 line"}],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                store.read(path)


if __name__ == "__main__":
    unittest.main()
