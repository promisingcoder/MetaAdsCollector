"""Progress callbacks through the public list-returning collectors."""

from contextlib import AsyncExitStack
from unittest.mock import AsyncMock, Mock, call

import pytest

from meta_ads_collector import Ad, DeduplicationTracker, FilterConfig, MetaAdsCollector
from meta_ads_collector.async_collector import AsyncMetaAdsCollector
from meta_ads_collector.constants import AD_TYPE_ALL, SEARCH_KEYWORD, SORT_IMPRESSIONS, STATUS_ACTIVE


@pytest.fixture(params=["sync", "async"])
async def collector(request):
    page = {"ads": [
        {"ad_archive_id": "1", "impressions": {"lower_bound": 1, "upper_bound": 2}},
        {"ad_archive_id": "2"},
        {"ad_archive_id": "2"},
        {"ad_archive_id": "3"},
        {"ad_archive_id": "4"},
    ]}
    async with AsyncExitStack() as stack:
        if request.param == "async":
            instance = await stack.enter_async_context(AsyncMetaAdsCollector())
            instance.client.search_ads = AsyncMock(return_value=(page, None))
        else:
            instance = stack.enter_context(MetaAdsCollector())
            instance.client.search_ads = Mock(return_value=(page, None))
        yield instance


async def _collect(collector, tracker, limit, **kwargs):
    # Supply every pre-existing slot positionally, including the filter and tracker.
    result = collector.collect(
        "fixture", "US", AD_TYPE_ALL, STATUS_ACTIVE, SEARCH_KEYWORD, None, SORT_IMPRESSIONS,
        limit, 10, FilterConfig(min_impressions=10), tracker, **kwargs,
    )
    return await result if isinstance(collector, AsyncMetaAdsCollector) else result


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [2, None])
async def test_collect_reports_progress_only_for_accepted_ads(collector, limit):
    progress = Mock()
    tracker = DeduplicationTracker(mode="memory")
    ads = await _collect(collector, tracker, limit, progress_callback=progress)
    expected = ["2", "3"] if limit is not None else ["2", "3", "4"]
    assert isinstance(ads, list) and all(isinstance(ad, Ad) for ad in ads)
    assert [ad.id for ad in ads] == expected
    assert tracker.count() == len(expected)
    assert progress.call_args_list == [call(i, limit if limit is not None else -1) for i in range(1, len(expected) + 1)]
    collector.client.search_ads.assert_called_once()


@pytest.mark.asyncio
async def test_collect_progress_exception_precedes_count_and_dedup(collector):
    failure = RuntimeError("callback failed")
    progress = Mock(side_effect=[None, failure])
    tracker = DeduplicationTracker(mode="memory")
    with pytest.raises(RuntimeError) as caught:
        await _collect(collector, tracker, None, progress_callback=progress)
    assert caught.value is failure
    assert progress.call_args_list == [call(1, -1), call(2, -1)]
    assert collector.get_stats()["ads_collected"] == tracker.count() == 1
    assert tracker.has_seen("2") and not tracker.has_seen("3")


@pytest.mark.asyncio
async def test_collect_without_callback_preserves_positional_arguments(collector):
    tracker = DeduplicationTracker(mode="memory")
    ads = await _collect(collector, tracker, 2)
    assert [ad.id for ad in ads] == ["2", "3"]
    assert tracker.count() == 2
