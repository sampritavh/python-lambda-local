"""Invoke a Lambda handler locally, the way the Lambda Python runtime would.

Each CLI invocation runs the handler in a fresh *spawned* process, so module-level
state, environment variables and ``sys.path`` changes never leak between runs and a
handler that exceeds its timeout can actually be killed.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import multiprocessing
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from lambda_local.context import Context

LOG_FORMAT = "[%(levelname)s]\t%(asctime)s.%(msecs)03dZ\t%(aws_request_id)s\t%(message)s"
LOG_DATEFMT = "%Y-%m-%dT%H:%M:%S"


# --------------------------------------------------------------------------- helpers


def _error_payload(exc: BaseException, error_type: Optional[str] = None) -> Dict[str, Any]:
    """Shape an exception the way Lambda reports it in the invocation response."""
    tb = traceback.extract_tb(exc.__traceback__)
    return {
        "errorMessage": str(exc),
        "errorType": error_type or type(exc).__name__,
        "requestId": "",
        "stackTrace": traceback.format_list(tb),
    }


def _lambda_env(context: Context, task_root: str) -> Dict[str, str]:
    """Reserved environment variables the Lambda runtime sets."""
    return {
        "AWS_LAMBDA_FUNCTION_NAME": context.function_name,
        "AWS_LAMBDA_FUNCTION_VERSION": context.function_version,
        "AWS_LAMBDA_FUNCTION_MEMORY_SIZE": str(context.memory_limit_in_mb),
        "AWS_LAMBDA_LOG_GROUP_NAME": context.log_group_name,
        "AWS_LAMBDA_LOG_STREAM_NAME": context.log_stream_name,
        "AWS_EXECUTION_ENV": f"AWS_Lambda_python{sys.version_info.major}.{sys.version_info.minor}",
        "LAMBDA_TASK_ROOT": task_root,
        "LAMBDA_RUNTIME_DIR": task_root,
        "_HANDLER": "",
    }


def _region_from_arn(arn: str) -> Optional[str]:
    parts = arn.split(":")
    return parts[3] if len(parts) > 3 and parts[3] else None


def load_handler(file_path: str, function_name: str) -> Callable[[Any, Any], Any]:
    """Import ``file_path`` as a module (registered under its stem) and return the handler."""
    path = Path(file_path).resolve()
    module_name = path.stem
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    # Register before exec so dataclasses, pickling and self-imports behave normally.
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    try:
        handler = getattr(module, function_name)
    except AttributeError:
        raise AttributeError(f"Handler '{function_name}' missing on module '{module_name}'") from None
    if not callable(handler):
        raise TypeError(f"'{module_name}.{function_name}' is not callable")
    return handler


def _max_rss_mb() -> Optional[int]:
    try:
        import resource
    except ImportError:  # Windows
        return None
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes, Linux reports kilobytes.
    return int(rss / (1024 * 1024)) if sys.platform == "darwin" else int(rss / 1024)


class _RequestIdFilter(logging.Filter):
    def __init__(self, request_id: str) -> None:
        super().__init__()
        self.request_id = request_id

    def filter(self, record: logging.LogRecord) -> bool:
        record.aws_request_id = self.request_id
        return True


def _configure_logging(request_id: str, level: str) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
    handler.addFilter(_RequestIdFilter(request_id))
    logging.Formatter.converter = time.gmtime
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())


# --------------------------------------------------------------------------- child process


def _child_main(conn, file_path, function_name, event, ctx_kwargs, env, lib_paths, log_level):
    """Runs inside the spawned process. Sends exactly one result tuple back over ``conn``."""
    # Keep the parent's stdout clean for the function result: handler print()s go to stderr.
    sys.stdout = sys.stderr
    os.environ.update(env)

    task_root = str(Path(file_path).resolve().parent)
    for p in reversed([task_root, *lib_paths]):
        if p not in sys.path:
            sys.path.insert(0, p)

    context = Context(**ctx_kwargs)
    _configure_logging(context.aws_request_id, log_level)

    try:
        handler = load_handler(file_path, function_name)
    except BaseException as exc:  # noqa: BLE001 - mirror runtime: any import failure is reported
        conn.send(("error", _error_payload(exc, "Runtime.ImportModuleError"), _max_rss_mb()))
        return

    conn.send(("started", None, None))
    context._start()
    try:
        result = handler(event, context)
    except BaseException as exc:  # noqa: BLE001 - SystemExit etc. are failures in Lambda too
        traceback.print_exc()
        conn.send(("error", _error_payload(exc), _max_rss_mb()))
        return

    try:
        payload = json.dumps(result)
    except (TypeError, ValueError) as exc:
        err = {
            "errorMessage": f"Unable to marshal response: {exc}",
            "errorType": "Runtime.MarshalError",
            "requestId": "",
            "stackTrace": [],
        }
        conn.send(("error", err, _max_rss_mb()))
        return
    conn.send(("ok", payload, _max_rss_mb()))


# --------------------------------------------------------------------------- public API


@dataclass
class InvokeResult:
    ok: bool
    result: Any  # handler return value on success, Lambda-style error dict on failure
    error_type: Optional[str]
    duration_ms: float
    max_memory_mb: Optional[int]
    timed_out: bool = False


def invoke(
    file_path: str,
    event: Any,
    function_name: str = "handler",
    context: Optional[Context] = None,
    environment_variables: Optional[Dict[str, str]] = None,
    library_paths: Iterable[str] = (),
    log_level: str = "INFO",
) -> InvokeResult:
    """Run ``function_name`` from ``file_path`` in an isolated process and return the outcome."""
    context = context or Context(3)
    task_root = str(Path(file_path).resolve().parent)

    env = _lambda_env(context, task_root)
    env["_HANDLER"] = f"{Path(file_path).stem}.{function_name}"
    region = _region_from_arn(context.invoked_function_arn)
    if region:
        env["AWS_REGION"] = os.environ.get("AWS_REGION", region)
        env["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION", region)
    env.update({k: str(v) for k, v in (environment_variables or {}).items()})

    lib_paths = [str(Path(p).resolve()) for p in library_paths]
    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(
        target=_child_main,
        args=(child_conn, str(Path(file_path).resolve()), function_name, event,
              context.to_dict(), env, lib_paths, log_level),
        daemon=True,
    )
    proc.start()
    child_conn.close()

    def _recv(timeout: Optional[float]):
        if parent_conn.poll(timeout):
            try:
                return parent_conn.recv()
            except EOFError:
                return None
        return "timeout"

    # Phase 1: process start-up + module import (Lambda's "init", not billed to the timeout).
    msg = _recv(None)
    start = time.monotonic()
    if msg is not None and msg != "timeout" and msg[0] == "started":
        msg = _recv(context.timeout_in_seconds)
    duration_ms = (time.monotonic() - start) * 1000

    if msg == "timeout":
        proc.terminate()
        proc.join(5)
        err = {
            "errorMessage": f"Task timed out after {context.timeout_in_seconds:.2f} seconds",
            "errorType": "Sandbox.Timedout",
        }
        return InvokeResult(False, err, "Sandbox.Timedout", duration_ms, None, timed_out=True)

    proc.join(5)
    if msg is None:
        err = {
            "errorMessage": f"Runtime exited with exit code {proc.exitcode}",
            "errorType": "Runtime.ExitError",
        }
        return InvokeResult(False, err, "Runtime.ExitError", duration_ms, None)

    status, payload, max_mem = msg
    if status == "ok":
        return InvokeResult(True, json.loads(payload), None, duration_ms, max_mem)
    return InvokeResult(False, payload, payload.get("errorType"), duration_ms, max_mem)


def call(
    func: Callable[[Any, Any], Any],
    event: Any,
    context: Context,
    environment_variables: Optional[Dict[str, str]] = None,
) -> Tuple[Any, Optional[str]]:
    """Call an already-imported handler in-process (handy inside unit tests).

    Compatible with ``lambda_local.main.call`` from python-lambda-local: returns
    ``(result, None)`` on success or ``(error_dict, error_type)`` on failure.
    A handler that overruns ``context`` is reported as timed out, but since it runs in
    a thread it cannot be killed; use :func:`invoke` when you need hard isolation.
    """
    saved = {k: os.environ.get(k) for k in (environment_variables or {})}
    os.environ.update({k: str(v) for k, v in (environment_variables or {}).items()})
    outcome: Dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["result"] = func(event, context)
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    try:
        context._start()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(context.timeout_in_seconds)
        if worker.is_alive():
            return (
                {"errorMessage": f"Task timed out after {context.timeout_in_seconds:.2f} seconds",
                 "errorType": "Sandbox.Timedout"},
                "Sandbox.Timedout",
            )
        if "error" in outcome:
            payload = _error_payload(outcome["error"])
            return payload, payload["errorType"]
        return outcome.get("result"), None
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# --------------------------------------------------------------------------- CLI


def _read_json_arg(value: Optional[str], what: str) -> Any:
    if value is None:
        return {}
    try:
        if value == "-":
            return json.load(sys.stdin)
        return json.loads(Path(value).read_text())
    except FileNotFoundError:
        raise SystemExit(f"error: {what} file not found: {value}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"error: {what} file {value} is not valid JSON: {exc}")


def _load_env_file(path: Optional[str], function_name: str) -> Dict[str, str]:
    """Accepts a flat {"K": "V"} file, a {"Variables": {...}} file (Lambda API shape), or a
    SAM ``--env-vars`` file ({"Parameters": {...}} and/or {"<FunctionName>": {...}})."""
    if not path:
        return {}
    data = _read_json_arg(path, "environment variables")
    if not isinstance(data, dict):
        raise SystemExit("error: environment variables file must contain a JSON object")
    if isinstance(data.get("Variables"), dict):
        return {k: str(v) for k, v in data["Variables"].items()}
    if any(isinstance(v, dict) for v in data.values()):
        merged: Dict[str, str] = {}
        merged.update(data.get("Parameters", {}))
        merged.update(data.get(function_name, {}))
        return {k: str(v) for k, v in merged.items()}
    return {k: str(v) for k, v in data.items()}


def _parse_kv(items: List[str]) -> Dict[str, str]:
    out = {}
    for item in items:
        if "=" not in item:
            raise SystemExit(f"error: --env expects KEY=VALUE, got {item!r}")
        k, v = item.split("=", 1)
        out[k] = v
    return out


def build_parser() -> argparse.ArgumentParser:
    from lambda_local import __version__

    p = argparse.ArgumentParser(
        prog="python-lambda-local",
        description="Run an AWS Lambda Python handler locally.",
    )
    p.add_argument("file", help="Python file containing the handler")
    p.add_argument("event", nargs="?", help="JSON event file ('-' reads stdin; omitted = {})")
    p.add_argument("-f", "--function", default="handler", help="handler function name (default: handler)")
    p.add_argument("-t", "--timeout", type=float, default=3, help="seconds before the invocation is killed (default: 3)")
    p.add_argument("-l", "--library", action="append", default=[],
                   help=f"extra dir to put on sys.path; repeatable or {os.pathsep}-separated")
    p.add_argument("-e", "--environment-variables", help="JSON file of environment variables")
    p.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="set one env var (repeatable)")
    p.add_argument("-a", "--arn-string", help="ARN reported as context.invoked_function_arn")
    p.add_argument("-v", "--version-name", help="value of context.function_version (default: $LATEST)")
    p.add_argument("-n", "--function-name", help="value of context.function_name (default: file stem)")
    p.add_argument("-m", "--memory", type=int, default=128, help="context.memory_limit_in_mb (default: 128)")
    p.add_argument("-r", "--region", help="region used in the default ARN / AWS_REGION")
    p.add_argument("--log-level", default="INFO", help="root logger level inside the handler (default: INFO)")
    p.add_argument("-q", "--quiet", action="store_true", help="suppress START/END/REPORT lines")
    p.add_argument("--compact", action="store_true", help="print the result as compact JSON")
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if not Path(args.file).is_file():
        print(f"error: handler file not found: {args.file}", file=sys.stderr)
        return 2

    function_name = args.function_name or Path(args.file).stem
    event = _read_json_arg(args.event, "event")
    env = _load_env_file(args.environment_variables, function_name)
    env.update(_parse_kv(args.env))
    libs = [p for entry in args.library for p in entry.split(os.pathsep) if p]

    context = Context(
        args.timeout,
        arn_string=args.arn_string,
        version_name=args.version_name,
        function_name=function_name,
        memory_limit_in_mb=args.memory,
        region=args.region,
    )
    rid = context.aws_request_id
    if not args.quiet:
        print(f"START RequestId: {rid} Version: {context.function_version}", file=sys.stderr)

    res = invoke(args.file, event, args.function, context, env, libs, args.log_level)

    if res.timed_out:
        print(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())}Z {rid} "
              f"Task timed out after {context.timeout_in_seconds:.2f} seconds", file=sys.stderr)
    if not args.quiet:
        mem = f"{res.max_memory_mb} MB" if res.max_memory_mb is not None else "n/a"
        print(f"END RequestId: {rid}", file=sys.stderr)
        print(f"REPORT RequestId: {rid}\tDuration: {res.duration_ms:.2f} ms\t"
              f"Billed Duration: {max(1, int(res.duration_ms + 0.999))} ms\t"
              f"Memory Size: {context.memory_limit_in_mb} MB\tMax Memory Used: {mem}", file=sys.stderr)

    out = res.result
    if not res.ok and isinstance(out, dict):
        out = {**out, "requestId": rid} if "requestId" in out else out
    print(json.dumps(out, separators=(",", ":")) if args.compact else json.dumps(out, indent=2, default=str))
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
