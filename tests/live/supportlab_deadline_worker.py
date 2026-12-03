"""Explicit acceptance-only worker profile: real progress and real hard limit.

Runs only when mounted into a freshly owned Lab. It uses the product task body,
HTTP client and business store. The controller creates the additional progress
table; only this executing worker writes its computed prefix.
"""

import hashlib
import json

from sqlalchemy import text

from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_downstream import DownstreamClient
from techresearch.supportlab_logs import LabEventLogger
from techresearch.supportlab_storage import LabTaskStore, make_lab_sessions
from techresearch.supportlab_tasks import create_celery_app, register_lab_task


def main():
    config = SupportLabSettings()
    sessions = make_lab_sessions(config)

    class WithProgress(DownstreamClient):
        def process(self, value, *, task_id):
            # Actual deterministic work from the received input. This is a
            # prefix produced before the HTTP request, not an HTTP response.
            prefix = value[:max(1, len(value) // 2)].upper()
            with sessions.begin() as session:
                session.execute(text("INSERT INTO public.validation_progress(task_id, output, output_sha256) "
                                     "VALUES (:task, :output, :hash) ON CONFLICT DO NOTHING"),
                                {"task": task_id, "output": prefix, "hash": hashlib.sha256(prefix.encode()).hexdigest()})
            print(json.dumps({"event": "validation.computed_prefix_saved", "task_id": task_id,
                              "output_sha256": hashlib.sha256(prefix.encode()).hexdigest()}), flush=True)
            return super().process(value, task_id=task_id)

    app = create_celery_app(config)
    app.conf.update(result_backend=config.broker_url.rsplit("/", 1)[0] + "/1",
                    task_time_limit=4, task_store_errors_even_if_ignored=True)
    task = register_lab_task(app, LabTaskStore(sessions), WithProgress(config), LabEventLogger(config.log_dir, "worker"))
    task.store_errors_even_if_ignored = True
    app.worker_main(["worker", "--pool=prefork", "--concurrency=1", "--time-limit=4", "--loglevel=INFO",
                     f"--queues={config.queue}", f"--hostname={config.worker_name}"])


if __name__ == "__main__":
    main()
