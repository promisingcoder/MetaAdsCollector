# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- Reusing a collector now starts each search with fresh statistics. A JSON export reports only the ads, requests,
  pages and errors for that search. The same counters are available through sync and async `get_stats()` (#40).

## [1.7.3] - 2026-12-04

### Fixed
- CLI: `--no-proxy` now connects directly even when a proxy is set in the environment (`https_proxy`, `all_proxy`,
  `http_proxy` and the upper-case forms libcurl reads). Before, libcurl still picked that proxy up. The flag applies
  to the run's own connections only (the search, a session refresh, media downloads and the webhook); the process
  environment is not changed, and other clients in the same process still follow it.
- CLI: an invalid or empty `--start-date` / `--end-date` (for example `2024-02-30`, or `--end-date=`) now stops the
  run with exit code 1 before any request is sent or any export, state or report file is written, also with
  `--search-pages`. Before, an invalid value was only logged, the date filter was dropped and the export still
  finished with exit code 0; an empty value, and any date given with `--search-pages` (where dates have no effect),
  was ignored without a message.
- CLI: a date-only `--end-date` such as `2024-05-10` now includes the whole day. Before, it meant midnight at the
  start of that day, so ads that started later that day were left out. A value with a time keeps exactly that time.
- CLI: a timestamp ending in `Z` (`2024-05-10T12:00:00Z`) is now accepted on Python 3.9 and 3.10 as well, with the
  same meaning as `+00:00`.
- MCP server: a cancelled job whose worker process was dead, or died before it stopped the job, stayed `RUNNING`
  and could be neither resumed nor deleted. It now becomes `CANCELLED` once the worker's lease has expired, keeps
  its saved ads and its checkpoint, and can be resumed or deleted.
- MCP server: a search stopped by its request or time budget (`max_requests`, `max_seconds`) before its next page
  was sent reported one request and one error more than were really made, and recorded an `error_occurred` event.
  The request that was not sent and the false error are no longer counted or recorded.

## [1.7.2] - 2026-11-10

### Changed
- On Python 3.10 and newer the library now requires curl_cffi 0.17.0 or newer, so the TLS fingerprint is never older
  than the Chrome version in the User-Agent. Python 3.9 stays on curl_cffi 0.13.0, the last curl_cffi that supports it.

### Fixed
- The README intro: the PyPI/install line and the description were rendered as one paragraph.

## [1.7.1] - 2026-11-09

### Fixed
- `enrich_ad()` (also used by `--enrich` and the MCP server) now sets `page.verified` to `True` when the ad
  details report a verified advertiser. A page built from a search row starts with `verified=False`, and the
  merge kept that default, so enriched ads of verified advertisers showed `verified=False` next to
  `verification="BLUE_VERIFIED"`.

### Changed
- The browser fingerprint's Chrome version pool is now 147-152 with real stable build numbers; the newest
  matches curl_cffi's newest Chrome impersonation target, so the User-Agent never claims a newer Chrome than the
  TLS fingerprint. The fallback `__rev` is the revision Meta served on 2026-11-09.

## [1.7.0] - 2026-10-22

### Added
- `MetaAdsClient.get_ad_insights()` / `AsyncMetaAdsClient.get_ad_insights()`: the Ad Library "See ad details"
  query (`AdLibraryV3AdDetailsQuery`). `get_ad_details()` and `enrich_ad()` now attach its payload under
  `ad_details`, so enriched ads carry EU/UK/BR transparency (age, gender and location audience, total reach,
  per-country age/gender reach breakdown), US political demographic and regional insights, payer/beneficiary
  data, advertiser page info (verification, category, Instagram handle and followers, about text, cover photo),
  page spend by disclaimer, verified-voice context and violation types.
- New normalized `Ad` fields: `page_categories`, `impressions_text`, `impressions_index`, `extra_texts`,
  `extra_links`, `extra_images`, `extra_videos`, `ad_details`, `eu_transparency`, `uk_transparency`,
  `br_transparency`, `eu_total_reach`, `targets_eu`, `payer_beneficiary_data`, `aaa_info`, `insights`,
  `page_spend`, `violation_types`, `verified_voice_context`, `is_violating_eu_siep`. `targeting`,
  `age_gender_distribution`, `region_distribution` and `beneficiary_payers` are filled from the details payload.
- New `AdCreative` fields: `original_image_url`, `resized_image_url`, `watermarked_image_url`,
  `watermarked_video_hd_url`, `watermarked_video_sd_url`, `image_crops`.
- New `PageInfo` fields: `verification`, `category`, `alias`, `entity_type`, `is_deleted`, `is_restricted`,
  `is_profile_page`, `about`, `cover_photo_url`, `ig_username`, `ig_followers`, `ig_verified`.
- CSV exports share one schema (`meta_ads_collector.exports.CSV_COLUMNS`) and add `creative_video_url`,
  `cta_text`, `cta_type`, `display_format`, `page_like_count`, `page_categories`, `categories`, `bylines`,
  `impressions_text`, `reach_lower`, `reach_upper`, `eu_total_reach`, `payer_beneficiary`, `targeted_countries`,
  `collation_id` and `collation_count` columns before `collected_at` and `api_fields`.

### Changed
- `page.likes` and `page.is_deleted` are populated from search rows; `funding_entity` and `disclaimer`
  mapping is unchanged.
- Media downloads alternate between the creative's regional `*.fbcdn.net` edge and Meta's generic
  `scontent.xx.fbcdn.net` / `video.xx.fbcdn.net` host across the existing retry budget, so one unreachable edge
  (for example behind a proxy) no longer fails the download. Non-Meta URLs are unchanged.
- CI: the bounded live connectivity check allows three bootstrap attempts and GitHub Actions are pinned to
  their current Node 24 majors. Actual Meta invocations retry transport failures on the private proxy leg
  (curl timeouts, upstream `CONNECT` 590, rate limits) up to twice; data and behaviour assertions still fail
  on the first attempt. The local test gateways retry one stalled upstream attempt per client request.

## [1.6.0] - 2026-10-01

### Added
- Optional MCP extension (`pip install "meta-ads-collector[mcp]"`) with durable jobs, monitoring and the
  `meta-ads-mcp` command; beginner quick starts in the README.

## [1.5.1] - 2026-10-01

### Fixed
- Make live SOCKS5 gateway checks independent of a second DNS lookup; curl's resolved Meta address can differ from Python's resolver cache.
- Use the same private proxy session for CI preflight and full validation, with a fresh session for post-publication checks.
- Allow legitimate Facebook subdomains in the local test gateway while rejecting unrelated hosts and lookalikes.

### Added
- Sync/async real Meta regressions for an unavailable independent DNS view, and guards for CI proxy session consistency.

## [1.5.0] - 2026-10-01

### Fixed
- Surface exhausted rate/session retries and Meta response errors; preserve incremental checkpoints after failures.
- Follow empty intermediate pages, bound empty-page runs, and reject cyclic pagination cursors in sync and async collectors.
- Preserve inactive status, zero bounds, UTC delivery timestamps, partial audiences, and valid data beside malformed optional entries.
- Compare timezone-aware filters by instant, normalize numeric metric strings, and fill missing fields during enrichment.
- Download media atomically, confine file paths, ignore partial cache files, and return absolute paths.
- Honor page media downloads and enrich before downloading; report real duplicate/filter counters and validate CLI configuration.
- Retain failed webhook batches for retry and redact proxy credentials; support standard URLs and reserved proxy credentials.
- Require curl-cffi 0.13.0 or newer and ship the complete test suite in source distributions.

### Added
- Lossless `api_fields` in JSON/JSONL and CSV exports, preserving every supplied Meta field and nested value.
- Regression, built-wheel, dependency-floor, cross-version, Windows, and live Meta checks on every push.
- Real Meta proxy transport checks with authenticated local forwarding proxies and rotation.
- CI-gated PyPI Trusted Publishing and tests against the actual published artifacts after release.

## [1.4.3] - 2026-10-01

### Fixed
- Mark yielded ads as seen before returning them to callers, and do not advance the persistent last-run time for interrupted, failed, or result-limited searches.
- Make `max_results=0` return no ads without a request; reject negative and non-integer result limits.
- Propagate progress callback exceptions instead of misclassifying them as ad parse failures and silently dropping ads.
- Run async collector unit tests without an unrelated `httpx` installation gate.

## [1.4.2] - 2026-09-29

### Fixed
- Escape unsupported Unicode characters in page-search CLI output so Windows consoles with legacy encodings can print every page result without failing.

## [1.4.1] - 2026-09-29

### Fixed
- Added `requests` to the development extras so the proxy parsing tests can run after installing `.[dev]`.

## [1.4.0] - 2026-07-22

### Fixed
- **Collector completely broken by Meta Ad Library page gating.** Meta now serves HTTP 403 with a JS challenge for `GET /ads/library/` to non-browser HTTP clients, so the session bootstrap could no longer scrape tokens from that page. Every search then failed on the first request with the misleading error `1675004 "Rate limit exceeded"` because the client was submitting *fabricated* tokens (random `lsd`, stale hardcoded `__dyn`/`__csr`).
- **New session bootstrap: facebook.com homepage.** `initialize()` now mines the session from `GET https://www.facebook.com/`, which still returns 200 logged-out: the response sets the real session cookies (`datr`, `fr`, `sb` — "cookie mining") and its HTML embeds a genuine `lsd` token, build revision, and `hsi`. The Ad Library GraphQL API works fully logged-out with these mined tokens — verified live (search, cursor pagination, typeahead, page enumeration).
- **Fail loudly instead of poisoning requests.** A missing `lsd` now raises `AuthenticationError` at init rather than silently generating a random one (the root cause of the bogus "rate limit" errors). `fb_dtsg`, `__dyn`, and `__csr` are never fabricated; they are only sent when genuinely extracted, and the logged-out GraphQL endpoint does not require them.
- **`get_ad_details`** now uses the page-scoped GraphQL search as its primary path (the ad detail HTML page also 403s non-browser clients); the HTML scrape remains as a best-effort fallback.

### Added
- **Bring-your-own cookies.** `MetaAdsClient`, `MetaAdsCollector`, `AsyncMetaAdsClient`, and `AsyncMetaAdsCollector` accept a new optional `cookies` parameter (`{name: value}` dict or `"k=v; ..."` string) to reuse cookies from a logged-in browser session. Fresh tokens are still mined automatically via the homepage bootstrap, and the cookies are re-applied after every session refresh.

### Changed
- Same fixes applied to the async client (`AsyncMetaAdsClient`), keeping it in mirror with the sync client.
- Deprecated the unused `FALLBACK_DYN` / `FALLBACK_CSR` constants (no longer sent in payloads).
- Tests: 21 new tests covering the homepage bootstrap, token non-fabrication, and the `cookies` parameter (788 passed total).

## [1.3.0] - 2026-02-21

### Changed
- **curl_cffi is now the sole HTTP dependency.** Removed `requests` and `httpx` entirely. Facebook blocks any HTTP client without Chrome-like TLS fingerprints, so `curl_cffi` (with `impersonate="chrome"`) is the only backend that actually works. Both `requests` and `httpx` were dead-weight fallbacks that failed with HTTP 403.
- **Simplified installation.** `pip install meta-ads-collector` now includes everything -- no more `[stealth]` or `[async]` extras needed.
- **Async client simplified.** Removed the `_AsyncResponse` wrapper and httpx fallback code paths. The async client now uses `curl_cffi.AsyncSession` directly.
- Renamed `ProxyPool.get_requests_proxies()` to `get_proxy_dict()`.

### Removed
- `requests` dependency (was required, now removed)
- `httpx` dependency and `[async]` optional extra
- `[stealth]` optional extra (curl_cffi is now always installed)
- `types-requests` from dev dependencies

## [1.2.0] - 2026-02-21

### Fixed
- **Async client**: Rewrote to use `curl_cffi.AsyncSession` for TLS fingerprint impersonation, fixing 403 blocks from Facebook. Falls back to `httpx.AsyncClient` when curl_cffi is not installed.
- **Async client**: Added 403 verification challenge handling (same as sync client), enabling the async client to work without proxies.
- **Political ads parsing**: Fixed `'str' object has no attribute 'get'` crash when parsing political ads where `spend` is a string (e.g., `"$9K-$10K"`) instead of a dict.
- **Impression text parsing**: Handle `impressions_with_index` format (`{"impressions_text": ">1M", "impressions_index": 39}`) returned for political ads.
- **Publisher platform**: Added `publisher_platform` (singular) key lookup alongside plural `publisher_platforms`.
- **Delivery dates**: Added `start_date`/`end_date` key lookups for delivery times.
- **Reach parsing**: Added `_parse_reach` classmethod to handle `reach`/`reach_estimate` in string and dict formats.
- **Audience distributions**: Added `isinstance(item, dict)` guards for demographic and region distribution parsing.
- **Estimated audience size**: Added `isinstance(dict)` check before calling `.get()`.

### Changed
- **Python 3.9 compatibility**: Added `from __future__ import annotations` to `models.py` and modernized all type annotations from `Optional[X]` to `X | None`.
- **Async transport**: The async client now prefers `curl_cffi.AsyncSession` over `httpx.AsyncClient` when both are installed, matching the sync client's TLS impersonation behavior.

## [1.1.0] - 2026-02-21

### Changed
- Version bump for PyPI release.

## [1.0.0] - 2026-02-08

### Added

#### Core
- `MetaAdsCollector` high-level interface with `search()`, `collect()`, and export methods
- `MetaAdsClient` low-level HTTP client with session management and GraphQL request handling
- Browser fingerprint randomization across Chrome versions, platforms, viewports, and DPR values
- Dynamic `doc_id` extraction from Ad Library page HTML with hardcoded fallbacks
- Token extraction (LSD, CSRF, session IDs) with verification and fallback generation
- Automatic session refresh on 403 responses with configurable max refresh attempts
- Session staleness detection with 30-minute max age
- Challenge/verification handling for Facebook's bot detection

#### Search & Collection
- Keyword search, exact phrase search, and page-level search modes
- Page-level collection by URL (`collect_by_page_url`), by name (`collect_by_page_name`), and by ID (`collect_by_page_id`)
- Typeahead page search (`search_pages`) for resolving page names to IDs
- URL parser for extracting page IDs from Ad Library URLs, profile URLs, and numeric paths
- Pagination with cursor-based traversal
- Configurable page size, max results, sort order, and country
- Ad type filtering: all, political, housing, employment, credit
- Status filtering: active, inactive, all
- Ad enrichment via detail/snapshot endpoint (`enrich_ad`)
- Stream mode yielding lifecycle events alongside ads (`stream`)

#### Filtering
- `FilterConfig` dataclass with 11 filter fields
- Impression range filters (min/max using conservative bound logic)
- Spend range filters (min/max)
- Date range filters (start_date, end_date)
- Media type filter (image, video, meme, none)
- Publisher platform filter (facebook, instagram, messenger, audience_network)
- Language filter
- Boolean filters: has_video, has_image
- AND logic across all filters with missing-data-inclusive policy

#### Deduplication
- `DeduplicationTracker` with two modes: in-memory and persistent (SQLite)
- `has_seen()` and `mark_seen()` for ad ID tracking
- `get_last_collection_time()` and `update_collection_time()` for incremental collection
- Context manager protocol with automatic save on exit
- `count()` and `clear()` utility methods

#### Media Downloads
- `MediaDownloader` for downloading images, videos, and thumbnails from ad creatives
- `MediaDownloadResult` frozen dataclass with success/failure details
- File extension detection from URL path and Content-Type headers
- Retry with exponential backoff on download failures
- Skip-existing-file optimization
- `collect_with_media()` convenience method on the collector
- `download_ad_media()` for single-ad media downloads

#### Events & Webhooks
- `EventEmitter` with synchronous callback dispatch and exception isolation
- 7 lifecycle event types: collection_started, ad_collected, page_fetched, error_occurred, rate_limited, session_refreshed, collection_finished
- `Event` dataclass with event_type, data payload, and UTC timestamp
- Convenience callback registration via `callbacks` parameter on collector init
- `WebhookSender` for POSTing ad data to external HTTP endpoints
- Retry with exponential backoff on webhook failures
- Optional batch mode for webhook sends

#### Async Support
- `AsyncMetaAdsClient` with `curl_cffi.AsyncSession`
- `AsyncMetaAdsCollector` mirroring the sync API with `async for` generators
- Async `search()`, `collect()`, `collect_to_json()`, `collect_to_csv()`, `search_pages()`

#### Proxy Support
- Single proxy configuration (host:port or host:port:user:pass)
- `ProxyPool` with round-robin selection across multiple proxies
- Per-proxy failure tracking with configurable max failures threshold
- Dead proxy cooldown with automatic revival
- `ProxyPool.from_file()` for loading proxies from text files
- Proxy URL format detection (plain, URL, SOCKS5)

#### Export
- JSON export with metadata envelope (query, country, stats, timestamps)
- CSV export with 25-column flattened schema
- JSONL export (one JSON object per line)
- Export methods: `collect_to_json()`, `collect_to_csv()`, `collect_to_jsonl()`

#### Logging & Reporting
- `setup_logging()` with text or JSON format selection
- `JSONFormatter` producing single-line JSON log records
- Optional file handler with automatic directory creation
- `CollectionReport` dataclass with throughput metrics
- `format_report()` for human-readable summary text
- `format_report_json()` for machine-readable JSON output

#### Data Models
- `Ad` dataclass with 30+ fields covering all Ad Library data
- `AdCreative` with body, title, description, link URL, image/video URLs, CTA
- `PageInfo` with ID, name, profile picture, URL, likes, verification status
- `PageSearchResult` for typeahead search results
- `ImpressionRange` and `SpendRange` with lower/upper bounds
- `AudienceDistribution` for demographic and regional data
- `SearchResult` for paginated result sets
- `Ad.from_graphql_response()` parser handling multiple response formats

#### CLI
- Full CLI with 35+ flags via argparse
- All search parameters, filtering, proxy, dedup, media, enrichment, webhook, logging, and reporting flags
- `python -m meta_ads_collector` entry point
- `meta-ads-collector` console script
- Page search mode (`--search-pages`)
- Page collection modes (`--page-url`, `--page-name`)

#### Exceptions
- `MetaAdsError` base exception
- `AuthenticationError` for session/token failures
- `RateLimitError` with retry_after attribute
- `SessionExpiredError` for unrecoverable session failures
- `ProxyError` for proxy configuration issues
- `InvalidParameterError` with param name, value, and allowed values

#### Infrastructure
- PEP 561 `py.typed` marker for type checking support
- CI pipeline with Python 3.9-3.13 matrix testing
- Automated PyPI publishing on GitHub release
- 642 tests covering all modules

[1.0.0]: https://github.com/Yossef/meta-ads-collector/releases/tag/v1.0.0
