"""Startup configuration guards for `python app.py` (local development, Windows included).

Two things went wrong together in local development: a "localhost" Redis URL kept in
backend/.env (or the OS environment) beat the 127.0.0.1 defaults in config.py, and under
eventlet's own DNS resolver "localhost" does not resolve on Windows, so every request
failed with HTTP 500 in Flask-Limiter. These tests pin the two fixes: the OS resolver is
chosen on Windows before eventlet loads, and startup states where each Redis value came from.
"""
import ast
import os
import sys
import types
from pathlib import Path

from app import _redis_config_summary

APP_PY = Path(__file__).resolve().parents[1] / "app.py"


def _run_main_block(monkeypatch, os_name, preset=None):
    """Execute app.py's `if __name__ == "__main__":` block with a stand-in eventlet.

    Returns the value of EVENTLET_NO_GREENDNS at the moment eventlet was imported, which is
    when eventlet decides whether to use its own resolver.
    """
    tree = ast.parse(APP_PY.read_text(encoding="utf-8"))
    block = next(
        node for node in tree.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and getattr(node.test.left, "id", None) == "__name__"
    )
    seen = {}
    fake_eventlet = types.ModuleType("eventlet")
    fake_eventlet.monkey_patch = lambda: seen.setdefault("patched", True)

    environ = dict(preset or {})
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "eventlet":
            seen["greendns_setting_at_import"] = environ.get("EVENTLET_NO_GREENDNS")
            return fake_eventlet
        return real_import(name, *args, **kwargs)

    import builtins
    namespace = {"__name__": "__main__", "__builtins__": {**vars(builtins), "__import__": fake_import}}
    code = compile(ast.Module(body=[block], type_ignores=[]), str(APP_PY), "exec")
    # Pretend to be another OS only for the instant the block runs (the context undoes it
    # before pytest does anything else), so nothing else in the run sees os.name == "nt".
    with monkeypatch.context() as m:
        m.setattr(os, "name", os_name)
        m.setattr(os, "environ", environ)
        m.setitem(sys.modules, "eventlet", fake_eventlet)
        exec(code, namespace)
    assert seen.get("patched"), "app.py must still monkey-patch eventlet first"
    return seen["greendns_setting_at_import"]


def test_windows_uses_the_os_resolver_before_eventlet_loads(monkeypatch):
    assert _run_main_block(monkeypatch, "nt") == "yes"


def test_an_explicit_resolver_choice_is_respected(monkeypatch):
    assert _run_main_block(monkeypatch, "nt", {"EVENTLET_NO_GREENDNS": "no"}) == "no"


def test_other_platforms_keep_eventlets_default_resolver(monkeypatch):
    assert _run_main_block(monkeypatch, "posix") is None


def test_summary_reports_each_value_and_where_it_came_from():
    config = {
        "REDIS_URL": "redis://localhost:6379/0",
        "SOCKETIO_MESSAGE_QUEUE": "redis://localhost:6379/0",
        "CELERY_BROKER_URL": "redis://127.0.0.1:6379/1",
        "CELERY_RESULT_BACKEND": "redis://redis:6379/2",
    }
    # REDIS_URL is what .env says; CELERY_RESULT_BACKEND was set in the OS and differs from it.
    environ = {"REDIS_URL": "redis://localhost:6379/0", "CELERY_RESULT_BACKEND": "redis://redis:6379/2"}
    dotenv_vals = {"REDIS_URL": "redis://localhost:6379/0", "CELERY_RESULT_BACKEND": "redis://localhost:6379/2"}
    line = _redis_config_summary(config, environ, dotenv_vals, r"C:\Dev\ProShifts\backend\.env")
    assert "rate limits and token blocklist localhost:6379/0 [.env]" in line
    assert "Socket.IO queue localhost:6379/0 [.env]" in line  # follows REDIS_URL
    assert line.endswith(r".env file: C:\Dev\ProShifts\backend\.env")
    assert "Celery broker 127.0.0.1:6379/1 [default]" in line
    assert "results redis:6379/2 [OS environment]" in line


def test_summary_never_prints_credentials_and_handles_a_disabled_queue():
    config = {
        "REDIS_URL": "redis://:s3cret-pass@127.0.0.1:6380/3",
        "SOCKETIO_MESSAGE_QUEUE": None,
        "CELERY_BROKER_URL": "redis://user:s3cret-pass@127.0.0.1/1",
        "CELERY_RESULT_BACKEND": "redis://127.0.0.1:notaport/2",
    }
    line = _redis_config_summary(config, {}, {}, None)
    assert "s3cret" not in line and "user" not in line
    assert "127.0.0.1:6380/3" in line
    assert "Socket.IO queue off" in line
    assert "127.0.0.1:6379/1" in line  # port defaults to Redis's
    assert "unreadable URL" in line
    assert ".env file: none found" in line
