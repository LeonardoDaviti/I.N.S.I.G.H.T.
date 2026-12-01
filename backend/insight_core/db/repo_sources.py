"""SQL for the sources table: listing, adding, removing (remembered), switching, settings merged with the
platform defaults."""
import json
import uuid
import psycopg
from psycopg import Cursor
from typing import List, Dict, Any, Optional, Tuple

from insight_core.utils.json_safe import json_safe
from insight_core.logs.core.logger_config import get_component_logger
from insight_core.db.repo_stories import StoriesRepository

class SourcesRepository:
    """Database access layer for sources table."""
    
    def __init__(self, db_url: str):
        self.db_url = db_url
        self.logger = get_component_logger("repo_sources")
    
    def get_all_sources(self, cur: Cursor) -> List[Dict[str, Any]]:
        query = """
            SELECT id, platform, handle_or_url, enabled, created_at, updated_at, in_main_digest
            FROM sources
            ORDER BY platform, handle_or_url
        """
        cur.execute(query)
        rows = cur.fetchall()
        
        sources = []
        for row in rows:
            sources.append({
                "id": str(row[0]),
                "platform": row[1],
                "handle_or_url": row[2],
                "enabled": row[3],
                "created_at": row[4],
                "updated_at": row[5],
                "in_main_digest": row[6],
            })
        
        self.logger.debug(f"Retrieved {len(sources)} sources")
        return sources

    def get_source_by_id(self, cur: Cursor, source_id: str) -> Optional[Dict[str, Any]]:
        query = """
            SELECT id, platform, handle_or_url, enabled, settings, created_at, updated_at
            FROM sources
            WHERE id = %s
        """
        cur.execute(query, (source_id,))
        row = cur.fetchone()

        if not row:
            return None

        return {
            "id": str(row[0]),
            "platform": row[1],
            "handle_or_url": row[2],
            "enabled": row[3],
            "settings": row[4] or {},
            "created_at": row[5],
            "updated_at": row[6],
        }
    
    def update_enabled(self, cur: Cursor, source_id: str, enabled: bool) -> bool:
        query = """
            UPDATE sources
            SET enabled = %s, updated_at = now()
            WHERE id = %s
            RETURNING id
        """
        cur.execute(query, (enabled, source_id))
        row = cur.fetchone()
        
        if row:
            self.logger.debug(f"Updated source {source_id} → enabled={enabled}")
            return True
        else:
            self.logger.warning(f"Source {source_id} not found")
            return False
    
    def followed_subreddits(self) -> set:
        """followed_subreddits_in on a connection of its own."""
        from insight_core.db import database as db
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            return self.followed_subreddits_in(cur)

    @staticmethod
    def followed_subreddits_in(cur: Cursor) -> set:
        """The subreddits a source follows (any Reddit source but the home feed, switched off too: it stays
        followed), their names lower case (0293: a home-feed post of one is that subreddit's post; Discover never
        suggests one)."""
        from insight_core.ingestion.kinds.reddit import FEED_SETTING, subreddit_name
        cur.execute("""SELECT handle_or_url FROM sources
                        WHERE (platform = 'reddit' OR handle_or_url ~* '(^|//)([a-z]+\\.)?reddit\\.com/r/'
                               OR handle_or_url ~* '^r/')
                          AND COALESCE(settings ->> %s, '') <> 'home'""", (FEED_SETTING,))
        return {subreddit_name(row[0]).lower() for row in cur.fetchall() if subreddit_name(row[0])}

    @staticmethod
    def session_sources_in(cur: Cursor, site: str) -> List[str]:
        """The enabled sources read through a browser session site (0293: "reddit": every subreddit source and the
        home feed), by id."""
        if site != "reddit":
            return []
        cur.execute("""SELECT id::text FROM sources
                        WHERE enabled AND (platform = 'reddit' OR handle_or_url ~* '(^|//)([a-z]+\\.)?reddit\\.com/r/'
                                           OR handle_or_url ~* '^r/')
                        ORDER BY id""")
        return [row[0] for row in cur.fetchall()]

    def insert_source(self, cur: Cursor, platform: str, handle: str, *, in_main_digest: bool = True) -> str:
        query = """
            INSERT INTO sources (platform, handle_or_url, enabled, in_main_digest)
            VALUES (%s, %s, TRUE, %s)
            RETURNING id
        """
        cur.execute(query, (platform, handle, in_main_digest))
        row = cur.fetchone()
        source_id = str(row[0])
        self.forget_removed(cur, platform, handle)   # added again: an import may keep it now
        
        self.logger.info(f"Inserted source: {platform}/{handle} → {source_id}")
        return source_id
    
    def delete_source(self, cur: Cursor, source_id: str) -> bool:
        """Delete source (cascade deletes posts). A removed source is never suggested again, and an import never
        adds it back (remember_removed)."""
        StoriesRepository().hide_removed_source(cur, source_id)
        query = "DELETE FROM sources WHERE id = %s RETURNING platform, handle_or_url"
        cur.execute(query, (source_id,))
        row = cur.fetchone()

        if row:
            self.remember_removed(cur, row[0], row[1])
            self.logger.info(f"Deleted source: {source_id}")
            return True
        else:
            self.logger.warning(f"Source {source_id} not found")
            return False

    @staticmethod
    def remember_removed(cur: Cursor, platform: str, handle: str) -> None:
        """An address no source has any more (removed, or switched away from): an import never adds it back.
        Removed again: the latest time."""
        cur.execute("""
            INSERT INTO removed_sources (platform, handle_or_url) VALUES (%s, %s)
            ON CONFLICT (platform, handle_or_url) DO UPDATE SET removed_at = now()
        """, (platform, handle))

    @staticmethod
    def forget_removed(cur: Cursor, platform: str, handle: str) -> None:
        cur.execute("DELETE FROM removed_sources WHERE platform = %s AND handle_or_url = %s", (platform, handle))

    @staticmethod
    def removed(cur: Cursor) -> Dict[Tuple[str, str], Any]:
        """{(platform, handle_or_url): removed_at} of every remembered address."""
        cur.execute("SELECT platform, handle_or_url, removed_at FROM removed_sources")
        return {(platform, handle): at for platform, handle, at in cur.fetchall()}

    def set_address(self, cur: Cursor, source_id: str, handle: str,
                    page_watch: Optional[Dict[str, Any]]) -> bool:
        """A new handle_or_url, and settings.page_watch set (page_watch given) or removed (None): the source's id,
        name, tracks and posts stay. False when there is no such source; UniqueViolation when the address is
        already another source."""
        cur.execute(
            """
            UPDATE sources
               SET handle_or_url = %s,
                   settings = CASE WHEN %s::jsonb IS NULL THEN COALESCE(settings, '{}'::jsonb) - 'page_watch'
                                   ELSE COALESCE(settings, '{}'::jsonb) || jsonb_build_object('page_watch', %s::jsonb) END,
                   updated_at = now()
             WHERE id = %s
            RETURNING id
            """,
            (handle, *(2 * [None if page_watch is None else json.dumps(page_watch)]), source_id),
        )
        return cur.fetchone() is not None

    def get_sources_with_post_counts(self, cur: Cursor) -> List[Dict[str, Any]]:
        """All sources with post_count and the cadence columns cadence_stats reads."""
        query = """
            SELECT
                s.id,
                s.platform,
                s.handle_or_url,
                s.enabled,
                s.created_at,
                s.updated_at,
                ps.post_count,
                s.mean_gap_seconds,
                s.cadence_sample_size,
                s.cadence_tier,
                s.fetch_interval_hours_override,
                s.in_main_digest
            FROM sources s
            JOIN ({stats}) ps ON ps.source_id = s.id
            ORDER BY s.platform, s.handle_or_url
        """
        # each source's kept post count (repo_post_stats), not a count of every post per request
        from insight_core.db.repo_post_stats import stats_sql
        cur.execute(query.format(stats=stats_sql()))
        rows = cur.fetchall()
        
        sources = []
        for row in rows:
            sources.append({
                "id": str(row[0]),
                "platform": row[1],
                "handle_or_url": row[2],
                "enabled": row[3],
                "created_at": row[4],
                "updated_at": row[5],
                "post_count": row[6],
                "mean_gap_seconds": row[7],
                "cadence_sample_size": row[8],
                "cadence_tier": row[9],
                "fetch_interval_hours_override": row[10],
                "in_main_digest": row[11],
            })
        
        self.logger.debug(f"Retrieved {len(sources)} sources with post counts")
        return sources
    
    _INGESTION_SELECT = """
        SELECT s.id, s.platform, s.handle_or_url, s.enabled, s.in_main_digest, s.settings,
               (SELECT count(*) FROM posts p WHERE p.source_id = s.id) AS post_count,
               s.mean_gap_seconds, s.cadence_sample_size, s.cadence_tier,
               s.fetch_interval_hours_override
        FROM sources s
    """
    # A source never read yet (selector "new"): enabled, never tried, and no run decided anything for it but to read
    # it (a first read waiting on its host's share of a run still is new; one its kind can't read now is not).
    NEVER_READ_SQL = """s.enabled AND NOT EXISTS (
        SELECT 1 FROM source_fetch_state f WHERE f.source_id = s.id
           AND (f.last_attempt_at IS NOT NULL
                OR f.last_decision_kind NOT IN ('fetch_new_source', 'fetch_due', 'skip_host_busy')))"""

    def has_never_read(self, cur: Cursor) -> bool:
        """Whether an enabled source waits for its first read (NEVER_READ_SQL): one indexed look."""
        cur.execute(f"SELECT EXISTS (SELECT 1 FROM sources s WHERE {self.NEVER_READ_SQL})")
        return bool(cur.fetchone()[0])

    def load_for_ingestion(self, cur: Cursor, selector_kind: str, selector_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """The sources a fetch request targets, in one query (the ingestion SourceCatalog).

        all / folder: enabled sources only. source: that source even when disabled (fetch-now is explicit). new: the
        enabled sources never read yet (NEVER_READ_SQL).
        Settings come back merged with the platform defaults, with post_count and the cadence columns.
        """
        if selector_kind == "all":
            cur.execute(self._INGESTION_SELECT + " WHERE s.enabled ORDER BY s.platform, s.handle_or_url")
        elif selector_kind == "folder":
            cur.execute(
                self._INGESTION_SELECT
                + " WHERE s.enabled AND s.id IN (SELECT source_id FROM source_folders WHERE folder_id = %s::uuid)"
                + " ORDER BY s.platform, s.handle_or_url",
                (selector_id,),
            )
        elif selector_kind == "source":
            cur.execute(self._INGESTION_SELECT + " WHERE s.id = %s::uuid", (selector_id,))
        elif selector_kind == "new":
            cur.execute(self._INGESTION_SELECT + f" WHERE {self.NEVER_READ_SQL} ORDER BY s.platform, s.handle_or_url")
        else:
            raise ValueError(f"Unknown source selector {selector_kind!r}")
        return [
            {
                "id": str(row[0]),
                "platform": row[1],
                "handle_or_url": row[2],
                "enabled": row[3],
                "in_main_digest": row[4],
                "settings": self.merge_with_defaults(row[1], row[5]),
                "post_count": int(row[6] or 0),
                "mean_gap_seconds": row[7],
                "cadence_sample_size": row[8],
                "cadence_tier": row[9],
                "fetch_interval_hours_override": row[10],
            }
            for row in cur.fetchall()
        ]

    def get_source_with_settings(self, cur: Cursor, source_id: str) -> Optional[Dict[str, Any]]:
        """One source's row with its settings merged over the defaults (get_source_settings), or None."""
        try:
            uuid.UUID(str(source_id))
        except ValueError:
            return None
        cur.execute("""SELECT id, platform, handle_or_url, enabled, created_at, updated_at, in_main_digest, settings
                         FROM sources WHERE id = %s""", (str(source_id),))
        row = cur.fetchone()
        if not row:
            return None
        return {"id": str(row[0]), "platform": row[1], "handle_or_url": row[2], "enabled": row[3],
                "created_at": row[4], "updated_at": row[5], "in_main_digest": row[6],
                "settings": self.merge_with_defaults(row[1], row[7])}

    def get_source_settings(self, cur: Cursor, source_id: str) -> Dict[str, Any]:
        """A source's settings: its overrides over the platform defaults."""
        query = """
            SELECT s.platform, s.settings
            FROM sources s
            WHERE s.id = %s
        """
        cur.execute(query, (source_id,))
        row = cur.fetchone()
        
        if not row:
            self.logger.warning(f"Source {source_id} not found")
            return {}
        
        merged = self.merge_with_defaults(row[0], row[1])
        self.logger.debug(f"Merged settings for source {source_id}: {merged}")
        return merged

    def listed_settings(self, cur: Cursor) -> Dict[str, Dict[str, Any]]:
        """Every source's settings as the list shows them: merged with the defaults, in one query, without the
        archive's history and the checkpoint's resume lists (left out in the query, never read; the row keeps
        them). The list reads the checkpoint's counts only."""
        cur.execute("SELECT id, platform, settings #- '{archive,history}' #- '{archive,checkpoint,urls}' "
                    "#- '{archive,checkpoint,ladder}' FROM sources")
        out = {}
        for source_id, platform, settings in cur.fetchall():
            merged = self.merge_with_defaults(platform, settings)
            merged.get("archive", {}).pop("history", None)   # nor the default's empty list: the list doesn't say
            out[str(source_id)] = merged
        return out

    def merge_with_defaults(self, platform: str, source_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """A source's stored settings over its platform defaults (and the archive defaults)."""
        source_settings = source_settings or {}
        defaults = {
            **self._platform_defaults(platform),
            "archive": {
                "status": "not_archived",
                "stored_posts": 0,
                "available_posts": None,
                "first_post_date": None,
                "last_archived_at": None,
                "last_live_fetch_at": None,
                "source_type": None,
                "rate_limit": {},
                "checkpoint": None,
                "resume_ready": False,
                "history": [],
            },
        }

        return self._deep_merge_dicts(defaults, source_settings)

    def name_if_unnamed(self, cur: Cursor, source_id: str, name: str) -> bool:
        """Its own name for a source that has none: the UPDATE's WHERE is the guard, so a name the owner set is
        never written over. True when it was named."""
        cur.execute(
            """
            UPDATE sources
               SET settings = COALESCE(settings, '{}'::jsonb) || jsonb_build_object('display_name', %s::text),
                   updated_at = now()
             WHERE id = %s::uuid AND COALESCE(btrim(settings->>'display_name'), '') = ''
            """,
            (name, str(source_id)),
        )
        return (cur.rowcount or 0) > 0

    def merge_source_settings(self, cur: Cursor, source_id: str, settings: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Merge new settings into the stored JSONB and persist it; None when the source does not exist."""
        # FOR UPDATE: without the row lock two concurrent merges read the old JSONB and the second drops the
        # first's keys.
        cur.execute("SELECT settings FROM sources WHERE id = %s FOR UPDATE", (source_id,))
        locked = cur.fetchone()
        if not locked:
            self.logger.warning(f"Source {source_id} not found")
            return None

        current_settings = locked[0] or {}
        merged_settings = self._deep_merge_dicts(current_settings, settings)

        query = """
            UPDATE sources
            SET settings = %s, updated_at = now()
            WHERE id = %s
            RETURNING id
        """
        json_safe_settings = json_safe(merged_settings)
        cur.execute(query, (json.dumps(json_safe_settings), source_id))
        row = cur.fetchone()

        if not row:
            self.logger.warning(f"Source {source_id} not found")
            return None

        self.logger.info(f"Updated settings for source {source_id}")
        return json_safe_settings

    def set_in_main_digest(self, cur: Cursor, source_id: str, in_main_digest: bool) -> bool:
        """Include or exclude one source from the main daily/weekly digests."""
        cur.execute(
            "UPDATE sources SET in_main_digest = %s WHERE id = %s RETURNING id",
            (in_main_digest, source_id),
        )
        return cur.fetchone() is not None

    def set_in_main_digest_for_folder(self, cur: Cursor, folder_id: str, in_main_digest: bool) -> int:
        """Apply the digest switch to every source in a folder (a track's toggle). Returns rows changed. The
        authority stays on sources, so a source shared with a normal folder keeps exactly one answer.
        """
        cur.execute(
            """
            UPDATE sources SET in_main_digest = %s
            WHERE id IN (SELECT source_id FROM source_folders WHERE folder_id = %s)
            """,
            (in_main_digest, folder_id),
        )
        return cur.rowcount or 0

    def update_source_settings(self, cur: Cursor, source_id: str, settings: Dict[str, Any]) -> bool:
        """Merge `settings` into a source's settings. False if the source is not found."""
        merged = self.merge_source_settings(cur, source_id, settings)
        return merged is not None

    def _deep_merge_dicts(self, base: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
        """Merge nested dictionaries without clobbering existing archive metadata."""
        merged = dict(base)

        for key, value in updates.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = self._deep_merge_dicts(merged[key], value)
            else:
                merged[key] = value

        return merged

    def _platform_defaults(self, platform: str) -> Dict[str, Any]:
        defaults_by_platform = {
            "rss": {
                "fetch_delay_seconds": 1,
                "priority": 999,
                "max_posts_per_fetch": 20,
            },
            "reddit": {
                "fetch_delay_seconds": 2,
                "priority": 999,
                "max_posts_per_fetch": 25,
            },
            "youtube": {
                "fetch_delay_seconds": 2,
                "priority": 999,
                "max_posts_per_fetch": 5,
            },
            "telegram": {
                "fetch_delay_seconds": 2,
                "priority": 999,
                "max_posts_per_fetch": 20,
            },
        }
        return defaults_by_platform.get(
            platform,
            {
                "fetch_delay_seconds": 1,
                "priority": 999,
                "max_posts_per_fetch": 20,
            },
        )
    
