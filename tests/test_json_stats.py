"""Per-search counters when a collector is reused for JSON exports."""

import json
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock, Mock

import pytest

from meta_ads_collector import COLLECTION_STARTED, DeduplicationTracker, FilterConfig, MetaAdsCollector, MetaAdsError
from meta_ads_collector.async_collector import AsyncMetaAdsCollector


@pytest.mark.asyncio
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
async def test_reused_collector_reports_only_the_current_json_search(tmp_path, asynchronous):
    async with AsyncExitStack() as stack:
        if asynchronous:
            collector = await stack.enter_async_context(AsyncMetaAdsCollector())
        else:
            collector = stack.enter_context(MetaAdsCollector())

        first = {"ads": [
            {"ad_archive_id": "1"},
            {"ad_archive_id": "1"},
            {"ad_archive_id": "2", "impressions": {"lower_bound": 1, "upper_bound": 2}},
            {"ad_archive_id": "3"},
        ]}
        second = {"ads": [{"ad_archive_id": "4"}]}
        fetch = AsyncMock if asynchronous else Mock
        collector.client.search_ads = fetch(side_effect=[MetaAdsError("fixture"), (first, None), (second, None)])
        starts = []
        collector.event_emitter.on(COLLECTION_STARTED, lambda _: starts.append(collector.get_stats()))
        tracker = DeduplicationTracker(mode="memory")
        path = tmp_path / "ads.json"

        async def export(**kwargs):
            result = collector.collect_to_json(
                str(path), query="fixture", filter_config=FilterConfig(min_impressions=10),
                dedup_tracker=tracker, **kwargs,
            )
            return await result if asynchronous else result

        with pytest.raises(MetaAdsError, match="fixture"):
            await export()
        assert collector.get_stats()["errors"] == 1
        assert await export() == 2
        stats = collector.get_stats()
        assert stats["duplicates_skipped"] == stats["filtered_out"] == 1
        assert stats["errors"] == 0

        for count in (1, 0):
            assert await export(max_results=count) == count
            data = json.loads(path.read_text(encoding="utf-8"))
            assert len(data["ads"]) == data["metadata"]["total_count"] == count
            stats = collector.get_stats()
            assert stats["requests_made"] == stats["pages_fetched"] == stats["ads_collected"] == count
            assert stats["errors"] == stats["duplicates_skipped"] == stats["filtered_out"] == 0
            assert stats["end_time"] >= stats["start_time"]
            if asynchronous:
                assert "stats" not in data["metadata"]
            else:
                saved = data["metadata"]["stats"]
                assert saved["ads_collected"] == saved["pages_fetched"] == saved["requests_made"] == count
                assert saved["errors"] == saved["duplicates_skipped"] == saved["filtered_out"] == 0
                assert saved["end_time"] == stats["end_time"].isoformat()

        assert len(starts) == 4
        assert all(s["end_time"] is None and "duration_seconds" not in s and s["ads_collected"] == 0 for s in starts)
        assert collector.client.search_ads.call_count == 3
        assert tracker.count() == 3
