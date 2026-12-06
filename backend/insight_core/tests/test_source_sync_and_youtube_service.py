import dataclasses
import json
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import psycopg

import main
from insight_core.db.repo_posts import PostsRepository
from insight_core.ingestion.kinds import KindRegistry
from insight_core.ingestion.kinds.youtube import YouTubeKind
from insight_core.ingestion.runner import IngestionRunner
from insight_core.ingestion.schedule import Availability
from insight_core.ingestion.types import FetchRequest, OutcomeStatus, SourceSelector, Trigger
from insight_core.services.attention import build as build_attention
from insight_core.services.operations_service import _kind_reading_notice
from insight_core.tests._ingestion_fakes import (FakeRunLock, FixedClock, InMemoryFetchStateStore,
                                                 InMemoryPostSaver, InMemorySourceCatalog,
                                                 RecordingInspectionRefresher, RecordingProgressSink, SpyFetchGates)
from insight_core.services import registry as services_registry
from insight_core.tests._asgi import call
from insight_core.services.source_config_sync_service import IMPORTED_KEY, SourceConfigSyncService
from insight_core.services.youtube_service import YouTubeService, feed_post, parse_feed
from insight_core.tests._db import (db_url, delete_scratch_sources, insert_scratch_source, requires_test_db,
                                    scratch_handle)


class FakeSourcesService:
    def __init__(self, sources, removed=None):
        self.sources = list(sources)
        self.removed = dict(removed or {})
        self.added = []
        self.updated = []
        self.deleted = []

    def removed_sources(self):
        return dict(self.removed)

    def get_all_sources(self):
        return list(self.sources)

    def add_source(self, platform, handle, *, in_main_digest=True):
        handle = handle.strip()                      # as SourcesService.add_source
        if any((s["platform"], s["handle_or_url"]) == (platform, handle) for s in self.sources):
            raise ValueError(f"{platform}/{handle} is already a source")
        source_id = f"{platform}:{handle}"
        self.sources.append(
            {
                "id": source_id,
                "platform": platform,
                "handle_or_url": handle,
                "enabled": True,
                "in_main_digest": in_main_digest,
            }
        )
        self.added.append((platform, handle))
        return {"source_id": source_id}

    def set_in_main_digest(self, source_id, in_main_digest):
        raise AssertionError("a sync must never overwrite an existing row's in_main_digest")

    def update_source_status(self, source_id, enabled):
        for source in self.sources:
            if source["id"] == source_id:
                source["enabled"] = enabled
        self.updated.append((source_id, enabled))
        return {"source_id": source_id, "enabled": enabled}

    def delete_source(self, source_id):
        self.deleted.append(source_id)
        raise AssertionError("an import never deletes a source")


class SourceConfigSyncServiceTests(unittest.TestCase):
    def test_export_db_to_json_writes_platform_document(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = FakeSourcesService(
                [
                    {"id": "1", "platform": "rss", "handle_or_url": "https://example.com/feed.xml", "enabled": True},
                    {"id": "2", "platform": "youtube", "handle_or_url": "UC1234567890123456789012", "enabled": False},
                ]
            )

            result = service.export_db_to_json()

            self.assertTrue(result["success"])
            payload = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["platforms"]["rss"]["sources"][0]["state"], "enabled")
            self.assertEqual(payload["platforms"]["youtube"]["sources"][0]["state"], "disabled")

    def test_an_import_only_adds_and_a_file_missing_sources_deletes_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            self._write(config_path, [{"id": "https://new.example/feed.xml", "state": "enabled"},
                                      {"id": "https://off.example/feed.xml", "state": "disabled"}])
            fake_sources = FakeSourcesService([
                {"id": "kept", "platform": "rss", "handle_or_url": "https://kept.example/feed.xml", "enabled": True},
                {"id": "off-1", "platform": "rss", "handle_or_url": "https://off.example/feed.xml", "enabled": True},
            ])
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = fake_sources

            result = service.import_json()

            self.assertEqual((result["read"], result["added"], result["removed"], result["skipped"]), (True, 1, 0, []))
            self.assertEqual(fake_sources.added, [("rss", "https://new.example/feed.xml")])
            self.assertEqual(fake_sources.updated, [], "an existing source's on/off is the app's (issue 0072)")
            self.assertEqual(fake_sources.deleted, [])
            self.assertIn("https://kept.example/feed.xml", {s["handle_or_url"] for s in fake_sources.sources})

    def test_a_missing_empty_or_broken_file_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            fake_sources = FakeSourcesService([
                {"id": "kept", "platform": "rss", "handle_or_url": "https://kept.example/feed.xml", "enabled": True},
            ])
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = fake_sources
            for text in (None, "", '{"platforms": {"rss": {"sources": [{"id": "https://cut.exa', "[]", '{"platforms": 3}'):
                if text is not None:
                    config_path.write_text(text, encoding="utf-8")
                with self.subTest(text=text):
                    result = service.import_json()
                    self.assertEqual((result["read"], result["added"], result["removed"]), (False, 0, 0))
            self.assertEqual((fake_sources.added, fake_sources.updated, fake_sources.deleted), ([], [], []))

    def test_a_removed_source_is_not_added_back_and_a_new_one_is_added_as_the_file_says(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            self._write(config_path, [{"id": "https://gone.example/feed.xml", "state": "enabled"},
                                      {"id": "https://new.example/feed.xml", "state": "disabled"}])
            removed_at = datetime(2026, 10, 30, tzinfo=timezone.utc)
            fake_sources = FakeSourcesService([], removed={("rss", "https://gone.example/feed.xml"): removed_at})
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = fake_sources

            result = service.import_json()

            self.assertEqual((result["added"], result["removed"], result["skipped"]), (1, 1, []))
            self.assertEqual(fake_sources.added, [("rss", "https://new.example/feed.xml")])
            self.assertEqual(fake_sources.updated, [("rss:https://new.example/feed.xml", False)], "added off, as the file says")

    def test_a_bad_entry_or_a_source_added_meanwhile_is_skipped_and_the_rest_imported(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            config_path.write_text(json.dumps({"platforms": {
                "rss": {"sources": ["not an entry", {"state": "enabled"}, {"id": "https://raced.example/feed.xml"},
                                    {"id": "https://good.example/feed.xml", "state": "enabled"}]},
                "youtube": {"sources": "not a list"},
            }}), encoding="utf-8")
            fake_sources = FakeSourcesService([])
            # Another container's start added this one between the read and the add.
            fake_sources.get_all_sources = lambda: []
            fake_sources.sources.append({"id": "r", "platform": "rss", "handle_or_url": "https://raced.example/feed.xml",
                                         "enabled": True})
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = fake_sources

            result = service.import_json()

            self.assertEqual(fake_sources.added, [("rss", "https://good.example/feed.xml")])
            self.assertEqual(len(result["skipped"]), 4, result["skipped"])
            self.assertTrue(any("already a source" in line for line in result["skipped"]))

    def test_the_export_is_atomic_a_failed_write_leaves_the_old_file_whole(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            config_path.write_text('{"platforms": {}}\n', encoding="utf-8")
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = FakeSourcesService([
                {"id": "1", "platform": "rss", "handle_or_url": "https://example.com/feed.xml", "enabled": True},
            ])

            def cut_short(document, handle, **kwargs):
                handle.write('{"platforms": {"rss"')
                raise OSError("disk full")

            with mock.patch("insight_core.services.source_config_sync_service.json.dump", side_effect=cut_short):
                with self.assertRaises(OSError):
                    service.export_db_to_json()

            self.assertEqual(config_path.read_text(encoding="utf-8"), '{"platforms": {}}\n')
            self.assertEqual(sorted(p.name for p in Path(tmpdir).iterdir()), ["sources.json"], "no temporary file left")
            service.export_db_to_json()
            self.assertEqual(json.loads(config_path.read_text(encoding="utf-8"))["platforms"]["rss"]["sources"],
                             [{"id": "https://example.com/feed.xml", "state": "enabled"}])

    def _write(self, config_path, sources):
        config_path.write_text(
            json.dumps({"metadata": {}, "platforms": {"rss": {"enabled": True, "sources": sources}}}),
            encoding="utf-8",
        )

    def test_a_padded_id_syncs_twice_without_a_delete(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            fake_sources = FakeSourcesService([
                {"id": "keep", "platform": "rss", "handle_or_url": "https://other.example/feed.xml", "enabled": True},
            ])
            self._write(config_path, [{"id": "  https://blog.example/feed.xml\n", "state": "enabled"},
                                      {"id": "https://other.example/feed.xml", "state": "enabled"}])
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = fake_sources

            first = service.import_json()
            second = service.import_json()

            self.assertEqual((first["skipped"], second["skipped"]), ([], []))
            self.assertEqual(fake_sources.added, [("rss", "https://blog.example/feed.xml")])
            self.assertEqual(fake_sources.deleted, [])

    def test_sync_creates_source_with_in_main_digest_off(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            self._write(config_path, [
                {"id": "https://rss.arxiv.org/rss/cs.AI", "state": "enabled", "in_main_digest": False},
                {"id": "https://blog.example/feed.xml", "state": "enabled"},
            ])
            fake_sources = FakeSourcesService([])
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = fake_sources

            service.import_json()

            flags = {s["handle_or_url"]: s["in_main_digest"] for s in fake_sources.sources}
            self.assertEqual(flags, {"https://rss.arxiv.org/rss/cs.AI": False, "https://blog.example/feed.xml": True})

    def test_sync_never_overwrites_an_existing_rows_flag(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            self._write(config_path, [
                {"id": "https://rss.arxiv.org/rss/cs.AI", "state": "enabled", "in_main_digest": False},
            ])
            existing = {"id": "1", "platform": "rss", "handle_or_url": "https://rss.arxiv.org/rss/cs.AI",
                        "enabled": True, "in_main_digest": True}
            fake_sources = FakeSourcesService([existing])
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = fake_sources

            result = service.import_json()

            self.assertEqual(result["skipped"], [])
            self.assertTrue(fake_sources.sources[0]["in_main_digest"], "the user's re-enable sticks")

    def test_export_round_trips_in_main_digest(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "sources.json"
            service = SourceConfigSyncService("postgresql:///unused", config_path=config_path)
            service.sources_service = FakeSourcesService([
                {"id": "1", "platform": "rss", "handle_or_url": "https://rss.arxiv.org/rss/cs.AI",
                 "enabled": True, "in_main_digest": False},
                {"id": "2", "platform": "rss", "handle_or_url": "https://blog.example/feed.xml",
                 "enabled": True, "in_main_digest": True},
            ])

            service.export_db_to_json()

            entries = {e["id"]: e for e in json.loads(config_path.read_text(encoding="utf-8"))["platforms"]["rss"]["sources"]}
            self.assertIs(entries["https://rss.arxiv.org/rss/cs.AI"]["in_main_digest"], False)
            self.assertNotIn("in_main_digest", entries["https://blog.example/feed.xml"], "the default stays implicit")

            fresh = FakeSourcesService([])
            service.sources_service = fresh
            service.import_json()
            self.assertEqual({s["handle_or_url"]: s["in_main_digest"] for s in fresh.sources},
                             {"https://rss.arxiv.org/rss/cs.AI": False, "https://blog.example/feed.xml": True})


@requires_test_db
class ImportOnceDbTests(unittest.TestCase):
    """The containers' start imports a file once per database."""

    def setUp(self):
        self.url = db_url()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = Path(self.tmp.name) / "sources.json"
        self.handle = scratch_handle()
        self._clean()
        self.addCleanup(self._clean)
        self.service = SourceConfigSyncService(self.url, config_path=self.config_path)

    def _clean(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            cur.execute("DELETE FROM system_settings WHERE key = %s", (IMPORTED_KEY,))

    def _write(self):
        self.config_path.write_text(json.dumps({"platforms": {"rss": {"sources": [
            {"id": self.handle, "state": "disabled"}]}}}), encoding="utf-8")

    def _count(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM sources WHERE handle_or_url = %s", (self.handle,))
            return cur.fetchone()[0]

    def test_the_first_start_imports_and_a_later_one_leaves_the_database_as_it_is(self):
        self._write()
        self.assertEqual(self.service.import_once()["added"], 1)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:   # Remove in the app
            delete_scratch_sources(cur)

        later = self.service.import_once()

        self.assertTrue(later["imported_before"])
        self.assertEqual(self._count(), 0, "a file still naming a removed source doesn't bring it back")

    def test_a_start_with_no_file_imports_the_file_a_later_start_finds(self):
        self.assertFalse(self.service.import_once()["read"])
        self._write()
        self.assertEqual(self.service.import_once()["added"], 1)
        self.assertEqual(self._count(), 1)


@requires_test_db
class RemovedSourcesDbTests(unittest.TestCase):
    """Imports only add, and removed sources stay removed: an old file naming a removed source, or a source switched
    off, changes nothing; adding the source again in the app forgets its removal."""

    def setUp(self):
        self.url = db_url()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = Path(self.tmp.name) / "sources.json"
        self.removed, self.switched_off, self.kept = scratch_handle(), scratch_handle(), scratch_handle()
        self._clean()
        self.addCleanup(self._clean)
        self.sync = SourceConfigSyncService(self.url, config_path=self.config_path)
        self.sources = self.sync.sources_service
        # The routes export to this test's file, never the checkout's sources.json.
        services = dataclasses.replace(services_registry.build_services(self.url), source_config_sync=self.sync)
        self.addCleanup(services_registry.use, services_registry.use(services))
        self.ids = {handle: self.sources.add_source("rss", handle)["source_id"]
                    for handle in (self.removed, self.switched_off, self.kept)}
        self.sync.export_db_to_json()
        self.old_file = self.config_path.read_text(encoding="utf-8")   # all three, all on
        self.sources.delete_source(self.ids[self.removed])               # Remove in the app
        self.sources.update_source_status(self.ids[self.switched_off], False)

    def _clean(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            conn.commit()

    def _state(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT handle_or_url, enabled FROM sources WHERE handle_or_url = ANY(%s)",
                        ([self.removed, self.switched_off, self.kept],))
            return dict(cur.fetchall())

    def test_removing_remembers_the_address_and_when(self):
        removed = self.sources.removed_sources()
        self.assertIn(("rss", self.removed), removed)
        self.assertNotIn(("rss", self.kept), removed)

    def test_an_old_file_with_a_removed_source_and_a_flipped_switch_changes_nothing(self):
        before = self._state()
        self.config_path.write_text(self.old_file, encoding="utf-8")

        result = self.sync.import_json()

        self.assertEqual((result["read"], result["added"], result["removed"], result["skipped"]), (True, 0, 1, []))
        self.assertEqual(self._state(), before)
        self.assertEqual(before, {self.switched_off: False, self.kept: True})

    def test_adding_it_again_in_the_app_forgets_the_removal(self):
        status, _, body = call(main.app, "POST", "/api/sources", json_body={"platform": "rss", "handle_or_url": self.removed})
        self.assertEqual(status, 200, body)
        self.assertNotIn(("rss", self.removed), self.sources.removed_sources())
        # Removed again later, an import keeps it out again.
        self.sources.delete_source(body["source_id"])
        self.config_path.write_text(self.old_file, encoding="utf-8")
        self.assertEqual(self.sync.import_json()["removed"], 1)
        self.assertNotIn(self.removed, self._state())

    def test_the_route_remembers_a_removal(self):
        status, _, _ = call(main.app, "DELETE", f"/api/sources/{self.ids[self.kept]}")
        self.assertEqual(status, 200)
        self.assertIn(("rss", self.kept), self.sources.removed_sources())

    def test_an_address_a_source_switched_away_from_is_not_added_back(self):
        new = scratch_handle()
        self.sync.switch_source(self.ids[self.kept], new)
        self.config_path.write_text(self.old_file, encoding="utf-8")
        result = self.sync.import_json()
        self.assertEqual((result["added"], result["removed"]), (0, 2))
        self.assertNotIn(self.kept, self._state())


class YouTubeServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = YouTubeService("postgresql:///unused")

    def test_normalize_channel_ref_from_rss(self):
        result = self.service._normalize_channel_ref(
            "https://www.youtube.com/feeds/videos.xml?channel_id=UCHkYOD-3fZbuGhwsADBd9ZQ"
        )
        self.assertEqual(result["channel_id"], "UCHkYOD-3fZbuGhwsADBd9ZQ")
        self.assertIn("/channel/UCHkYOD-3fZbuGhwsADBd9ZQ", result["channel_url"])

    def test_a_playlist_feed_lists_the_playlist(self):
        """0286: a playlist's own feed ("Invalid YouTube RSS URL" before) is read as the playlist, not a channel's
        videos tab."""
        feed = "https://www.youtube.com/feeds/videos.xml?playlist_id=PLabc123"
        result = self.service._normalize_channel_ref(feed)
        self.assertEqual((result["playlist_id"], result["channel_url"], result["rss_url"]),
                         ("PLabc123", "https://www.youtube.com/playlist?list=PLabc123", feed))
        runs = []
        self.service._run_ytdlp_json = lambda args, timeout: runs.append(args) or {"entries": [{"id": "v1"}]}
        self.assertEqual([e["id"] for e in self.service._list_channel_entries(result["channel_url"], limit=5)], ["v1"])
        self.assertEqual(runs[0][-1], "https://www.youtube.com/playlist?list=PLabc123")
        self.service._list_channel_entries("https://www.youtube.com/@chan", limit=5)
        self.assertEqual(runs[1][-1], "https://www.youtube.com/@chan/videos", "a channel: its videos tab")

    def test_an_archive_lists_from_its_start_to_the_channels_end_on_the_scan_budget(self):
        """An archive runs until the channel ends, so its listing is a channel scan (0015)."""
        runs = []
        self.service._run_ytdlp_json = lambda args, timeout: runs.append((args, timeout)) or {"entries": []}
        self.service.archive_channel_posts("https://www.youtube.com/@chan", start=106)
        args, timeout = runs[0]
        self.assertEqual(args[args.index("--playlist-start") + 1], "106")
        self.assertNotIn("--playlist-end", args)
        self.assertEqual(timeout, self.service.ytdlp_channel_scan_timeout_seconds)


FEED = (Path(__file__).parent / "fixtures" / "youtube" / "channel_feed.atom").read_text(encoding="utf-8")
CHANNEL = "UCaaaaaaaaaaaaaaaaaaaaaa"
CHANNEL_FEED = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL}"
BOT_CHECK_ERROR = ("yt-dlp failed (1): ERROR: [youtube] vid00000001: Sign in to confirm you’re not a bot. "
                   "Use --cookies-from-browser or --cookies for the authentication.")
STORED_WITH_DETAILS = {"https://www.youtube.com/watch?v=vid00000003": {"kind": "youtube_video"}}


def _details(video_id, **extra):
    """yt-dlp's details of a video, as much as a post reads."""
    return {"id": video_id, "title": f"Title {video_id}", "description": f"Description of {video_id}",
            "channel": "Example Channel", "channel_id": CHANNEL, "duration": 600, "upload_date": "20261206",
            "webpage_url": f"https://www.youtube.com/watch?v={video_id}", "language": "en",
            "thumbnails": [{"url": f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"}], **extra}


class YouTubeChannelFeedTests(unittest.TestCase):
    """0300: new videos come from the channel's public feed, which YouTube's bot check doesn't cover; yt-dlp only
    adds their details, and a video whose details fail is stored all the same."""

    def setUp(self):
        self.service = YouTubeService("postgresql:///unused")
        self.read = []      # addresses read over HTTP
        self.details = []   # videos whose details were asked
        self.pages = {CHANNEL_FEED: FEED}

        def fetch_text(url, timeout=None, max_bytes=None):
            self.read.append(url)
            if url not in self.pages:
                raise ValueError("HTTP Error 404: Not Found")
            return self.pages[url]

        self.service._fetch_text = fetch_text
        self.service._get_video_details = self._details_ok
        self.service._run_ytdlp_json = lambda args, timeout=None: self.fail(f"yt-dlp listing run: {args}")

    def _details_ok(self, video_id):
        self.details.append(video_id)
        return _details(video_id)

    def _bot_check(self, video_id):
        self.details.append(video_id)
        raise ValueError(BOT_CHECK_ERROR)

    def _stored(self, found):
        asked = []

        def stored(urls, keys):
            asked.append((list(urls), list(keys)))
            return {url: dict(found[url]) for url in urls if url in found}
        return stored, asked

    def test_the_feed_reads_as_its_videos_with_their_exact_times(self):
        videos = parse_feed(FEED)
        self.assertEqual([v["video_id"] for v in videos], ["vid00000001", "vid00000002", "vid00000003"])
        first = videos[0]
        self.assertEqual(first["published"], datetime(2026, 12, 6, 17, 0, 12, tzinfo=timezone.utc))
        self.assertEqual(first["title"], "What really happens in a factory…")
        self.assertEqual(first["description"], 'We went to a factory to see how it is made.\n\n'
                                               'Buy a "Circuit" series skin: https://example.com/skin & more')
        self.assertEqual((first["channel_id"], first["channel_title"], first["views"]),
                         (CHANNEL, "Example Channel", 203346))
        self.assertEqual(first["thumbnail"], "https://i2.ytimg.com/vi/vid00000001/hqdefault.jpg")
        self.assertEqual(videos[1]["description"], "", "a short with no description")
        with self.assertRaises(ValueError):
            parse_feed("<html>a consent page</html>")

    def test_a_bot_check_on_details_keeps_every_new_video_and_the_source_says_so(self):
        """The 2026-12-05 outage: every details call met the bot check and every video was skipped."""
        self.service._get_video_details = self._bot_check
        stored, _ = self._stored(STORED_WITH_DETAILS)

        result = self.service.fetch_live_posts(CHANNEL_FEED, 15, stored=stored)

        self.assertEqual([p["external_id"] for p in result], ["vid00000001", "vid00000002"],
                         "both new videos kept, the stored one not read again")
        self.assertEqual(self.details, ["vid00000001"], "no more details asked once YouTube refused one")
        first, short = result
        self.assertEqual((first["url"], first["platform"]), ("https://www.youtube.com/watch?v=vid00000001", "youtube"))
        self.assertEqual(short["url"], "https://www.youtube.com/watch?v=vid00000002",
                         "a short is stored at its watch address, as yt-dlp's webpage_url")
        self.assertEqual((first["date"], first["date_precision"]),
                         (datetime(2026, 12, 6, 17, 0, 12, tzinfo=timezone.utc), "exact"))
        self.assertEqual(first["title"], "What really happens in a factory…")
        self.assertTrue(first["content"].startswith("We went to a factory"), "the description is its text")
        self.assertEqual(short["content"], "A short one", "no description: the title")
        self.assertEqual(first["metadata"]["kind"], "youtube_video")
        self.assertEqual(first["metadata"]["details_missing"], "the bot check")
        self.assertIn("https://i2.ytimg.com/vi/vid00000001/hqdefault.jpg", first["media_urls"])
        self.assertIsNone(result.failure, "the feed was read and its videos kept: the fetch worked")
        self.assertIn("YouTube refuses this server the videos' details (the bot check): 2 videos kept", result.warning)
        self.assertEqual(result.recognised, {"youtube_details_refused": "the bot check"},
                         "kept on the source, where its notices say it")

    def test_details_add_the_transcript_and_keep_the_feeds_exact_time(self):
        stored, asked = self._stored(STORED_WITH_DETAILS)

        result = self.service.fetch_live_posts(CHANNEL_FEED, 15, stored=stored)

        self.assertEqual(self.details, ["vid00000001", "vid00000002"])
        self.assertEqual(asked[0][1], ["kind", "details_missing"])
        self.assertEqual(len(asked[0][0]), 3)
        self.assertIsNone(result.failure)
        self.assertIsNone(result.warning)
        first = result[0]
        self.assertEqual(first["date"], datetime(2026, 12, 6, 17, 0, 12, tzinfo=timezone.utc),
                         "the feed's time, not yt-dlp's upload day at 00:00")
        self.assertEqual(first["date_precision"], "exact")
        self.assertEqual((first["url"], first["external_id"], first["title"]),
                         ("https://www.youtube.com/watch?v=vid00000001", "vid00000001", "Title vid00000001"))
        self.assertNotIn("details_missing", first["metadata"])
        self.assertEqual(first["metadata"]["duration_seconds"], 600)

    def test_a_video_stored_without_details_gets_them_later_and_is_not_rewritten_while_refused(self):
        kept = {"https://www.youtube.com/watch?v=vid00000001": {"kind": "youtube_video",
                                                                "details_missing": "the bot check"},
                "https://www.youtube.com/watch?v=vid00000002": {"kind": "youtube_video",
                                                                "details_missing": "the bot check"},
                **STORED_WITH_DETAILS}
        stored, _ = self._stored(kept)
        self.service._get_video_details = self._bot_check
        refused = self.service.fetch_live_posts(CHANNEL_FEED, 15, stored=stored)
        self.assertEqual(list(refused), [], "nothing new to write while refused")
        self.assertIsNone(refused.failure, "an empty fetch, not a failing one")
        self.assertIn("the bot check", refused.warning)
        self.assertEqual(refused.recognised, {"youtube_details_refused": "the bot check"})

        self.service._get_video_details = self._details_ok
        self.details.clear()
        result = self.service.fetch_live_posts(CHANNEL_FEED, 15, stored=stored)
        self.assertEqual(self.details, ["vid00000001", "vid00000002"], "asked again while the feed lists them")
        self.assertEqual([p["external_id"] for p in result], ["vid00000001", "vid00000002"])
        self.assertTrue(all("details_missing" not in p["metadata"] for p in result))
        self.assertEqual(result.recognised, {"youtube_details_refused": None}, "answered again: the notice clears")

    def test_a_feed_that_fails_is_the_only_failing_fetch(self):
        self.pages.clear()
        with self.assertRaises(ValueError) as failed:
            self.service.fetch_live_posts(CHANNEL_FEED, 15)
        self.assertIn("404", str(failed.exception))
        self.assertEqual(self.details, [])

    def test_a_video_no_one_can_watch_yet_is_left_out_as_before(self):
        def details(video_id):
            if video_id == "vid00000001":
                raise ValueError("yt-dlp failed (1): ERROR: [youtube] vid00000001: Premieres in 3 hours")
            return _details(video_id)
        self.service._get_video_details = details

        result = self.service.fetch_live_posts(CHANNEL_FEED, 15)

        self.assertEqual([p["external_id"] for p in result], ["vid00000002", "vid00000003"])
        self.assertIsNone(result.failure)
        self.assertIn("1 videos left out: 1 not live yet", result.warning)

    def test_another_details_failure_keeps_the_video_with_a_warning(self):
        def details(video_id):
            if video_id == "vid00000002":
                raise ValueError("yt-dlp failed (1): ERROR: Sign in to confirm your age")
            return _details(video_id)
        self.service._get_video_details = details

        result = self.service.fetch_live_posts(CHANNEL_FEED, 15)

        self.assertEqual(len(result), 3)
        self.assertEqual(result[1]["metadata"]["details_missing"], "age restricted", "not the bot check")
        self.assertIsNone(result.failure)
        self.assertIn("1 videos kept without their details: 1 age restricted", result.warning)

    def test_a_handle_is_resolved_once_from_its_channel_page_and_kept(self):
        page = '<html><link rel="canonical" href="https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa"></html>'
        self.pages["https://www.youtube.com/@example"] = page

        first = self.service.fetch_live_posts("@example", 15)
        again = self.service.fetch_live_posts("@example", 15)
        known = YouTubeService("postgresql:///unused")
        known._fetch_text = self.service._fetch_text
        known._get_video_details = self._details_ok
        kept = known.fetch_live_posts("@example", 15, channel_id=CHANNEL)

        self.assertEqual(first.recognised, {"youtube_channel_id": CHANNEL, "youtube_details_refused": None},
                         "kept in the source's settings")
        self.assertEqual(kept.recognised, {"youtube_details_refused": None}, "the settings say the id already")
        self.assertEqual(self.read, ["https://www.youtube.com/@example", CHANNEL_FEED, CHANNEL_FEED, CHANNEL_FEED],
                         "the page is read once; a known id reads only the feed")
        self.assertEqual((len(first), len(again), len(kept)), (3, 3, 3))

    def test_a_channel_page_that_says_no_id_falls_back_to_the_listing(self):
        self.pages["https://www.youtube.com/@example"] = "<html>a consent page</html>"
        runs = []
        self.service._run_ytdlp_json = lambda args, timeout=None: runs.append(args) or {"channel_id": CHANNEL}

        self.assertEqual(self.service.feed_url("@example"), (CHANNEL_FEED, CHANNEL))
        self.assertEqual(runs[0][-1], "https://www.youtube.com/@example/videos")
        self.assertIn("--playlist-end", runs[0])

    def test_every_address_form_reads_its_feed(self):
        playlist = "https://www.youtube.com/feeds/videos.xml?playlist_id=PLabc123"
        self.assertEqual(self.service.feed_url(CHANNEL_FEED), (CHANNEL_FEED, None))
        self.assertEqual(self.service.feed_url(playlist), (playlist, None))
        self.assertEqual(self.service.feed_url(CHANNEL), (CHANNEL_FEED, None))
        self.assertEqual(self.service.feed_url(f"https://www.youtube.com/channel/{CHANNEL}/videos"), (CHANNEL_FEED, None))
        self.assertEqual(self.service.feed_url("https://www.youtube.com/playlist?list=PLabc123"), (playlist, None))
        self.assertEqual(self.read, [], "no address needed resolving")

    def test_a_wrong_handle_fails_its_test_read_with_a_404(self):
        self.service._run_ytdlp_json = lambda args, timeout=None: {"channel_id": "UCbbbbbbbbbbbbbbbbbbbbbb"}
        with self.assertRaises(ValueError) as failed:
            self.service.test_read_channel("@example")
        self.assertIn("404", str(failed.exception))
        self.service.test_read_channel(CHANNEL_FEED)   # a feed that reads is a source that can be added

    def test_a_video_from_yt_dlp_and_from_the_feed_is_one_post_key(self):
        """Already-stored videos (built from yt-dlp's details) are never stored twice from the feed."""
        from_details = self.service._post_from_details("vid00000002", _details("vid00000002"), CHANNEL_FEED)
        from_feed = feed_post(parse_feed(FEED)[1], CHANNEL_FEED, "the bot check")
        self.assertEqual((from_details["url"], from_details["external_id"]),
                         (from_feed["url"], from_feed["external_id"]))

    def test_an_archived_video_is_dated_to_the_second_when_yt_dlp_says(self):
        dated = self.service._post_from_details("vid00000009", _details("vid00000009", timestamp=1765040412),
                                                CHANNEL_FEED)
        undated = self.service._post_from_details("vid00000009", _details("vid00000009"), CHANNEL_FEED)
        self.assertEqual((dated["date"], dated["date_precision"]),
                         (datetime(2025, 12, 6, 17, 0, 12, tzinfo=timezone.utc), "exact"))
        self.assertEqual(undated["date"], datetime(2026, 12, 6, tzinfo=timezone.utc))
        self.assertNotIn("date_precision", undated, "the upload day alone: stored as a date")


class YouTubeKindFeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_kind_passes_the_kept_channel_id_and_the_stored_lookup(self):
        calls = []

        class Service:
            def fetch_live_posts(self, handle, limit, *, channel_id=None, stored=None):
                calls.append((handle, limit, channel_id, stored))
                return []

        lookup = object()
        kind = YouTubeKind(Service(), stored=lookup)
        await kind.fetch_latest({"handle_or_url": "@example", "platform": "youtube",
                                 "settings": {"youtube_channel_id": CHANNEL}}, 15)
        await kind.fetch_latest({"handle_or_url": "@other", "platform": "youtube", "settings": None}, 15)
        self.assertEqual(calls, [("@example", 15, CHANNEL, lookup), ("@other", 15, None, lookup)])


class _KeptSettings(RecordingInspectionRefresher):
    """The inspection port with `recognised`: what a fetch learned, merged into the source's settings."""

    def __init__(self, catalog):
        super().__init__()
        self.catalog = catalog
        self.merged = []

    async def recognised(self, source, settings):
        self.merged.append((source["id"], dict(settings)))
        for row in self.catalog.sources:
            if row["id"] == source["id"]:
                row["settings"] = {**(row.get("settings") or {}), **settings}


class YouTubeBotCheckRunTests(unittest.IsolatedAsyncioTestCase):
    """0300 review: a bot-checked fetch that kept its videos from the feed is a success for scheduling (no failure
    count, no backoff), and the refusal is told by a notice, once for the platform."""

    def _run_parts(self, sources, service):
        catalog = InMemorySourceCatalog(sources)
        state = InMemoryFetchStateStore()
        saver = InMemoryPostSaver()
        inspections = _KeptSettings(catalog)
        runner = IngestionRunner(catalog=catalog, state=state, saver=saver, inspections=inspections,
                                 registry=KindRegistry([YouTubeKind(service)]), gates=SpyFetchGates(),
                                 run_lock=FakeRunLock(),
                                 availability=lambda: Availability(ytdlp_enabled=True, telegram_credentials=False),
                                 clock=FixedClock(datetime(2026, 12, 7, 12, tzinfo=timezone.utc)), rand=lambda: 1.0)
        return runner, state, saver, inspections

    async def test_a_bot_checked_fetch_stores_its_videos_and_stays_healthy(self):
        service = YouTubeService("postgresql:///unused")
        service._fetch_text = lambda url, timeout=None, max_bytes=None: {
            CHANNEL_FEED: FEED, "https://www.youtube.com/@example": (
                '<link rel="canonical" href="https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa">')}[url]

        def bot_check(video_id):
            raise ValueError(BOT_CHECK_ERROR)
        service._get_video_details = bot_check
        source = {"id": "yt-1", "platform": "youtube", "handle_or_url": "@example", "enabled": True,
                  "post_count": 0, "settings": {"display_name": "@example", "fetch_delay_seconds": 0}}
        runner, state, saver, inspections = self._run_parts([source], service)

        report = await runner.run(FetchRequest(SourceSelector.all(), Trigger.SCHEDULER, force=True),
                                  progress=RecordingProgressSink())

        self.assertEqual(report.status, "success")
        self.assertEqual(saver.calls and len(saver.calls[0]), 3, "every video kept from the feed")
        row = state.rows["yt-1"]
        self.assertEqual((row.last_outcome, row.consecutive_failures, row.next_retry_at),
                         (OutcomeStatus.HEALTHY.value, 0, None), "no failure count, no backoff")
        self.assertIn("the bot check", state.outcomes[0].warning)
        self.assertEqual(inspections.merged, [("yt-1", {"youtube_channel_id": CHANNEL,
                                                        "youtube_details_refused": "the bot check"})],
                         "the resolved id and the refusal are kept on a successful fetch")

        kind = YouTubeKind(service)
        refused = {**source, "settings": {"youtube_details_refused": "the bot check"}}
        notice = _kind_reading_notice(kind, refused)
        self.assertIn("YouTube refuses this server the videos' details (the bot check)", notice)
        self.assertEqual(_kind_reading_notice(kind, refused, "platform_notice"), notice)
        self.assertIsNone(_kind_reading_notice(kind, {**source, "settings": {"youtube_details_refused": None}}))

    def test_needs_attention_says_it_once_for_the_platform(self):
        notice = ("YouTube refuses this server the videos' details (the bot check): new videos are kept from the "
                  "channel feeds without transcripts or chapters")
        rows = [{"source_id": f"yt-{i}", "display_name": f"channel {i}", "kind": "youtube_channel", "enabled": True,
                 "last_outcome": "healthy", "status": "ok", "platform_notice": notice if i < 4 else None}
                for i in range(5)]

        answer = build_attention(rows, now=datetime(2026, 12, 7, 12, tzinfo=timezone.utc))

        self.assertEqual([(i["kind"], i["level"], i["title"], i["detail"]) for i in answer["items"]],
                         [("platform", "act", notice, "4 of 5 youtube_channel sources")],
                         "one line, no source failing")


@requires_test_db
class YouTubeFeedPostsDbTests(unittest.TestCase):
    """A video kept from the feed without its details is one row, completed in place when its details come."""

    def setUp(self):
        self.url = db_url()
        self.repo = PostsRepository(self.url)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            self.source = insert_scratch_source(cur, platform="youtube")
            conn.commit()
        self.addCleanup(self._clean)
        self.video = uuid.uuid4().hex[:11]

    def _clean(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            conn.commit()

    def _save(self, post):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            saved = self.repo.upsert_post(cur, post, self.source)
            conn.commit()
            return saved

    def test_the_feed_post_and_its_details_are_one_row(self):
        listed = {**parse_feed(FEED)[0], "video_id": self.video}
        url = f"https://www.youtube.com/watch?v={self.video}"
        self._save(feed_post(listed, CHANNEL_FEED, "the bot check"))
        self.assertEqual(self.repo.stored_metadata([url, "https://example.com/none"], ["kind", "details_missing"]),
                         {url: {"kind": "youtube_video", "details_missing": "the bot check"}})

        service = YouTubeService(self.url)
        self._save(service._post_from_details(self.video, _details(self.video), CHANNEL_FEED, listed=listed))

        self.assertEqual(self.repo.stored_metadata([url], ["kind", "details_missing"]),
                         {url: {"kind": "youtube_video"}})
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*), max(published_at), max(published_precision), max(content) FROM posts "
                        "WHERE source_id = %s", (self.source,))
            count, published, precision, content = cur.fetchone()
        self.assertEqual((count, published, precision),
                         (1, datetime(2026, 12, 6, 17, 0, 12, tzinfo=timezone.utc), "exact"))
        self.assertEqual(content, f"Description of {self.video}")


if __name__ == "__main__":
    unittest.main()
