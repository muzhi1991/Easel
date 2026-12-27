import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

import web.app as web


@pytest.fixture
def account_state(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "LOGIN_DIR", tmp_path)
    monkeypatch.setattr(web, "LOGIN_PROCESSES", {})
    monkeypatch.setattr(web, "_WHOAMI_CACHE", {})
    monkeypatch.setattr(web, "_WHOAMI_FAILURES", {})
    monkeypatch.setattr(web, "_WHOAMI_LOCK", threading.Lock())
    monkeypatch.setattr(web, "_WHOAMI_TASKS", {})
    return tmp_path


def test_whoami_does_not_start_browser_during_login(account_state, monkeypatch):
    web.LOGIN_PROCESSES["xiaohongshu"] = SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: pytest.fail("login owns profile"))
    result = asyncio.run(web.api_account_whoami("xiaohongshu"))
    assert not result["loggedIn"]
    assert not web._WHOAMI_CACHE


def test_whoami_waits_for_successful_login_to_release_profile(account_state, monkeypatch):
    web._write_login_marker("weixin-channels", "success")
    events = []
    process = SimpleNamespace(poll=lambda: None if not events else 0,
                              wait=lambda **kwargs: events.append("released"))
    web.LOGIN_PROCESSES["weixin-channels"] = process
    def run(*args, **kwargs):
        assert events == ["released"]
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "loggedIn": True, "name": "Own channel", "avatar": "https://self.test/channel.png",
        }))

    monkeypatch.setattr(web.subprocess, "run", run)
    result = asyncio.run(web.api_account_whoami("weixin-channels", force=True))
    assert result["name"] == "Own channel"
    assert result["avatar"] == "https://self.test/channel.png"


def test_whoami_reports_profile_save_timeout_without_caching_empty_identity(account_state, monkeypatch):
    web._write_login_marker("weixin-channels", "success")
    def wait(**kwargs):
        raise web.subprocess.TimeoutExpired("login", 8)

    web.LOGIN_PROCESSES["weixin-channels"] = SimpleNamespace(poll=lambda: None, wait=wait)
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: pytest.fail("profile still locked"))
    with pytest.raises(web.HTTPException) as error:
        asyncio.run(web.api_account_whoami("weixin-channels", force=True))
    assert error.value.status_code == 409
    assert not web._WHOAMI_CACHE


def test_mp_whoami_reads_backend_account_not_configured_label(account_state, monkeypatch):
    web._write_login_marker("wechat-oa-mp", "success")
    monkeypatch.setattr(web, "_wechat_web_account", lambda: {"name": "Configured label"})
    def run(command, **kwargs):
        assert command[-2:] == ["whoami", "--no-proxy"]
        assert command[1].endswith("weixin_mp_stats.py")
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "loggedIn": True, "name": "Actual MP account", "avatar": "https://self.test/mp.png",
        }))

    monkeypatch.setattr(web.subprocess, "run", run)
    result = asyncio.run(web.api_account_whoami("wechat-oa", force=True))
    assert result["name"] == "Actual MP account"
    assert result["avatar"] == "https://self.test/mp.png"
    assert (account_state / "wechat-oa-mp.json").exists()
    assert not (account_state / "wechat-oa.json").exists()


def test_mp_expired_session_can_use_appid_without_faking_backend_login(account_state, monkeypatch):
    web._write_login_marker("wechat-oa-mp", "success")
    monkeypatch.setattr(web, "_wechat_has_credentials", lambda: True)
    monkeypatch.setattr(web, "_wechat_web_account", lambda: {"name": "Configured label"})
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout='{"loggedIn":false,"name":"","avatar":""}'))
    result = asyncio.run(web.api_account_whoami("wechat-oa", force=True))
    assert result == {"loggedIn": True, "name": "Configured label", "avatar": ""}
    assert not (account_state / "wechat-oa-mp.json").exists()


def test_douyin_whoami_does_not_use_model_proxy(account_state, monkeypatch):
    def run(command, **kwargs):
        assert command[-2:] == ["whoami", "--no-proxy"]
        return SimpleNamespace(returncode=0, stdout='{"loggedIn":false,"name":"","avatar":""}')

    monkeypatch.setattr(web.subprocess, "run", run)
    assert not asyncio.run(web.api_account_whoami("douyin", force=True))["loggedIn"]


def test_whoami_network_error_preserves_success_marker(account_state, monkeypatch):
    web._write_login_marker("xiaohongshu", "success")
    initial = (account_state / "xiaohongshu.json").read_bytes()
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout=json.dumps({"loggedIn": False, "error": "maintenance"})))
    with pytest.raises(web.HTTPException) as error:
        asyncio.run(web.api_account_whoami("xiaohongshu"))
    assert error.value.status_code == 502
    assert (account_state / "xiaohongshu.json").read_bytes() == initial
    assert not web._WHOAMI_CACHE


def test_whoami_result_before_new_login_cannot_remove_success_marker(account_state, monkeypatch):
    def run(*args, **kwargs):
        web._write_login_marker("xiaohongshu", "success")
        return SimpleNamespace(returncode=0, stdout='{"loggedIn": false}')

    monkeypatch.setattr(web.subprocess, "run", run)
    assert asyncio.run(web.api_account_whoami("xiaohongshu"))["loggedIn"]
    assert (account_state / "xiaohongshu.json").exists()
    assert not web._WHOAMI_CACHE


def test_whoami_invalid_boolean_is_not_a_verified_logout(account_state, monkeypatch):
    web._write_login_marker("xiaohongshu", "success")
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout='{"loggedIn": "false"}'))
    with pytest.raises(web.HTTPException) as error:
        asyncio.run(web.api_account_whoami("xiaohongshu"))
    assert error.value.status_code == 502
    assert not web._WHOAMI_CACHE


def test_unknown_account_identity_is_not_returned_as_verified_logout(account_state, monkeypatch):
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout='{"loggedIn":false,"name":"","avatar":"","error":"not ready"}'))
    with pytest.raises(web.HTTPException) as error:
        asyncio.run(web.api_account_whoami("weixin-channels", force=True))
    assert error.value.status_code == 502
    assert not web._WHOAMI_CACHE
    assert not (account_state / "weixin-channels.json").exists()


def test_unknown_account_identity_preserves_last_verified_identity(account_state, monkeypatch):
    web._write_login_marker("weixin-channels", "success")
    identity = {"loggedIn": True, "name": "Own channel", "avatar": "https://self.test/channel.png"}
    web._WHOAMI_CACHE["weixin-channels"] = (web.time.time(), identity)
    initial = (account_state / "weixin-channels.json").read_bytes()
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout='{"loggedIn":false,"error":"not ready"}'))
    with pytest.raises(web.HTTPException) as error:
        asyncio.run(web.api_account_whoami("weixin-channels", force=True))
    assert error.value.status_code == 502
    assert web._WHOAMI_CACHE["weixin-channels"][1] == identity
    assert (account_state / "weixin-channels.json").read_bytes() == initial


def test_manual_whoami_bypasses_server_cache(account_state, monkeypatch):
    calls = []
    web._WHOAMI_CACHE["xiaohongshu"] = (web.time.time(), {
        "loggedIn": False, "name": "", "avatar": ""})

    def run(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='{"loggedIn": true}')

    monkeypatch.setattr(web.subprocess, "run", run)
    assert not asyncio.run(web.api_account_whoami("xiaohongshu"))["loggedIn"]
    assert not calls
    assert asyncio.run(web.api_account_whoami("xiaohongshu", force=True))["loggedIn"]
    assert len(calls) == 1
    assert (account_state / "xiaohongshu.json").exists()


def test_confident_logout_removes_expired_marker(account_state, monkeypatch):
    web._write_login_marker("xiaohongshu", "success")
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout='{"loggedIn": false}'))
    assert not asyncio.run(web.api_account_whoami("xiaohongshu"))["loggedIn"]
    assert not (account_state / "xiaohongshu.json").exists()
    assert not web._WHOAMI_CACHE["xiaohongshu"][1]["loggedIn"]


def test_concurrent_account_checks_share_one_browser(account_state, monkeypatch):
    calls = []
    entered = threading.Event()
    release = threading.Event()
    def run(*args, **kwargs):
        calls.append(kwargs)
        entered.set()
        assert release.wait(timeout=2)
        return SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"name":"Me","avatar":""}')

    monkeypatch.setattr(web.subprocess, "run", run)
    async def check():
        first = asyncio.create_task(web.api_account_whoami("xiaohongshu"))
        assert await asyncio.to_thread(entered.wait, 2)
        second = asyncio.create_task(web.api_account_whoami("xiaohongshu", force=True))
        await asyncio.sleep(0)
        release.set()
        return await asyncio.gather(first, second)

    results = asyncio.run(check())
    assert len(calls) == 1
    assert calls[0]["timeout"] == 35
    assert calls[0]["encoding"] == "utf-8"
    assert results[0] == results[1]
    assert not web._WHOAMI_TASKS


def test_incomplete_identity_does_not_stay_cached_for_ten_minutes(account_state, monkeypatch):
    web._write_login_marker("xiaohongshu", "success")
    web._WHOAMI_CACHE["xiaohongshu"] = (web.time.time() - 61, {
        "loggedIn": True, "name": "", "avatar": ""})
    monkeypatch.setattr(web.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout='{"loggedIn":true,"name":"Me","avatar":"https://self.test/avatar"}'))
    result = asyncio.run(web.api_account_whoami("xiaohongshu"))
    assert result["name"] == "Me"
    assert result["avatar"]


@pytest.mark.parametrize("platform", ["weixin-channels", "twitter-x"])
def test_slow_platform_whoami_timeout_covers_navigation_and_settle_budget(
    account_state, monkeypatch, platform
):
    import inspect
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path
    from easel.timeouts import TIMEOUT_ACCOUNT_WHOAMI_SLOW

    wp_path = Path(__file__).resolve().parents[1] / "skills/shared/scripts/web_publisher.py"
    spec = spec_from_file_location("web_publisher_timeout_check", wp_path)
    wp = module_from_spec(spec)
    spec.loader.exec_module(wp)
    cfg = wp.PLATFORMS[platform]
    nav_s = cfg.get("login_navigation_timeout_ms", 10000) / 1000
    if cfg.get("profile") == "ChannelsProfile":
        settle_s = inspect.signature(wp._settle_channels_account).parameters["max_ms"].default / 1000
    else:
        settle_s = cfg.get("login_settle_ms", 7000) / 1000

    seen = {}
    def run(*args, **kwargs):
        seen["timeout"] = kwargs["timeout"]
        return SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"name":"Me","avatar":""}')

    monkeypatch.setattr(web.subprocess, "run", run)
    asyncio.run(web.api_account_whoami(platform, force=True))
    assert seen["timeout"] == TIMEOUT_ACCOUNT_WHOAMI_SLOW
    assert seen["timeout"] >= nav_s + settle_s + 20


def test_hermes_publish_target_rejects_stale_or_failed_whoami_while_preserving_display_cache(
    account_state, monkeypatch
):
    monkeypatch.setattr(web, "_harness_settings", lambda: {"runtime": "hermes"})
    web._write_login_marker("twitter-x", "success")
    now = 10_000.0
    monkeypatch.setattr(web.time, "time", lambda: now)
    web._WHOAMI_CACHE["twitter-x"] = (now, {"loggedIn": True, "name": "DemoX", "avatar": ""})
    version = web._account_version("twitter-x")

    # Fresh verified identity passes.
    web._check_publish_target("twitter-x", version)

    # A subsequent whoami failure (e.g. X page unsettled -> 502) keeps display cache
    # but must block Hermes publish with the old accountVersion.
    monkeypatch.setattr(
        web.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout='{"loggedIn":false,"error":"not ready"}'),
    )
    now = 10_010.0
    with pytest.raises(web.HTTPException) as err:
        asyncio.run(web.api_account_whoami("twitter-x", force=True))
    assert err.value.status_code == 502
    assert web._WHOAMI_CACHE["twitter-x"][1]["name"] == "DemoX"
    with pytest.raises(web.HTTPException) as blocked:
        web._check_publish_target("twitter-x", version)
    assert blocked.value.status_code == 409

    # A fresh successful check after the failure clears the block.
    monkeypatch.setattr(
        web.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"name":"DemoX","avatar":""}'),
    )
    now = 10_020.0
    asyncio.run(web.api_account_whoami("twitter-x", force=True))
    web._check_publish_target("twitter-x", version)

    # Once TTL expires, old cached identity cannot authorize Hermes publish.
    now = 10_020.0 + web.WHOAMI_TTL + 1
    with pytest.raises(web.HTTPException) as expired:
        web._check_publish_target("twitter-x", version)
    assert expired.value.status_code == 409
