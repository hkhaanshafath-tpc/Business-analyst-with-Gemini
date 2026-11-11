import logging
import sys

from . import config

# Configure logging if handlers are not already attached
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL, logging.INFO),
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )

try:
    from . import agent

    __all__ = ["agent"]
except ImportError:
    agent = None
    __all__ = []

