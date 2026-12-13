import os

from celery import Celery
from flask import Flask


def make_celery(app: Flask) -> Celery:
    broker_url = os.environ.get(
        "CELERY_BROKER_URL",
        os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    )
    result_backend = os.environ.get("CELERY_RESULT_BACKEND", broker_url)
    celery = Celery(app.import_name, broker=broker_url, backend=result_backend)
    celery.conf.update(app.config)

    class FlaskTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = FlaskTask
    return celery
