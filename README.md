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

### Limitations

This tool runs your handler with **your machine's Python and installed packages**,
not inside the Lambda runtime. Things it does not do:

- **Different OS and Python.** It runs on your OS (often macOS) with whatever Python
  you installed it under, which may be a version Lambda doesn't offer yet.
- **Compiled packages may differ.** Packages with compiled parts (psycopg2,
  cryptography, pydantic-core, numpy, …) use your machine's builds. Code that works
  here can still fail on Lambda's Linux builds; `sam build` catches this.
- **No limits on memory, payload size or startup.** `--memory` sets
  `context.memory_limit_in_mb` but doesn't cap memory use. The 6 MB request/response
  limit isn't enforced, and import time isn't held to Lambda's 10-second init limit.
- **Full file system access.** The handler can read and write anywhere. In Lambda the
  code directory is read-only and only `/tmp` is writable.
- **Working directory isn't changed.** Lambda runs your handler from the code
  directory (`/var/task`). Here it runs from wherever you start the command, so a
  relative path like `open("config.json")` only works if you run from that folder.
- **No `template.yaml` and no automatic layers.** Pass the handler, timeout and env
  vars as flags, and add each layer's `python/` folder with `-l`.
- **No API Gateway or invoke endpoint, and no event generator.** There is no
  equivalent of `sam local start-api`, `sam local start-lambda` or
  `sam local generate-event`.
- **No X-Ray trace header, Lambda extensions or Lambda Insights.**
- **No `pdb` from the CLI.** The handler runs in a child process with no terminal
  input, so `breakpoint()` won't stop. Use the `call()` API from a test or your IDE
  to debug.
- **Local AWS credentials.** boto3 calls use the credentials in your shell, not the
  function's role, so a call that works here can still be denied in AWS. SAM behaves
  the same way.

### Compared with `sam local invoke`

[AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/using-sam-cli-local-invoke.html)
runs your function in a Docker container built from AWS's Lambda runtime image, so it
is much closer to production. This tool is for the fast edit-and-run loop; use SAM
before you deploy.

| | python-lambda-local | `sam local invoke` |
| --- | --- | --- |
| Needs Docker | No | Yes |
| Time per run | About 100 ms | A few seconds (container start) |
| OS / Python | Your machine's | Amazon Linux, the runtime in your template |
| Compiled packages | Your machine's builds | Linux builds via `sam build` |
| CPU architecture | Your machine's | arm64 or x86_64, per template |
| Configuration | CLI flags | `template.yaml` |
| Layers | Manual, via `-l` | Automatic |
| Memory limit | Not enforced | Enforced |
| File system | Unrestricted | Read-only code, writable `/tmp` |
| Working directory | Where you run it | Code directory |
| Timeouts stop the handler | Yes | Yes |
| Lambda-style error responses | Yes | Yes |
| API Gateway / invoke endpoint | No | `start-api` / `start-lambda` |
| Run inside pytest | Yes, via `call()` | No |
| Result on stdout, logs on stderr | Yes | Mixed with SAM's own output |

A good split: run `python-lambda-local` (or `call()` in your tests) while writing
the handler, then `sam build && sam local invoke` before deploying, especially when
you depend on compiled packages, layers or API Gateway.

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
