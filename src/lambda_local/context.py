"""A stand-in for the Lambda ``context`` object handed to every handler."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

DEFAULT_REGION = "us-east-1"
DEFAULT_ACCOUNT = "123456789012"


@dataclass
class CognitoIdentity:
    cognito_identity_id: Optional[str] = None
    cognito_identity_pool_id: Optional[str] = None


@dataclass
class ClientContext:
    client: Any = None
    custom: Any = None
    env: Any = None


class Context:
    """Mirrors the attributes and methods of the real Lambda context object.

    The positional signature matches the original python-lambda-local:
    ``Context(timeout_in_seconds, arn_string=None, version_name=None, function_name=None)``.
    """

    def __init__(
        self,
        timeout_in_seconds: float = 3,
        arn_string: Optional[str] = None,
        version_name: Optional[str] = None,
        function_name: Optional[str] = None,
        memory_limit_in_mb: int = 128,
        aws_request_id: Optional[str] = None,
        region: Optional[str] = None,
        identity: Optional[CognitoIdentity] = None,
        client_context: Optional[ClientContext] = None,
    ) -> None:
        self.timeout_in_seconds = float(timeout_in_seconds)
        self.function_name = function_name or "lambda_local"
        self.function_version = version_name or "$LATEST"
        region = region or DEFAULT_REGION
        self.invoked_function_arn = arn_string or (
            f"arn:aws:lambda:{region}:{DEFAULT_ACCOUNT}:function:{self.function_name}"
        )
        self.memory_limit_in_mb = int(memory_limit_in_mb)
        self.aws_request_id = aws_request_id or str(uuid.uuid4())
        self.log_group_name = f"/aws/lambda/{self.function_name}"
        self.log_stream_name = time.strftime("%Y/%m/%d/") + f"[{self.function_version}]" + uuid.uuid4().hex
        self.identity = identity or CognitoIdentity()
        self.client_context = client_context
        self._deadline: Optional[float] = None

    # The clock starts when the invocation starts, not when the object is built.
    def _start(self) -> None:
        self._deadline = time.monotonic() + self.timeout_in_seconds

    def get_remaining_time_in_millis(self) -> int:
        if self._deadline is None:
            self._start()
        return max(0, int((self._deadline - time.monotonic()) * 1000))

    # Lambda exposes this as a plain attribute; keep it cheap to pickle.
    def to_dict(self) -> dict:
        return {
            "timeout_in_seconds": self.timeout_in_seconds,
            "arn_string": self.invoked_function_arn,
            "version_name": self.function_version,
            "function_name": self.function_name,
            "memory_limit_in_mb": self.memory_limit_in_mb,
            "aws_request_id": self.aws_request_id,
        }

    def __repr__(self) -> str:
        return (
            f"Context(function_name={self.function_name!r}, aws_request_id={self.aws_request_id!r}, "
            f"timeout_in_seconds={self.timeout_in_seconds})"
        )
