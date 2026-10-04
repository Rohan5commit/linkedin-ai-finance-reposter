from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import main  # noqa: E402


class CadenceFallbackTests(unittest.TestCase):
    def test_publish_direct_repost_reports_no_unused_candidates_for_duplicate_only_run(self) -> None:
        candidate = main.RepostCandidate(
            title="Recent AI finance post",
            url="https://www.linkedin.com/posts/example_activity-7468246599257796608-test",
            source="test",
            topic="ai-finance",
            score=10.0,
            parent_urn_candidates=["urn:li:share:7468246599257796608"],
        )

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "main.discover_parent_urn_candidates_from_page", return_value=([], "")
        ), patch("main.post_direct_reshare") as post_direct, patch(
            "main.post_direct_reshare_via_ugc"
        ) as post_ugc:
            result = main.publish_direct_repost(
                [candidate],
                token="token",
                person_urn="urn:li:person:test",
                recent_parent_urns=["urn:li:share:7468246599257796608"],
                cooldown_posts=120,
                history_file_path=str(Path(temp_dir) / "history.json"),
            )

        self.assertEqual(result, main.DIRECT_REPOST_NO_UNUSED_CANDIDATES)
        post_direct.assert_not_called()
        post_ugc.assert_not_called()

    def test_article_flow_relaxes_history_when_cooldown_filters_every_candidate(self) -> None:
        candidate = main.ArticleCandidate(
            title="AI startup raises new funding",
            url="https://example.com/story?utm_source=test",
            source="Example News",
            summary_hint="The company announced a new funding round for AI products.",
            published_at=datetime.now(timezone.utc),
            topic="ai-finance",
            score=50.0,
            preview_image_url="https://example.com/image.jpg",
        )
        history_key = main.normalize_article_url_for_history(candidate.url)

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "main.collect_candidates", return_value=[candidate]
        ), patch("main.build_post", return_value="Generated post"), patch(
            "main.choose_length_profile", return_value=main.SHORT_PROFILE
        ):
            history_file = Path(temp_dir) / "article_history.json"
            main.save_article_history(str(history_file), [history_key], 10)
            result = main.run_article_post_flow(
                is_dry_run=True,
                article_history_file=str(history_file),
                article_history_max_entries=10,
                article_cooldown_posts=10,
            )

        self.assertEqual(result, 0)

    def test_main_falls_back_to_article_when_all_direct_reposts_are_duplicates(self) -> None:
        fresh_candidate = main.RepostCandidate(
            title="Fresh AI finance repost",
            url="https://www.linkedin.com/posts/example_activity-7468246599257796608-test",
            source="test",
            topic="ai-finance",
            score=10.0,
            parent_urn_candidates=["urn:li:share:7468246599257796608"],
            inferred_created_at=datetime.now(timezone.utc),
        )

        with patch.dict(
            "main.os.environ",
            {
                "LINKEDIN_TOKEN": "token",
                "LINKEDIN_PERSON_URN": "urn:li:person:test",
                "RANDOMIZE_WEEKLY_RUN_DAYS": "false",
                "LINKEDIN_DIRECT_REPOST_ONLY": "true",
                "DIRECT_REPOST_ARTICLE_FALLBACK": "true",
            },
            clear=True,
        ), patch("main.load_dotenv"), patch(
            "main.fetch_linkedin_repost_candidates", return_value=[fresh_candidate]
        ), patch("main.filter_repost_candidates_by_freshness", return_value=[fresh_candidate]), patch(
            "main.load_repost_history", return_value=[]
        ), patch("main.prioritize_repost_candidates_for_run", return_value=[fresh_candidate]), patch(
            "main.publish_direct_repost", return_value=main.DIRECT_REPOST_NO_UNUSED_CANDIDATES
        ), patch("main.check_linkedin_token_health", return_value="token"), patch(
            "main.run_article_post_flow", return_value=0
        ) as article_flow, patch(
            "sys.argv", ["main.py"]
        ):
            result = main.main()

        self.assertEqual(result, 0)
        article_flow.assert_called_once()


class MonthlyScheduleGateTests(unittest.TestCase):
    SEED = "Rohan5commit/linkedin-ai-finance-reposter"
    NOT_BEFORE = date(2026, 10, 30)

    @staticmethod
    def _october_day(weekday: int) -> datetime:
        for day in range(1, 8):
            dt = datetime(2026, 10, day, 9, 0, tzinfo=timezone.utc)
            if dt.weekday() == weekday:
                return dt
        raise AssertionError("no October day matches weekday")

    def test_monthly_window_key_format_and_boundaries(self) -> None:
        self.assertEqual(main.monthly_window_key(datetime(2026, 10, 1, tzinfo=timezone.utc)), "2026-M10")
        self.assertEqual(main.monthly_window_key(datetime(2026, 12, 31, tzinfo=timezone.utc)), "2026-M12")

    def test_legacy_marker_is_ignored(self) -> None:
        self.assertIsNone(main.normalize_post_window_marker("2026-B20"))
        self.assertIsNone(main.normalize_post_window_marker(None))
        self.assertIsNone(main.normalize_post_window_marker(""))
        self.assertEqual(main.normalize_post_window_marker("2026-M10"), "2026-M10")

    def test_selected_day_allows_then_marker_blocks_same_month(self) -> None:
        selected_weekday = main.monthly_random_run_days(self.SEED, datetime(2026, 10, 1, tzinfo=timezone.utc))[0]
        selected_day = self._october_day(selected_weekday)
        self.assertTrue(
            main.schedule_gate_decision(selected_day, self.SEED, None, 2, None),
            "selected day must be allowed when no floor or marker applies",
        )
        self.assertFalse(
            main.schedule_gate_decision(selected_day, self.SEED, "2026-M10", 2, None),
            "same-month marker must block a second post",
        )

    def test_legacy_marker_does_not_block_new_monthly_format(self) -> None:
        selected_weekday = main.monthly_random_run_days(self.SEED, datetime(2026, 10, 1, tzinfo=timezone.utc))[0]
        selected_day = self._october_day(selected_weekday)
        self.assertTrue(
            main.schedule_gate_decision(selected_day, self.SEED, "2026-B20", 2, None),
            "stale legacy marker must be ignored",
        )

    def test_not_before_floor_blocks_selected_day_until_kickoff(self) -> None:
        selected_weekday = main.monthly_random_run_days(self.SEED, datetime(2026, 10, 1, tzinfo=timezone.utc))[0]
        selected_day = self._october_day(selected_weekday)
        self.assertFalse(
            main.schedule_gate_decision(selected_day, self.SEED, None, 2, self.NOT_BEFORE),
            "POST_NOT_BEFORE must block even the selected day before the floor",
        )
        self.assertFalse(
            main.schedule_gate_decision(datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc), self.SEED, None, 2, self.NOT_BEFORE),
            "any pre-floor day must be blocked",
        )

    def test_kickoff_day_fires_regardless_of_weekday(self) -> None:
        kickoff = datetime(2026, 10, 30, 9, 0, tzinfo=timezone.utc)
        self.assertNotIn(
            kickoff.weekday(),
            main.monthly_random_run_days(self.SEED, kickoff),
            "sanity: kickoff date is off the selected weekday",
        )
        self.assertTrue(
            main.schedule_gate_decision(kickoff, self.SEED, None, 2, self.NOT_BEFORE),
            "POST_NOT_BEFORE exact day must attempt a post even off the selected weekday",
        )
        self.assertFalse(
            main.schedule_gate_decision(kickoff, self.SEED, "2026-M10", 2, self.NOT_BEFORE),
            "kickoff must still respect an existing month marker",
        )

    def test_retry_never_crosses_month_boundary(self) -> None:
        november_first = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
        retry_seed = None
        days_since = 0
        for candidate in range(500):
            seed = f"gate-test-{candidate}"
            first_day = main.monthly_random_run_days(seed, november_first)[0]
            days_since = (november_first.weekday() - first_day) % 7
            if 1 <= days_since <= 2:
                retry_seed = seed
                break
        self.assertIsNotNone(retry_seed, "expected a seed whose November retry wraps onto Nov 1")
        retry_origin = november_first - timedelta(days=days_since)
        self.assertNotEqual(main.monthly_window_key(retry_origin), main.monthly_window_key(november_first))
        self.assertFalse(
            main.schedule_gate_decision(november_first, retry_seed, None, 2, None),
            "a retry whose origin lies in the previous month must be rejected",
        )

    def test_parse_post_not_before_env(self) -> None:
        with patch.dict("main.os.environ", {"POST_NOT_BEFORE": "2026-10-30"}, clear=False):
            self.assertEqual(main.parse_post_not_before_env(), date(2026, 10, 30))
        with patch.dict("main.os.environ", {"POST_NOT_BEFORE": "not-a-date"}, clear=False):
            self.assertIsNone(main.parse_post_not_before_env())
        with patch.dict("main.os.environ", {"POST_NOT_BEFORE": ""}, clear=False):
            self.assertIsNone(main.parse_post_not_before_env())


class EnglishOnlyTests(unittest.TestCase):
    def test_rejects_foreign_language_titles(self) -> None:
        self.assertFalse(main.is_probably_english("alessandrobolla openai rallenta per la sicurezza anthropic"))
        self.assertFalse(main.is_probably_english("OpenAI presenta nuevas funciones para desarrolladores"))
        self.assertFalse(main.is_probably_english("Bundesbank wird Zinserhoehungen nicht pruefen"))
        self.assertFalse(main.is_probably_english("इंडेक्स आज गिरा"))

    def test_rejects_url_compound_spanish(self) -> None:
        self.assertFalse(
            main.is_probably_english("luis oria seidel 301a758a fintech inclusiónfinanciera ai")
        )
        self.assertFalse(
            main.is_probably_english("luis oria seidel 301a758a fintech inclusi%C3%B3nfinanciera ai")
        )

    def test_accepts_english_titles(self) -> None:
        self.assertTrue(main.is_probably_english("OpenAI announces new model for financial analysis"))
        self.assertTrue(main.is_probably_english("Nvidia beats estimates, shares surge after hours"))
        self.assertTrue(main.is_probably_english("Fed's per-share results top LA estimates, shares surge"))
        self.assertTrue(main.is_probably_english("Anthropic and JPMorgan expand AI partnership"))

    def test_english_presentation_titles_not_rejected(self) -> None:
        self.assertTrue(main.is_probably_english("Banks share Q3 investor presentation for AI strategy"))
        self.assertTrue(main.is_probably_english("OpenAI presentation details enterprise rollout"))


class LocaleAndTitleTests(unittest.TestCase):
    def test_country_locale_detection(self) -> None:
        self.assertTrue(main.is_non_english_linkedin_locale("https://es.linkedin.com/posts/x_activity-1-a"))
        self.assertTrue(main.is_non_english_linkedin_locale("https://br.linkedin.com/posts/x_activity-1-a"))
        self.assertFalse(main.is_non_english_linkedin_locale("https://www.linkedin.com/posts/x_activity-1-a"))
        self.assertFalse(main.is_non_english_linkedin_locale("https://linkedin.com/posts/x_activity-1-a"))
        self.assertFalse(main.is_non_english_linkedin_locale("https://example.com/x"))

    def test_title_builder_decodes_percent_encoding(self) -> None:
        url = (
            "https://www.linkedin.com/posts/someone_fintech-inclusi%C3%B3nfinanciera-ai-"
            "activity-7510621147919642625-PMVj"
        )
        title = main.build_title_from_linkedin_post_url(url)
        self.assertIn("inclusiónfinanciera", title)
        self.assertFalse(main.is_probably_english(title))

    def test_discovery_skips_country_locale_urls(self) -> None:
        ddg_html = (
            '<a href="https://es.linkedin.com/posts/someone_fintech-inclusi%C3%B3nfinanciera-ai-'
            'activity-7510621147919642625-PMVj">result</a>'
        )
        with patch("main.fetch_duckduckgo_results_html", return_value=ddg_html), patch(
            "main.FALLBACK_LINKEDIN_POST_URLS", new=[]
        ), patch("main.collect_candidates", return_value=[]):
            candidates = main.fetch_linkedin_repost_candidates()
        self.assertEqual(candidates, [])


class TopicTierTests(unittest.TestCase):
    @staticmethod
    def _candidate(title: str) -> main.RepostCandidate:
        return main.RepostCandidate(
            title=title,
            url="https://www.linkedin.com/posts/example_activity-7468246599257796608-test",
            source="test",
            topic="ai-finance",
            score=10.0,
            parent_urn_candidates=["urn:li:share:7468246599257796608"],
        )

    def test_prefers_news_event_candidates_over_topic_only(self) -> None:
        news_event = self._candidate("OpenAI announces new model for banks")
        topic_only = self._candidate("AI finance platforms compared")
        result = main.apply_topic_tier([topic_only, news_event])
        self.assertEqual([c.title for c in result], [news_event.title])

    def test_falls_back_to_strong_topic_only_when_no_event(self) -> None:
        topic_only = self._candidate("AI finance platforms compared")
        result = main.apply_topic_tier([topic_only])
        self.assertEqual([c.title for c in result], [topic_only.title])

    def test_returns_empty_when_nothing_qualifies(self) -> None:
        weak = self._candidate("Weekly stock tips newsletter roundup")
        self.assertEqual(main.apply_topic_tier([weak]), [])
        self.assertEqual(main.apply_topic_tier([]), [])


if __name__ == "__main__":
    unittest.main()
