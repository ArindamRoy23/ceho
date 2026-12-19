"""Topics HTTP process. The ingest worker does not bind this socket."""

from __future__ import annotations

from collections.abc import Mapping

import uvicorn

from delibero.api.app import create_app
from delibero.api.settings import ApiSettings
from delibero.api.upstream import CehoClient
from delibero.config import ConfigurationError, process_environment
from delibero.logging import LoggingConfigurationError, configure, get_logger
from delibero.utils.db import create_database_engine, database_reachable
from delibero.utils.qdrant.transport import QdrantHttpTransport

logger = get_logger(__name__)


def run(environment: Mapping[str, str] | None = None) -> int:
    """Configure logging, check the database, and serve the Topics API."""
    source = process_environment(environment)
    try:
        configure(source)
    except LoggingConfigurationError:
        return 1
    try:
        settings = ApiSettings.from_environment(source)
    except ConfigurationError as error:
        logger.critical("process exiting", error=str(error))
        return 1
    engine = create_database_engine(settings.database_url)
    try:
        if not database_reachable(engine):
            logger.critical("process exiting", error="database unreachable")
            return 1
        app = create_app(
            engine=engine,
            identity=CehoClient(settings.ceho_url),
            qdrant=QdrantHttpTransport(settings.qdrant_url),
        )
        logger.info("process ready", host=settings.host, port=settings.port)
        uvicorn.run(app, host=settings.host, port=settings.port, log_config=None)
        logger.info("process stopped")
        return 0
    except OSError as error:
        logger.critical("process exiting", error=str(error))
        return 1
    finally:
        engine.dispose()


def main() -> None:
    """Run from the console script."""
    raise SystemExit(run())
