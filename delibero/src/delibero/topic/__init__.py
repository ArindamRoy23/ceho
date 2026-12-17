"""Topic reports. The poller assigns session memories and edits one document per topic.

``report`` is the linked document and the editor tools. ``store`` is the tables,
the queries, and the leases. ``catalog`` chooses the delta and merges routes.
``run`` is the poller and the handlers that name a subject or open a report.
The ingest pipeline does not write these tables. Startup does not create them.
The Alembic revision does.
"""
