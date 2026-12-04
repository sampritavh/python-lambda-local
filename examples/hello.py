import json
import logging
import os

logger = logging.getLogger()


def lambda_handler(event, context):
    logger.info("Remaining time: %s ms", context.get_remaining_time_in_millis())
    return {
        "statusCode": 200,
        "body": json.dumps({"message": f"Hello {event.get('name', 'world')}", "stage": os.environ.get("STAGE")}),
    }
