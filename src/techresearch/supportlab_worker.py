"""Explicit startup entry point for the independent supportlab Celery worker."""


def main() -> None:
    from .supportlab_config import SupportLabSettings
    from .supportlab_downstream import DownstreamClient
    from .supportlab_logs import LabEventLogger
    from .supportlab_storage import LabTaskStore, make_lab_sessions
    from .supportlab_tasks import create_celery_app, register_lab_task

    config = SupportLabSettings()
    store = LabTaskStore(make_lab_sessions(config))
    logger = LabEventLogger(config.log_dir, "worker")
    downstream = DownstreamClient(config)
    app = create_celery_app(config)
    register_lab_task(app, store, downstream, logger)
    app.worker_main([
        "worker", "--pool=prefork", "--concurrency=1",
        f"--queues={config.queue}", f"--hostname={config.worker_name}",
    ])


if __name__ == "__main__":
    main()
