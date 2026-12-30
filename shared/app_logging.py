"""Application logger shared by the web and API Lambdas."""

import logging
import sys

from notifications import ContextFormatter, configure_telegram_logging


def get_logger():
    logger = logging.getLogger("app")
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(ContextFormatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s"))
        logger.addHandler(handler)
    # Lambda's root handler would print the same record again without its context.
    logger.propagate = False
    return logger


logger = get_logger()


def configure_logging(settings, *, stage="local"):
    level = logging.INFO if stage == "prod" else logging.DEBUG
    logger.setLevel(level)
    for handler in logger.handlers:
        if isinstance(handler, logging.StreamHandler):
            handler.setLevel(level)
    configure_telegram_logging(logger, settings, stage)
