"""At-least-once delivery intent with safe transaction and time boundaries."""

from sqlalchemy import and_, or_, select

from ..storage import SupportRun, SupportRunOutbox
from .leases import bound_probe_time, lease_time


class PublicationUnavailable(RuntimeError):
    code = "publication_unavailable"

    def __init__(self, cause_type="unknown"):
        self.cause_type = cause_type
        super().__init__("消息派发暂不可用，待投递记录已保留，请稍后重试")


class SupportRunPublisher:
    def __init__(self, sessions, send, *, batch_size=50):
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size 必须为1–100的整数")
        self.sessions, self.send, self.batch_size = sessions, send, batch_size
        self.clock = None

    def publish(self):
        count = 0
        try:
            with self.sessions.begin() as session:
                bound_probe_time(session, 2000)
                current = lease_time(session, self.clock)
                eligible = or_(
                    SupportRun.status == "queued",
                    and_(
                        SupportRun.status == "running",
                        or_(SupportRun.lease_until.is_(None), SupportRun.lease_until <= current),
                    ),
                )
                rows = list(
                    session.scalars(
                        select(SupportRunOutbox)
                        .join(SupportRun, SupportRunOutbox.run_id == SupportRun.id)
                        .where(SupportRunOutbox.published_at.is_(None), eligible)
                        .order_by(SupportRunOutbox.created_at, SupportRunOutbox.id)
                        .limit(self.batch_size)
                        .with_for_update(of=SupportRunOutbox, skip_locked=True)
                    )
                )
                for row in rows:
                    # Never acquire a run lock while holding outbox locks. A new
                    # statement sees cancellation/claim committed after selection;
                    # a later race is still fenced by the consumer's real claim.
                    run = session.scalar(select(SupportRun).where(SupportRun.id == row.run_id))
                    current = lease_time(session, self.clock)
                    if run is None or (
                        run.status != "queued"
                        and not (
                            run.status == "running"
                            and (run.lease_until is None or run.lease_until <= current)
                        )
                    ):
                        continue
                    self.send(row.run_id, row.id)
                    row.published_at = lease_time(session, self.clock)
                    count += 1
                return count
        except Exception as exc:
            # The network may already have accepted a message. Rollback leaves
            # pending intent for another attempt; consumers must stay idempotent.
            raise PublicationUnavailable(type(exc).__name__) from None
