"""Regressions for the CLI defects of the 2026-12-04 QA round.

Everything here is offline and synthetic: invented ad rows, invented names,
and two local loopback listeners that stand in for Meta and for a proxy.

* ``--no-proxy`` ignores proxy variables inherited from the environment,
  for the run's own connections only: the process environment and every
  other client in the process are left alone.
* An impossible or empty ``--start-date`` / ``--end-date`` is rejected
  before any network request or export, with a nonzero exit code.
* A date-only ``--end-date`` covers that whole calendar day; a value with an
  explicit time keeps exactly that time.
* A trailing ``Z`` (UTC) on a timestamp means the same as ``+00:00`` on
  every supported Python.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest
from curl_cffi import CurlOpt
from curl_cffi.requests import Session as CffiSession

import meta_ads_collector
from meta_ads_collector.cli import build_filter_config, main, parse_args
from meta_ads_collector.client import MetaAdsClient
from meta_ads_collector.exceptions import ProxyError
from meta_ads_collector.filters import passes_filter
from meta_ads_collector.models import Ad

PROXY_NAMES = ("http_proxy", "https_proxy", "all_proxy")


def synthetic_row(number: int, started: datetime) -> dict:
    """An invented Ad Library row; no real advertiser, ad or media."""
    return {
        "ad_archive_id": str(9100 + number),
        "page_id": "8100",
        "page_name": "QA Advertiser",
        "body": {"text": f"Synthetic ad {number}"},
        "start_date": int(started.timestamp()),
        "publisher_platform": ["facebook"],
        "is_active": True,
    }


def started_at(day: int, hour: int = 12, minute: int = 0, second: int = 0, microsecond: int = 0) -> datetime:
    return datetime(2024, 5, day, hour, minute, second, microsecond, tzinfo=timezone.utc)


def config(*flags: str):
    with patch.object(sys, "argv", ["prog", "-q", "qa", "-o", "out.json", *flags]):
        return build_filter_config(parse_args())


def ad_started(moment: datetime) -> Ad:
    return Ad(id="9101", delivery_start_time=moment)


@pytest.fixture
def no_transport(monkeypatch):
    """Any real HTTP request made by the client fails the test."""

    def forbidden(self, *args, **kwargs):
        raise AssertionError("This test must not send a request")

    monkeypatch.setattr(MetaAdsClient, "_make_request", forbidden)


@pytest.fixture
def synthetic_search(monkeypatch, no_transport):
    """Replace the Meta search transport with two invented rows (10 and 11 May 2024, 12:00 UTC)."""
    calls = []

    def search(self, **kwargs):
        calls.append(kwargs.copy())
        return {"ads": [synthetic_row(1, started_at(10)), synthetic_row(2, started_at(11))]}, None

    monkeypatch.setattr(MetaAdsClient, "search_ads", search)
    return calls


def run_cli(tmp_path, *flags: str) -> tuple[int, Path]:
    output = tmp_path / "out.json"
    with patch.object(sys, "argv", ["prog", "-q", "qa", "--delay", "0", "-o", str(output), *flags]):
        return main(), output


def exported_ids(path: Path) -> list[str]:
    return [row["id"] for row in json.loads(path.read_text(encoding="utf-8"))["ads"]]


# ---------------------------------------------------------------------------
# --no-proxy and inherited proxy variables
# ---------------------------------------------------------------------------

HOME_PAGE = b'<html><script>["LSD",[],{"token":"QAfixture1234"}]</script></html>'
SEARCH_RESPONSE = json.dumps(
    {
        "data": {
            "ad_library_main": {
                "search_results_connection": {
                    "edges": [{"node": {"collated_results": [synthetic_row(401, started_at(10))]}}],
                    "page_info": {"has_next_page": False},
                }
            }
        }
    }
).encode()

BOOTSTRAP = """
import sys
from meta_ads_collector.client import MetaAdsClient
origin = sys.argv.pop(1)
MetaAdsClient.HOME_URL = origin + "/home"
MetaAdsClient.GRAPHQL_URL = origin + "/query"
from meta_ads_collector.cli import main
sys.exit(main())
"""


def listener(hits: list[str]):
    """A loopback HTTP listener that answers like the Ad Library home page and search endpoint."""

    class Handler(BaseHTTPRequestHandler):
        def answer(self, payload: bytes):
            hits.append(self.command)
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self.answer(HOME_PAGE)

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.answer(SEARCH_RESPONSE)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def loopback():
    """Two listeners: ``origin`` stands in for Meta, ``proxy`` for an inherited proxy."""
    origin_hits: list[str] = []
    proxy_hits: list[str] = []
    servers = [listener(origin_hits), listener(proxy_hits)]
    try:
        yield {
            "origin": f"http://127.0.0.1:{servers[0][0].server_port}",
            "proxy": f"http://127.0.0.1:{servers[1][0].server_port}",
            "origin_hits": origin_hits,
            "proxy_hits": proxy_hits,
        }
    finally:
        for server, thread in servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def real_cli(loopback: dict, tmp_path: Path, variables: dict[str, str], *flags: str):
    """Run the real CLI in a child process against the loopback origin; return the process and the output path."""
    keep = {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "SYSTEMDRIVE", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "HOME", "LANG", "LD_LIBRARY_PATH",
    }
    # Only the listed variables survive: no NO_PROXY, which would let libcurl bypass a loopback proxy.
    env = {name: value for name, value in os.environ.items() if name.upper() in keep}
    env.update(variables)
    env.update(
        PYTHONPATH=str(Path(meta_ads_collector.__file__).resolve().parents[1]),
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        TEMP=str(tmp_path),
        TMP=str(tmp_path),
    )
    output = tmp_path / "ads.json"
    command = [sys.executable, "-c", BOOTSTRAP, loopback["origin"]]
    command += ["-q", "qa", "-n", "1", "--delay", "0", "-o", str(output), *flags]
    return subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120), output


def run_real_cli(loopback: dict, tmp_path: Path, variables: dict[str, str], *flags: str) -> list[str]:
    """Run the real CLI in a child process against the loopback origin; return the exported ad ids."""
    result, output = real_cli(loopback, tmp_path, variables, *flags)
    assert result.returncode == 0, result.stderr[-2000:]
    return exported_ids(output)


INHERITED = {
    "lowercase": lambda proxy: {"http_proxy": proxy, "https_proxy": proxy, "all_proxy": proxy},
    "uppercase": lambda proxy: {"HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "ALL_PROXY": proxy},
}


@pytest.mark.parametrize("spelling", sorted(INHERITED))
def test_no_proxy_ignores_inherited_proxy_environment(loopback, tmp_path, spelling):
    variables = INHERITED[spelling](loopback["proxy"])
    variables["META_ADS_PROXY"] = loopback["proxy"]
    assert run_real_cli(loopback, tmp_path, variables, "--no-proxy") == ["9501"]
    assert loopback["proxy_hits"] == [], "--no-proxy sent requests through the inherited proxy"
    assert loopback["origin_hits"] == ["GET", "POST"]


@pytest.mark.parametrize("spelling", sorted(INHERITED))
def test_inherited_proxy_environment_is_used_without_no_proxy(loopback, tmp_path, spelling):
    """Positive control: the same environment without ``--no-proxy`` does go through the proxy."""
    assert run_real_cli(loopback, tmp_path, INHERITED[spelling](loopback["proxy"])) == ["9501"]
    assert loopback["origin_hits"] == []
    assert loopback["proxy_hits"] == ["GET", "POST"]


def proxy_variables() -> dict[str, str]:
    return {name.lower(): value for name, value in os.environ.items() if name.lower() in PROXY_NAMES}


@pytest.mark.parametrize("mode", ["collect", "search_pages"])
def test_no_proxy_leaves_the_process_environment_alone(tmp_path, monkeypatch, no_transport, mode):
    """``--no-proxy`` switches its own client to direct connections and never edits ``os.environ``."""
    for name in PROXY_NAMES:
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.setenv("META_ADS_PROXY", "127.0.0.1:1")
    before = proxy_variables()
    seen = []

    def observe(client):
        return client._proxy_string, client.session.curl_options.get(CurlOpt.PROXY), proxy_variables()

    def search(self, **kwargs):
        seen.append(observe(self))
        return {"ads": [synthetic_row(1, started_at(10))]}, None

    def pages(self, query, country):
        seen.append(observe(self))
        return [{"page_id": "8100", "page_name": "QA Advertiser"}]

    monkeypatch.setattr(MetaAdsClient, "search_ads", search)
    monkeypatch.setattr(MetaAdsClient, "search_pages", pages)
    if mode == "collect":
        code, output = run_cli(tmp_path, "--no-proxy")
        assert exported_ids(output) == ["9101"]
    else:
        with patch.object(sys, "argv", ["prog", "--search-pages", "QA", "--no-proxy"]):
            code = main()
    assert code == 0
    # No configured proxy, an empty libcurl proxy option on this client, and the environment as it was
    assert seen == [(None, "", before)]
    assert proxy_variables() == before


def test_proxy_variables_are_untouched_without_no_proxy(tmp_path, monkeypatch, no_transport):
    for name in PROXY_NAMES:
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.delenv("META_ADS_PROXY", raising=False)
    before = proxy_variables()
    seen = []

    def search(self, **kwargs):
        seen.append(proxy_variables())
        return {"ads": [synthetic_row(1, started_at(10))]}, None

    monkeypatch.setattr(MetaAdsClient, "search_ads", search)
    code, _ = run_cli(tmp_path)
    assert code == 0
    assert seen == [before]
    assert proxy_variables() == before


# ---------------------------------------------------------------------------
# --no-proxy changes only the run's own connections (real loopback transport, in-process)
# ---------------------------------------------------------------------------


@pytest.fixture
def inherited_proxy(monkeypatch, loopback):
    """This process inherits the loopback proxy, and the client's Meta URLs point at the loopback origin."""
    # No NO_PROXY: it would let libcurl bypass a loopback proxy by itself.  Both spellings of every
    # proxy variable go first, so that only the lower-case ones set below exist on any system.
    for name in ("no_proxy", "meta_ads_proxy", *PROXY_NAMES):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    for name in PROXY_NAMES:
        monkeypatch.setenv(name, loopback["proxy"])
    monkeypatch.setattr(MetaAdsClient, "HOME_URL", loopback["origin"] + "/home")
    monkeypatch.setattr(MetaAdsClient, "GRAPHQL_URL", loopback["origin"] + "/query")
    return loopback


def unrelated_request(url: str) -> None:
    """A request by another client in the same process; it follows the environment as usual."""
    with CffiSession() as session:
        assert session.get(url + "/unrelated", timeout=30).status_code == 200


def test_no_proxy_run_does_not_disturb_other_clients_or_the_environment(inherited_proxy, tmp_path, monkeypatch):
    loopback = inherited_proxy
    other_hits: list[str] = []
    other_server, other_thread = listener(other_hits)
    other_proxy = f"http://127.0.0.1:{other_server.server_port}"
    inherited = dict.fromkeys(PROXY_NAMES, loopback["proxy"])
    entered, release = threading.Event(), threading.Event()
    real_search = MetaAdsClient.search_ads

    def search(self, **kwargs):
        first = real_search(self, **kwargs)  # the run's own requests
        entered.set()
        assert release.wait(60), "the test never released the run"
        real_search(self, **kwargs)  # one more, after the environment was changed by someone else
        return first

    monkeypatch.setattr(MetaAdsClient, "search_ads", search)
    try:
        unrelated_request(loopback["origin"])
        assert (loopback["origin_hits"], loopback["proxy_hits"]) == ([], ["GET"])
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(run_cli, tmp_path, "-n", "1", "--no-proxy")
            try:
                assert entered.wait(60), "the run never reached its search"
                during = proxy_variables()
                unrelated_request(loopback["origin"])
                for name in PROXY_NAMES:
                    os.environ[name] = other_proxy  # a concurrent change by other code in the process
            finally:
                release.set()
            code, output = running.result(60)
        after = proxy_variables()
        unrelated_request(loopback["origin"])
    finally:
        other_server.shutdown()
        other_server.server_close()
        other_thread.join(timeout=5)

    assert code == 0
    assert exported_ids(output) == ["9501"]
    # The run's own client: home page, search, and the search after the change, all direct
    assert loopback["origin_hits"] == ["GET", "POST", "POST"]
    # The unrelated client used the inherited proxy before and during the run ...
    assert loopback["proxy_hits"] == ["GET", "GET"]
    assert during == inherited
    # ... and the concurrent change survived the run and is what it follows afterwards
    assert after == dict.fromkeys(PROXY_NAMES, other_proxy)
    assert other_hits == ["GET"]


def test_no_proxy_client_stays_direct_after_a_session_refresh(inherited_proxy):
    loopback = inherited_proxy
    client = MetaAdsClient()
    try:
        client._ignore_environment_proxy()
        assert client.initialize()
        first_session = client.session
        assert client._refresh_session()
        assert client.session is not first_session
    finally:
        client.close()
    assert loopback["origin_hits"] == ["GET", "GET"]
    assert loopback["proxy_hits"] == []


def test_other_clients_in_the_process_still_follow_the_environment(inherited_proxy):
    """The switch is per client: a client created before or after a direct one keeps the inherited proxy."""
    loopback = inherited_proxy
    earlier, direct, later = MetaAdsClient(), MetaAdsClient(), MetaAdsClient()
    try:
        direct._ignore_environment_proxy()
        assert direct.initialize()
        assert (loopback["origin_hits"], loopback["proxy_hits"]) == (["GET"], [])
        assert earlier.initialize()
        assert later.initialize()
        newest = MetaAdsClient()
        try:
            assert newest.initialize()
        finally:
            newest.close()
    finally:
        for client in (earlier, direct, later):
            client.close()
    assert loopback["origin_hits"] == ["GET"]
    assert loopback["proxy_hits"] == ["GET", "GET", "GET"]


def test_client_with_a_configured_proxy_refuses_to_ignore_proxies():
    for proxy in ("127.0.0.1:1", ["127.0.0.1:1", "127.0.0.1:2"]):
        client = MetaAdsClient(proxy=proxy)
        try:
            with pytest.raises(ProxyError):
                client._ignore_environment_proxy()
            assert CurlOpt.PROXY not in client.session.curl_options
        finally:
            client.close()


def test_explicit_proxy_is_still_used(inherited_proxy, tmp_path, monkeypatch):
    """``--proxy`` wins over the environment, exactly as before."""
    loopback = inherited_proxy
    explicit_hits: list[str] = []
    explicit_server, explicit_thread = listener(explicit_hits)
    try:
        code, output = run_cli(tmp_path, "-n", "1", "--proxy", f"127.0.0.1:{explicit_server.server_port}")
    finally:
        explicit_server.shutdown()
        explicit_server.server_close()
        explicit_thread.join(timeout=5)
    assert code == 0
    assert exported_ids(output) == ["9501"]
    assert explicit_hits == ["GET", "POST"]
    assert (loopback["origin_hits"], loopback["proxy_hits"]) == ([], [])


@pytest.mark.parametrize("no_proxy", [True, False])
def test_webhook_of_the_run_follows_no_proxy(inherited_proxy, tmp_path, no_proxy):
    loopback = inherited_proxy
    hook_hits: list[str] = []
    hook_server, hook_thread = listener(hook_hits)
    flags = ["-n", "1", "--webhook-url", f"http://127.0.0.1:{hook_server.server_port}/hook"]
    try:
        code, output = run_cli(tmp_path, *flags, *(["--no-proxy"] if no_proxy else []))
    finally:
        hook_server.shutdown()
        hook_server.server_close()
        hook_thread.join(timeout=5)
    assert code == 0
    assert exported_ids(output) == ["9501"]
    if no_proxy:
        assert loopback["origin_hits"] == ["GET", "POST"]
        assert hook_hits == ["POST"]
        assert loopback["proxy_hits"] == []
    else:
        # Control: without the flag everything, the webhook included, goes through the inherited proxy
        assert loopback["proxy_hits"] == ["GET", "POST", "POST"]
        assert (loopback["origin_hits"], hook_hits) == ([], [])


@pytest.mark.parametrize("no_proxy", [True, False])
def test_media_download_of_the_run_follows_no_proxy(inherited_proxy, tmp_path, monkeypatch, no_proxy):
    loopback = inherited_proxy
    row = synthetic_row(1, started_at(10))
    row["images"] = [{"original_image_url": loopback["origin"] + "/media/9101.png"}]
    monkeypatch.setattr(MetaAdsClient, "search_ads", lambda self, **kwargs: ({"ads": [row]}, None))
    media = tmp_path / "media"
    flags = ["--download-media", "--media-dir", str(media), *(["--no-proxy"] if no_proxy else [])]
    code, output = run_cli(tmp_path, *flags)
    assert code == 0
    assert exported_ids(output) == ["9101"]
    assert len(list(media.iterdir())) == 1
    direct, through_proxy = (["GET"], []) if no_proxy else ([], ["GET"])
    assert (loopback["origin_hits"], loopback["proxy_hits"]) == (direct, through_proxy)


# ---------------------------------------------------------------------------
# Impossible dates
# ---------------------------------------------------------------------------

INVALID_DATES = [
    ("--start-date", "2024-02-30"),
    ("--end-date", "2024-02-30"),
    ("--start-date", "not-a-date"),
    ("--end-date", "2024-13-01T00:00:00"),
    ("--end-date", "2024-05-10T25:00:00"),
]


@pytest.fixture
def collectors(monkeypatch):
    """Record every collector the CLI tries to create; creating one is where network access begins."""
    created = []

    class Recorder:
        def __init__(self, *args, **kwargs):
            created.append(kwargs)
            raise AssertionError("An invalid date must be rejected before the collector is created")

    monkeypatch.setattr("meta_ads_collector.cli.MetaAdsCollector", Recorder)
    return created


@pytest.mark.parametrize("flag,value", INVALID_DATES)
def test_invalid_date_is_rejected_before_any_network_or_export(tmp_path, collectors, capsys, flag, value):
    state = tmp_path / "state.db"
    report = tmp_path / "report.json"
    code, output = run_cli(tmp_path, flag, value, "--state-file", str(state), "--report", "--report-file", str(report))
    assert code == 1
    assert collectors == []
    assert f"Invalid {flag} format: {value}" in capsys.readouterr().err
    assert not output.exists() and not state.exists() and not report.exists()


@pytest.mark.parametrize("flag,value", INVALID_DATES[:2])
def test_invalid_date_is_rejected_in_page_search_mode(tmp_path, collectors, capsys, flag, value):
    output = tmp_path / "pages.json"
    with patch.object(sys, "argv", ["prog", "--search-pages", "QA", "-o", str(output), flag, value]):
        assert main() == 1
    assert collectors == []
    assert f"Invalid {flag} format: {value}" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.parametrize("flag,value", INVALID_DATES)
def test_build_filter_config_raises_for_an_invalid_date(flag, value):
    with pytest.raises(ValueError, match=f"Invalid {flag} format"):
        config(flag, value)


def test_valid_dates_still_collect_and_export(tmp_path, synthetic_search):
    code, output = run_cli(tmp_path, "--start-date", "2024-05-10", "--end-date", "2024-05-11T12:00:00+00:00")
    assert code == 0
    assert exported_ids(output) == ["9101", "9102"]
    assert len(synthetic_search) == 1


# ---------------------------------------------------------------------------
# Date-only end bound
# ---------------------------------------------------------------------------


def test_date_only_end_date_covers_the_whole_calendar_day():
    fc = config("--end-date", "2024-05-10")
    assert fc.end_date == datetime(2024, 5, 10, 23, 59, 59, 999999)
    assert passes_filter(ad_started(started_at(10, 0)), fc)
    assert passes_filter(ad_started(started_at(10, 12)), fc)
    assert passes_filter(ad_started(started_at(10, 23, 59, 59, 999999)), fc)
    assert not passes_filter(ad_started(started_at(11, 0)), fc)


@pytest.mark.parametrize(
    "value,includes_noon",
    [
        ("2024-05-10T00:00:00", False),
        ("2024-05-10T11:59:59", False),
        ("2024-05-10T12:00:00", True),
        ("2024-05-10T23:59:59+00:00", True),
        ("2024-05-10T13:00:00+02:00", False),
        ("2024-05-10T14:00:00+02:00", True),
    ],
)
def test_explicit_end_timestamp_keeps_its_exact_time(value, includes_noon):
    fc = config("--end-date", value)
    assert fc.end_date == datetime.fromisoformat(value)
    assert passes_filter(ad_started(started_at(10, 12)), fc) is includes_noon


def test_date_only_start_date_is_unchanged():
    fc = config("--start-date", "2024-05-10")
    assert fc.start_date == datetime(2024, 5, 10)
    assert passes_filter(ad_started(started_at(10, 0)), fc)
    assert not passes_filter(ad_started(started_at(9, 23, 59, 59)), fc)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2024-05-10", ["9101"]),
        ("2024-05-10T23:59:59+00:00", ["9101"]),
        ("2024-05-10T00:00:00", []),
        ("2024-05-09", []),
        ("2024-05-11", ["9101", "9102"]),
    ],
)
def test_end_date_export_through_the_cli(tmp_path, synthetic_search, value, expected):
    code, output = run_cli(tmp_path, "--end-date", value)
    assert code == 0
    assert exported_ids(output) == expected


# ---------------------------------------------------------------------------
# Explicitly empty dates
# ---------------------------------------------------------------------------

MODES = {
    "keyword": ["-q", "qa"],
    "search_pages": ["--search-pages", "QA"],
    "page_name": ["--page-name", "QA Advertiser"],
    "page_url": ["--page-url", "https://www.facebook.com/ads/library/?view_all_page_id=8100"],
}
EMPTY_FORMS = {"equals": lambda flag: [flag + "="], "separate": lambda flag: [flag, ""]}


@pytest.mark.parametrize("mode", sorted(MODES))
@pytest.mark.parametrize("form", sorted(EMPTY_FORMS))
@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
def test_empty_date_is_rejected_before_any_request_or_output(tmp_path, collectors, capsys, flag, form, mode):
    output = tmp_path / "out.json"
    state = tmp_path / "state.db"
    argv = ["prog", *MODES[mode], "-o", str(output), "--state-file", str(state), *EMPTY_FORMS[form](flag)]
    with patch.object(sys, "argv", argv):
        assert main() == 1
    assert collectors == []
    assert f"Invalid {flag} format: empty value" in capsys.readouterr().err
    assert not output.exists() and not state.exists()


@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
def test_build_filter_config_raises_for_an_empty_date(flag):
    with pytest.raises(ValueError, match=f"Invalid {flag} format: empty value"):
        config(flag + "=")


@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
@pytest.mark.parametrize("mode", ["keyword", "search_pages"])
def test_empty_date_sends_nothing_from_the_real_cli(loopback, tmp_path, flag, mode):
    """The real command line in a child process: nonzero exit, no request, no output file."""
    flags = [flag + "="] if mode == "keyword" else ["--search-pages", "QA", flag + "="]
    result, output = real_cli(loopback, tmp_path, {}, *flags)
    assert result.returncode == 1, result.stderr[-2000:]
    assert f"Invalid {flag} format: empty value" in result.stderr
    assert (loopback["origin_hits"], loopback["proxy_hits"]) == ([], [])
    assert not output.exists()


def test_omitted_dates_still_work(tmp_path, synthetic_search, monkeypatch):
    assert config() is None
    code, output = run_cli(tmp_path)
    assert code == 0
    assert exported_ids(output) == ["9101", "9102"]
    monkeypatch.setattr(MetaAdsClient, "search_pages", lambda self, query, country: [])
    with patch.object(sys, "argv", ["prog", "--search-pages", "QA"]):
        assert main() == 0


# ---------------------------------------------------------------------------
# UTC "Z" suffix (Python 3.9 and 3.10 do not read it by themselves)
# ---------------------------------------------------------------------------

UTC_TIMESTAMPS = [
    ("2024-05-10T12:00:00", datetime(2024, 5, 10, 12, tzinfo=timezone.utc)),
    ("2024-05-10T12:00", datetime(2024, 5, 10, 12, tzinfo=timezone.utc)),
    ("2024-05-10 12:00:00", datetime(2024, 5, 10, 12, tzinfo=timezone.utc)),
    ("2024-05-10T00:00:00", datetime(2024, 5, 10, tzinfo=timezone.utc)),
    ("2024-05-10T12:00:00.123", datetime(2024, 5, 10, 12, 0, 0, 123000, tzinfo=timezone.utc)),
    ("2024-05-10T23:59:59.999999", datetime(2024, 5, 10, 23, 59, 59, 999999, tzinfo=timezone.utc)),
]


@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
@pytest.mark.parametrize("stem,expected", UTC_TIMESTAMPS)
def test_utc_z_suffix_means_the_same_as_plus_zero(flag, stem, expected):
    field = "start_date" if flag == "--start-date" else "end_date"
    with_z = getattr(config(flag, stem + "Z"), field)
    with_offset = getattr(config(flag, stem + "+00:00"), field)
    assert with_z == with_offset == expected
    assert with_z.utcoffset() == with_offset.utcoffset() == timezone.utc.utcoffset(None)


@pytest.mark.parametrize(
    "value,includes_noon",
    [
        ("2024-05-10T12:00:00Z", True),
        ("2024-05-10T11:59:59Z", False),
        ("2024-05-10T00:00:00Z", False),
        ("2024-05-10T23:59:59Z", True),
    ],
)
def test_utc_z_end_timestamp_keeps_its_exact_time(value, includes_noon):
    fc = config("--end-date", value)
    assert passes_filter(ad_started(started_at(10, 12)), fc) is includes_noon
    assert passes_filter(ad_started(started_at(10, 12)), config("--end-date", value[:-1] + "+00:00")) is includes_noon


@pytest.mark.parametrize(
    "value",
    [
        "2024-05-10Z",
        "2024-05-10T12:00:00z",
        "2024-05-10T12:00:00ZZ",
        "2024-05-10T12:00:00+00:00Z",
        "2024-05-10T12:00:00.123ZZ",
        "Z",
        "ZZ",
        # Python 3.11+ reads these ten characters as a date by itself
        "20240510TZ",
        "20240510 Z",
        "2024051099",
        "2024-02-30T12:00:00Z",
        "2024-05-10T25:00:00Z",
    ],
)
@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
def test_malformed_utc_suffix_or_date_is_rejected(tmp_path, collectors, capsys, flag, value):
    with pytest.raises(ValueError, match=f"Invalid {flag} format"):
        config(flag, value)
    code, output = run_cli(tmp_path, flag, value)
    assert code == 1
    assert collectors == []
    assert f"Invalid {flag} format: {value}" in capsys.readouterr().err
    assert not output.exists()


def test_value_python_reads_two_ways_is_not_taken_as_a_whole_day():
    """Python 3.11+ reads this as the date 2024-05-10 and as the timestamp 2024-05-06 12:00."""
    value = "2024W19512"
    try:
        as_timestamp = datetime.fromisoformat(value)
    except ValueError:  # Python 3.9 and 3.10 read it neither way
        with pytest.raises(ValueError, match="Invalid --end-date format"):
            config("--end-date", value)
        return
    assert config("--end-date", value).end_date == as_timestamp
    assert config("--start-date", value).start_date == as_timestamp


@pytest.mark.parametrize(
    "flag,value,expected",
    [
        ("--end-date", "2024-05-10T12:00:00Z", ["9101"]),
        ("--end-date", "2024-05-10T12:00:00+00:00", ["9101"]),
        ("--end-date", "2024-05-10T11:59:59Z", []),
        ("--end-date", "2024-05-11T12:00:00Z", ["9101", "9102"]),
        ("--start-date", "2024-05-10T12:00:01Z", ["9102"]),
        ("--start-date", "2024-05-10T12:00:01+00:00", ["9102"]),
        ("--start-date", "2024-05-10T12:00:00Z", ["9101", "9102"]),
    ],
)
def test_utc_z_bound_export_through_the_cli(tmp_path, synthetic_search, flag, value, expected):
    code, output = run_cli(tmp_path, flag, value)
    assert code == 0
    assert exported_ids(output) == expected
