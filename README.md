# python-lambda-local (modern)

[![test](https://github.com/sampritavh/python-lambda-local/actions/workflows/test.yml/badge.svg)](https://github.com/sampritavh/python-lambda-local/actions/workflows/test.yml)

Run AWS Lambda Python handlers on your machine. A modern, dependency-free
replacement for [python-lambda-local](https://pypi.org/project/python-lambda-local/)
that works on Python 3.9 through 3.15.

Same CLI name (`python-lambda-local`), same flags, same `lambda_local.main.call` /
`lambda_local.context.Context` API, so existing scripts and tests keep working.

## Install (once)

```bash
uv tool install git+https://github.com/sampritavh/python-lambda-local
```

or with pip: `pip install git+https://github.com/sampritavh/python-lambda-local`.

To pin the interpreter your Lambda runtime uses, e.g. python3.13:

```bash
uv tool install --python 3.13 --force git+https://github.com/sampritavh/python-lambda-local
```

## CLI

```bash
python-lambda-local -f lambda_handler -t 10 -e examples/env.json examples/hello.py examples/event.json
```

| Flag | Meaning |
| --- | --- |
| `file` | handler file |
| `event` | event JSON file; `-` reads stdin; omit for `{}` |
| `-f, --function` | handler function (default `handler`) |
| `-t, --timeout` | seconds before the run is killed (default 3) |
| `-l, --library` | extra dir on `sys.path` (repeatable, or `:`-separated), e.g. your `package/` or a layer's `python/` dir |
| `-e, --environment-variables` | JSON env file: flat `{"K":"V"}`, Lambda-style `{"Variables":{...}}`, or SAM `--env-vars` style `{"Parameters":{...},"<FunctionName>":{...}}` |
| `--env KEY=VALUE` | set one env var (repeatable, wins over `-e`) |
| `-a, --arn-string` | `context.invoked_function_arn` |
| `-v, --version-name` | `context.function_version` |
| `-n, --function-name` | `context.function_name` (default: file stem) |
| `-m, --memory` | `context.memory_limit_in_mb` |
| `-r, --region` | region for the default ARN and `AWS_REGION` (an existing `AWS_REGION` in your shell wins) |
| `--log-level` | root logger level in the handler (default INFO) |
| `-q, --quiet` | hide START/END/REPORT lines |
| `--compact` | one-line JSON result |

The function result (or Lambda-style error object) goes to **stdout**; logs,
`print()` output and START/END/REPORT go to **stderr**, so you can pipe:

```bash
python-lambda-local -q -f lambda_handler examples/hello.py examples/event.json | jq -r .body
```

Exit code is 0 on success, 1 on handler error/timeout, 2 on bad arguments.

### How it behaves like Lambda

- Each run gets a fresh **spawned process**: no state leaks between runs, and a
  timeout really kills the handler (`Sandbox.Timedout`).
- Module import time is not counted against the timeout (Lambda's init phase).
- Lambda's reserved env vars are set (`AWS_LAMBDA_FUNCTION_NAME`, `AWS_REGION`,
  `LAMBDA_TASK_ROOT`, `_HANDLER`, …); the handler's directory is on `sys.path`.
- Errors come back as `errorMessage` / `errorType` / `stackTrace`, including
  `Runtime.ImportModuleError`, `Runtime.MarshalError` (non-JSON return value) and
  `Runtime.ExitError` (process died).
- Logging uses Lambda's `[LEVEL] timestamp request-id message` format.

Not emulated: the 6 MB payload cap, memory limits, `/tmp` size, the real AWS
runtime image. Use `sam local invoke` when you need those.

## Python API

```python
from lambda_local.main import call, invoke
from lambda_local.context import Context

# In-process, for unit tests (compatible with the original package):
result, error_type = call(my_handler, {"key": "value"}, Context(5), {"STAGE": "test"})

# Isolated process, same as the CLI:
res = invoke("app.py", {"key": "value"}, "lambda_handler", Context(5), {"STAGE": "test"}, ["package"])
res.ok, res.result, res.error_type, res.duration_ms
```

## Development

```bash
git clone https://github.com/sampritavh/python-lambda-local
cd python-lambda-local
uv sync && uv run pytest
```

Issues and pull requests are welcome.

## Credits

Inspired by [HDE/python-lambda-local](https://github.com/HDE/python-lambda-local),
which this project keeps CLI- and API-compatible with. This is an independent
rewrite, not a fork.

## License

MIT
