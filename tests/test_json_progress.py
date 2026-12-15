"""JSON export progress uses the existing search callback contract."""

import json
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock, Mock, call

import pytest

from meta_ads_collector import DeduplicationTracker, FilterConfig, MetaAdsCollector
from meta_ads_collector.async_collector import AsyncMetaAdsCollector
from meta_ads_collector.constants import AD_TYPE_ALL, SEARCH_KEYWORD, SORT_IMPRESSIONS, STATUS_ACTIVE


@pytest.fixture(params=["sync", "async"])
async def collector(request):
    page = {"ads": [
        {"ad_archive_id": "1", "impressions": {"lower_bound": 1, "upper_bound": 2}},
        {"ad_archive_id": "2"},
        {"ad_archive_id": "2"},
        {"ad_archive_id": "3"},
    ]}
    async with AsyncExitStack() as stack:
        if request.param == "async":
            instance = await stack.enter_async_context(AsyncMetaAdsCollector())
            instance.client.search_ads = AsyncMock(return_value=(page, None))
        else:
            instance = stack.enter_context(MetaAdsCollector())
            instance.client.search_ads = Mock(return_value=(page, None))
        yield instance


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [2, None])
async def test_json_progress_follows_search_without_shifting_positional_arguments(collector, tmp_path, limit):
    path = tmp_path / "ads.json"
    progress = Mock()
    tracker = DeduplicationTracker(mode="memory")
    result = collector.collect_to_json(
        str(path), "fixture", "US", AD_TYPE_ALL, STATUS_ACTIVE, SEARCH_KEYWORD, None, SORT_IMPRESSIONS,
        limit, 10, True, 2, FilterConfig(min_impressions=10), tracker, progress_callback=progress,
    )
    count = await result if isinstance(collector, AsyncMetaAdsCollector) else result

    assert count == tracker.count() == 2
    total = limit if limit is not None else -1
    assert progress.call_args_list == [call(1, total), call(2, total)]
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["metadata"]["total_count"] == 2
    assert [ad["raw_data"]["ad_archive_id"] for ad in data["ads"]] == ["2", "3"]


@pytest.mark.asyncio
async def test_json_progress_error_preserves_destination_and_uncommitted_ad(collector, tmp_path):
    path = tmp_path / "ads.json"
    path.write_text("original", encoding="utf-8")
    failure = RuntimeError("callback failed")
    progress = Mock(side_effect=failure)
    tracker = DeduplicationTracker(mode="memory")

    with pytest.raises(RuntimeError) as caught:
        result = collector.collect_to_json(
            str(path), query="fixture", dedup_tracker=tracker, progress_callback=progress,
        )
        if isinstance(collector, AsyncMetaAdsCollector):
            await result

    assert caught.value is failure
    progress.assert_called_once_with(1, -1)
    assert collector.get_stats()["ads_collected"] == tracker.count() == 0
    assert path.read_text(encoding="utf-8") == "original"
