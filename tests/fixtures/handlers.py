import logging
import os
import time

from helper_mod import greet  # resolved through -l / library_paths

logger = logging.getLogger()


def handler(event, context):
    logger.info("got event %s", event)
    print("print() should land on stderr, not in the result")
    return {
        "greeting": greet(event.get("name", "world")),
        "remaining_ms": context.get_remaining_time_in_millis(),
        "function_name": context.function_name,
        "request_id": context.aws_request_id,
        "env": os.environ.get("MY_VAR"),
        "region": os.environ.get("AWS_REGION"),
    }


def boom(event, context):
    raise ValueError("bad input")


def slow(event, context):
    time.sleep(10)
    return "never"


def unserializable(event, context):
    return {"s": {1, 2}}


def exits(event, context):
    os._exit(3)
