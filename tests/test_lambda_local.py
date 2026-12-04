import json
import time
from pathlib import Path

import pytest

from lambda_local import Context, call, invoke
from lambda_local.main import main

FIX = Path(__file__).parent / "fixtures"
HANDLERS = str(FIX / "handlers.py")
LIB = str(FIX / "lib")


def test_invoke_success_with_env_and_library():
    ctx = Context(5, function_name="greeter", region="eu-west-1")
    res = invoke(HANDLERS, {"name": "sam"}, "handler", ctx, {"MY_VAR": "x"}, [LIB])
    assert res.ok, res.result
    assert res.result["greeting"] == "hello sam"
    assert res.result["env"] == "x"
    assert res.result["region"] == "eu-west-1"
    assert res.result["function_name"] == "greeter"
    assert res.result["request_id"] == ctx.aws_request_id
    assert 0 < res.result["remaining_ms"] <= 5000


def test_invoke_handler_exception():
    res = invoke(HANDLERS, {}, "boom", Context(5), library_paths=[LIB])
    assert not res.ok
    assert res.error_type == "ValueError"
    assert res.result["errorMessage"] == "bad input"
    assert res.result["stackTrace"]


def test_invoke_timeout_kills_process():
    t0 = time.monotonic()
    res = invoke(HANDLERS, {}, "slow", Context(1), library_paths=[LIB])
    assert res.timed_out and res.error_type == "Sandbox.Timedout"
    assert time.monotonic() - t0 < 6


def test_invoke_marshal_error():
    res = invoke(HANDLERS, {}, "unserializable", Context(5), library_paths=[LIB])
    assert res.error_type == "Runtime.MarshalError"


def test_invoke_hard_exit():
    res = invoke(HANDLERS, {}, "exits", Context(5), library_paths=[LIB])
    assert res.error_type == "Runtime.ExitError"


def test_invoke_import_error_without_library():
    res = invoke(HANDLERS, {}, "handler", Context(5))
    assert res.error_type == "Runtime.ImportModuleError"
    assert "helper_mod" in res.result["errorMessage"]


def test_missing_handler_name():
    res = invoke(HANDLERS, {}, "nope", Context(5), library_paths=[LIB])
    assert res.error_type == "Runtime.ImportModuleError"


def test_call_in_process():
    def h(event, context):
        return {"n": event["n"] * 2}

    assert call(h, {"n": 21}, Context(3)) == ({"n": 42}, None)

    def bad(event, context):
        raise KeyError("k")

    result, err = call(bad, {}, Context(3))
    assert err == "KeyError"


def test_call_restores_env(monkeypatch):
    monkeypatch.delenv("TMP_LL", raising=False)
    import os

    seen = {}
    call(lambda e, c: seen.setdefault("v", os.environ.get("TMP_LL")), {}, Context(3), {"TMP_LL": "1"})
    assert seen["v"] == "1"
    assert "TMP_LL" not in os.environ


def test_cli_end_to_end(tmp_path, capsys):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"name": "cli"}))
    env = tmp_path / "env.json"
    env.write_text(json.dumps({"Variables": {"MY_VAR": "from-file"}}))
    rc = main([HANDLERS, str(event), "-l", LIB, "-e", str(env), "-t", "5"])
    out, err = capsys.readouterr()
    assert rc == 0
    body = json.loads(out)
    assert body["greeting"] == "hello cli"
    assert body["env"] == "from-file"
    assert "REPORT RequestId" in err


def test_cli_error_exit_code(capsys):
    rc = main([HANDLERS, "-f", "boom", "-l", LIB, "-q"])
    out, _ = capsys.readouterr()
    assert rc == 1
    assert json.loads(out)["errorType"] == "ValueError"


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"A": 1}, {"A": "1"}),
        ({"Variables": {"A": "x"}}, {"A": "x"}),
        ({"Parameters": {"A": "p", "B": "p"}, "handlers": {"B": "f"}}, {"A": "p", "B": "f"}),
    ],
)
def test_env_file_shapes(tmp_path, payload, expected):
    from lambda_local.main import _load_env_file

    f = tmp_path / "env.json"
    f.write_text(json.dumps(payload))
    assert _load_env_file(str(f), "handlers") == expected
