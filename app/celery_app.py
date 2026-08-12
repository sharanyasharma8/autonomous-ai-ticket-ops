"""
Celery application instance.

Broker and result backend both point at Redis (simplest correct choice
for this scale - no need for a separate result backend yet). Workers
import tasks via `include`, not via FastAPI importing them - keeps the
web process and worker process decoupled the way they'll actually run
in production (separate ECS services).
"""
from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "ticket_ops",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # Overridden to True in tests (see tests/conftest.py) so task logic
    # can be exercised without a running Redis broker.
    task_always_eager=False,
)
