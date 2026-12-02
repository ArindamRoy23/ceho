"""Process entrypoint. It configures logging, then opens Delibero's database."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

from dotenv import load_dotenv

from ceho.logging import configure, get_logger
from delibero.config import INVALID_LOG_LEVEL, ConfigurationError, Settings, log_level
from delibero.db import create_database_engine, database_reachable

logger = get_logger(__name__)


def run(environment: Mapping[str, str] | None = None) -> int:
    """Start the process. Return 0 when the database accepts a connection.

    Logging is configured before settings are read and before the engine is
    opened. An unknown ``LOG_LEVEL`` exits before either of those. This
    function does not listen on a socket and does not create tables.
    """
    if environment is None:
        load_dotenv()
        source: Mapping[str, str] = os.environ
    else:
        source = environment
    try:
        level = log_level(source)
    except ConfigurationError:
        sys.stderr.write(INVALID_LOG_LEVEL + "\n")
        return 1
    configure({"CEHO_LOG_LEVEL": level})
    try:
        settings = Settings.from_environment(source)
    except ConfigurationError as error:
        logger.critical("process exiting", error=str(error))
        return 1
    engine = create_database_engine(settings.database_url)
    try:
        if not database_reachable(engine):
            logger.critical("process exiting", error="database unreachable")
            return 1
    finally:
        engine.dispose()
    logger.info("process ready")
    return 0


def main() -> None:
    """Run from the console script."""
    raise SystemExit(run())
