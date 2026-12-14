import os
from dotenv import load_dotenv
from celery import Celery
from flask import Flask

load_dotenv()


def make_celery(app: Flask) -> Celery:
    broker_url = os.environ.get(
        "CELERY_BROKER_URL",
        os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    )
    result_backend = os.environ.get("CELERY_RESULT_BACKEND", broker_url)

    celery = Celery(app.import_name, broker=broker_url, backend=result_backend)
    celery.conf.update(app.config)

    # Ensure REDIS_URL / CELERY_BROKER_URL isn't overwritten by localhost defaults in app.config
    celery.conf.broker_url = broker_url
    celery.conf.result_backend = result_backend

    # Automated Schedule: Dispatcher task every 20 minutes
    celery.conf.beat_schedule = {
        "price-check-heartbeat": {
            "task": "app.run_scheduled_checks",
            "schedule": 1200.0,
        },
    }

    # Stability & Memory Settings
    celery.conf.timezone = "Africa/Johannesburg"
    celery.conf.worker_max_tasks_per_child = 50
    celery.conf.task_acks_late = True
    celery.conf.task_reject_on_worker_lost = True
    celery.conf.worker_prefetch_multiplier = 1

    class FlaskTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = FlaskTask
    return celery