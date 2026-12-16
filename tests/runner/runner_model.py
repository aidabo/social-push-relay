"""Deterministic reference model for the Push Job Runner.

This is a small, dependency-free model of docs/runner-state-machine.md used by
tests/runner/test_*.py to reproduce RN-STATE, RN-IDEM, RN-RETRY, RN-RESULT and
the crash/unknown recovery rules without external services. It is not a
production worker: persistence, leases and the real queue live in the Relay
services.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


CHILD_STATUSES = (
    "pending",
    "running",
    "succeeded",
    "failed",
    "expired",
    "canceled",
    "unknown",
)
TERMINAL_STATUSES = {"succeeded", "failed", "expired", "canceled"}

ALLOWED_TRANSITIONS = {
    "pending": {"running", "canceled", "expired"},
    "running": {"succeeded", "failed", "unknown", "canceled", "expired"},
    "unknown": {"succeeded", "failed"},
    "succeeded": set(),
    "failed": set(),
    "expired": set(),
    "canceled": set(),
}

RESOLVER_ROLES = {"owner", "administrator", "super editor"}


class RunnerError(Exception):
    """Base error for the reference model."""


class InvalidTransition(RunnerError):
    pass


class DuplicateChildJob(RunnerError):
    pass


class TenantMismatch(RunnerError):
    pass


class AuthorizationError(RunnerError):
    pass


class ResolutionError(RunnerError):
    pass


class WorkerCrash(RunnerError):
    """Simulates a worker dying after dispatch, before the result is recorded."""


@dataclass
class RunnerConfig:
    connect_timeout_seconds: float = 5.0
    response_timeout_seconds: float = 30.0
    deadline_seconds: float = 1800.0
    max_attempts: int = 5
    base_backoff_seconds: float = 2.0
    max_backoff_seconds: float = 300.0
    max_retry_after_seconds: float = 3600.0
    rate_capacity: float = 10.0
    rate_refill_per_second: float = 1.0
    breaker_failure_threshold: int = 5
    breaker_open_seconds: float = 60.0

    @property
    def lease_seconds(self) -> float:
        return self.response_timeout_seconds + 30.0


@dataclass
class ChildJob:
    child_job_id: str
    parent_job_id: str
    tenant_id: str
    approval_id: str
    channel: str
    account_id: str
    created_at: float = 0.0
    deadline_at: float = 0.0
    status: str = "pending"
    attempts: int = 0
    updated_at: float = 0.0
    next_attempt_at: float = 0.0
    lease_owner: str | None = None
    lease_expires_at: float | None = None
    in_flight_attempt_id: str | None = None
    external_id: str | None = None
    external_url: str | None = None
    error: dict[str, Any] | None = None
    unknown_reason: str | None = None
    resolution: dict[str, Any] | None = None

    def as_api_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "child_job_id": self.child_job_id,
            "channel": self.channel,
            "account_id": self.account_id,
            "status": self.status,
            "attempts": self.attempts,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.external_id is not None:
            out["external_id"] = self.external_id
        if self.external_url is not None:
            out["external_url"] = self.external_url
        if self.error is not None:
            out["error"] = self.error
        if self.unknown_reason is not None:
            out["unknown_reason"] = self.unknown_reason
        return out


def aggregate_parent_status(statuses: list[str]) -> str:
    """Parent aggregation from docs/contract/job-status.md §2 (deterministic)."""
    if not statuses:
        raise RunnerError("parent job has no children")
    for status in statuses:
        if status not in CHILD_STATUSES:
            raise RunnerError(f"unknown child status: {status}")
    if len(set(statuses)) == 1:
        return statuses[0]
    if any(status in {"pending", "running"} for status in statuses):
        return "running"
    if any(status == "unknown" for status in statuses):
        return "unknown"
    if any(status == "succeeded" for status in statuses):
        return "partially_succeeded"
    if any(status == "failed" for status in statuses):
        return "failed"
    if any(status == "canceled" for status in statuses):
        return "canceled"
    return "expired"


@dataclass
class Job:
    job_id: str
    tenant_id: str
    approval_id: str
    created_at: float
    deadline_at: float
    status: str = "pending"
    children: list[str] = field(default_factory=list)


class FakeAdapter:
    """Scripted channel adapter.

    Outcomes (first element of the tuple):
      ("ok", external_id, external_url)
      ("rate_limited", retry_after_or_None)
      ("retryable", code)      # pre-send / confirmed not accepted
      ("permanent", code)      # provider rejected definitively (not accepted)
      ("ambiguous", reason)    # timeout / disconnect / ambiguous response
      ("crash", None)          # worker dies after dispatch, before result
    """

    def __init__(self, script: list[tuple[Any, ...]] | None = None):
        self.script: list[tuple[Any, ...]] = list(script or [])
        self.calls: list[dict[str, Any]] = []
        self.lookups: list[dict[str, Any]] = []

    def post(
        self,
        child: ChildJob,
        attempt_id: str,
        idempotency_key: str,
        now: float,
    ) -> tuple[Any, ...]:
        call = {
            "child_job_id": child.child_job_id,
            "channel": child.channel,
            "account_id": child.account_id,
            "attempt_id": attempt_id,
            "idempotency_key": idempotency_key,
            "now": now,
        }
        self.calls.append(call)
        if self.script:
            outcome = self.script.pop(0)
        else:
            outcome = ("ok", f"ext_{child.child_job_id}", f"https://example.test/{child.child_job_id}")
        if outcome[0] == "crash":
            raise WorkerCrash("worker crashed after dispatch")
        return outcome

    def lookup(self, child: ChildJob, now: float) -> str:
        """Provider lookup result: found / not_found / unknown."""
        self.lookups.append({"child_job_id": child.child_job_id, "now": now})
        return "unknown"


class Runner:
    def __init__(
        self,
        config: RunnerConfig | None = None,
        adapter: FakeAdapter | None = None,
        jitter: float = 1.0,
    ):
        self.config = config or RunnerConfig()
        self.adapter = adapter or FakeAdapter()
        # Deterministic jitter factor in [0, 1] for tests; production uses random in [0, d].
        self.jitter = jitter
        self.jobs: dict[str, Job] = {}
        self.children: dict[str, ChildJob] = {}
        self.dlq: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self.breakers: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.rate_buckets: dict[tuple[str, str, str], dict[str, float]] = {}
        self._attempt_seq = 0

    # ------------------------------------------------------------------ setup
    def create_job(
        self,
        tenant_id: str,
        approval_id: str,
        targets: list[tuple[str, str]],
        now: float = 0.0,
        job_id: str | None = None,
    ) -> Job:
        self._attempt_seq += 1
        job_id = job_id or f"job_{tenant_id}_{approval_id}_{self._attempt_seq}"
        job = Job(
            job_id=job_id,
            tenant_id=tenant_id,
            approval_id=approval_id,
            created_at=now,
            deadline_at=now + self.config.deadline_seconds,
        )
        seen_channels: set[str] = set()
        for channel, account_id in targets:
            if channel in seen_channels:
                raise DuplicateChildJob(f"same approval/channel already exists: {channel}")
            seen_channels.add(channel)
            child_id = f"chd_{tenant_id}_{approval_id}_{channel}"
            if any(
                c.tenant_id == tenant_id
                and c.approval_id == approval_id
                and c.channel == channel
                for c in self.children.values()
            ):
                raise DuplicateChildJob(f"duplicate child for approval/channel: {channel}")
            child = ChildJob(
                child_job_id=child_id,
                parent_job_id=job_id,
                tenant_id=tenant_id,
                approval_id=approval_id,
                channel=channel,
                account_id=account_id,
                created_at=now,
                deadline_at=job.deadline_at,
                updated_at=now,
            )
            self.children[child_id] = child
            job.children.append(child_id)
        job.status = aggregate_parent_status([self.children[c].status for c in job.children])
        self.jobs[job_id] = job
        return job

    # ------------------------------------------------------------- read views
    def child_list(self, job_id: str) -> list[ChildJob]:
        return [self.children[cid] for cid in self.jobs[job_id].children]

    def parent_status(self, job_id: str) -> str:
        return aggregate_parent_status([c.status for c in self.child_list(job_id)])

    def _refresh_parent(self, job_id: str) -> None:
        self.jobs[job_id].status = self.parent_status(job_id)

    # ------------------------------------------------------------ transitions
    def _set_status(self, child: ChildJob, to: str, now: float) -> None:
        if to != child.status and to not in ALLOWED_TRANSITIONS[child.status]:
            raise InvalidTransition(f"{child.status} -> {to} is not allowed")
        old = child.status
        child.status = to
        child.updated_at = now
        self.audit.append(
            {
                "event": "child.status",
                "child_job_id": child.child_job_id,
                "from": old,
                "to": to,
                "at": now,
            }
        )

    def cancel(self, tenant_id: str, child_job_id: str, now: float) -> None:
        child = self.children[child_job_id]
        if child.tenant_id != tenant_id:
            raise TenantMismatch("tenant mismatch")
        # Only not-yet-dispatched work may be canceled.
        if child.in_flight_attempt_id is not None:
            raise InvalidTransition("cannot cancel after dispatch")
        if child.status not in {"pending", "running"}:
            raise InvalidTransition(f"{child.status} -> canceled is not allowed")
        self._set_status(child, "canceled", now)
        child.lease_owner = None
        child.lease_expires_at = None
        child.next_attempt_at = 0.0
        self._refresh_parent(child.parent_job_id)

    # ------------------------------------------------------ rate and breaker
    def _bucket(self, key: tuple[str, str, str]) -> dict[str, float]:
        if key not in self.rate_buckets:
            self.rate_buckets[key] = {
                "tokens": self.config.rate_capacity,
                "updated_at": None,  # type: ignore[dict-item]
                "cooldown_until": 0.0,
            }
        return self.rate_buckets[key]

    def _refill_bucket(self, bucket: dict[str, Any], now: float) -> None:
        last = bucket["updated_at"]
        if last is None:
            bucket["updated_at"] = now
            return
        elapsed = max(0.0, now - last)
        bucket["tokens"] = min(
            self.config.rate_capacity,
            bucket["tokens"] + elapsed * self.config.rate_refill_per_second,
        )
        bucket["updated_at"] = now

    def _rate_deferral(self, key: tuple[str, str, str], now: float) -> float | None:
        """Returns the time to wait if the bucket cannot send now, else consumes a token."""
        bucket = self._bucket(key)
        self._refill_bucket(bucket, now)
        wait_until = bucket["cooldown_until"]
        if wait_until > now:
            return wait_until - now
        if bucket["tokens"] >= 1.0:
            bucket["tokens"] -= 1.0
            return None
        deficit = 1.0 - bucket["tokens"]
        return deficit / max(self.config.rate_refill_per_second, 1e-9)

    def _breaker(self, key: tuple[str, str, str]) -> dict[str, Any]:
        if key not in self.breakers:
            self.breakers[key] = {"state": "closed", "failures": 0, "open_until": 0.0, "probe": False}
        return self.breakers[key]

    def _breaker_allows(self, key: tuple[str, str, str], now: float) -> tuple[bool, float | None]:
        """Returns (allowed, defer_seconds)."""
        breaker = self._breaker(key)
        if breaker["state"] == "open":
            if now < breaker["open_until"]:
                return False, breaker["open_until"] - now
            breaker["state"] = "half_open"
            breaker["probe"] = False
            self._audit_breaker(key, "half_open", now)
        if breaker["state"] == "half_open" and breaker["probe"]:
            return False, None  # another probe is in flight; retry later
        if breaker["state"] == "half_open":
            breaker["probe"] = True
        return True, None

    def _audit_breaker(self, key: tuple[str, str, str], state: str, now: float) -> None:
        tenant, channel, account = key
        self.audit.append(
            {
                "event": f"breaker.{state}",
                "tenant_id": tenant,
                "channel": channel,
                "account_id": account,
                "at": now,
            }
        )

    def _breaker_result(self, key: tuple[str, str, str], outcome: str, now: float) -> None:
        breaker = self._breaker(key)
        if outcome == "success":
            breaker.update({"state": "closed", "failures": 0, "open_until": 0.0, "probe": False})
            self._audit_breaker(key, "closed", now)
            return
        if outcome == "permanent":
            # Permanent provider rejections do not trip the circuit breaker.
            if breaker["state"] == "half_open":
                breaker["probe"] = False
            return
        # transient: rate_limited / retryable / ambiguous
        if breaker["state"] == "half_open":
            breaker["state"] = "open"
            breaker["open_until"] = now + self.config.breaker_open_seconds
            breaker["probe"] = False
            breaker["failures"] += 1
            self._audit_breaker(key, "open", now)
            return
        breaker["failures"] += 1
        if breaker["failures"] >= self.config.breaker_failure_threshold:
            breaker["state"] = "open"
            breaker["open_until"] = now + self.config.breaker_open_seconds
            breaker["probe"] = False
            self._audit_breaker(key, "open", now)

    # -------------------------------------------------------------- execution
    def _release(self, child: ChildJob) -> None:
        child.lease_owner = None
        child.lease_expires_at = None
        child.in_flight_attempt_id = None

    def _dlq(self, child: ChildJob, reason: str, now: float) -> None:
        last_code = (child.error or {}).get("code", "")
        self.dlq.append(
            {
                "tenant_id": child.tenant_id,
                "parent_job_id": child.parent_job_id,
                "child_job_id": child.child_job_id,
                "channel": child.channel,
                "account_id": child.account_id,
                "attempts": child.attempts,
                "last_error_code": last_code,
                "failed_at": now,
                "reason": reason,
            }
        )
        self.audit.append(
            {"event": "dlq.recorded", "child_job_id": child.child_job_id, "reason": reason, "at": now}
        )

    def _handle_expired_lease(self, child: ChildJob, now: float) -> None:
        if child.lease_expires_at is not None and now < child.lease_expires_at:
            return
        if child.in_flight_attempt_id is not None:
            # Dispatch marker exists: provider state is unknown, never retry.
            child.unknown_reason = "worker_crash_after_dispatch"
            self._set_status(child, "unknown", now)
            self._release(child)
            self._refresh_parent(child.parent_job_id)
            self.audit.append(
                {"event": "child.unknown", "child_job_id": child.child_job_id, "at": now}
            )
            self._breaker_result(
                (child.tenant_id, child.channel, child.account_id), "ambiguous", now
            )
        else:
            self._release(child)

    def process_due(
        self,
        tenant_id: str,
        job_id: str,
        now: float,
        worker: str = "worker-1",
        child_job_id: str | None = None,
    ) -> list[str]:
        job = self.jobs[job_id]
        if job.tenant_id != tenant_id:
            self.audit.append({"event": "tenant_mismatch.rejected", "job_id": job_id, "at": now})
            raise TenantMismatch("tenant mismatch")
        processed: list[str] = []
        for child in self.child_list(job_id):
            if child_job_id is not None and child.child_job_id != child_job_id:
                continue
            if child.status in TERMINAL_STATUSES or child.status == "unknown":
                continue
            # Recover an expired lease first (crash handling).
            if child.lease_owner is not None:
                self._handle_expired_lease(child, now)
                if child.lease_owner is not None or child.status in {"unknown", "succeeded", "failed", "expired", "canceled"}:
                    continue
            # Deadline: never dispatch if it cannot finish before the deadline.
            if child.in_flight_attempt_id is None and (
                now >= child.deadline_at
                or now + self.config.response_timeout_seconds > child.deadline_at
            ):
                self._set_status(child, "expired", now)
                child.next_attempt_at = 0.0
                self._refresh_parent(child.parent_job_id)
                continue
            if child.status == "running" and child.next_attempt_at > now:
                continue
            if child.status == "pending" and child.next_attempt_at > now:
                continue
            key = (child.tenant_id, child.channel, child.account_id)
            breaker_ok, defer = self._breaker_allows(key, now)
            if not breaker_ok:
                if defer is not None:
                    child.next_attempt_at = now + defer
                continue
            rate_defer = self._rate_deferral(key, now)
            if rate_defer is not None:
                if self.breakers[key]["state"] == "half_open":
                    self.breakers[key]["probe"] = False
                child.next_attempt_at = now + rate_defer
                self.audit.append(
                    {
                        "event": "rate_limited.deferred",
                        "child_job_id": child.child_job_id,
                        "until": now + rate_defer,
                        "at": now,
                    }
                )
                continue
            # Claim (single worker per child via lease compare-and-set).
            self._attempt_seq += 1
            attempt_id = f"att_{self._attempt_seq}"
            child.lease_owner = worker
            child.lease_expires_at = now + self.config.lease_seconds
            child.attempts += 1
            child.in_flight_attempt_id = attempt_id
            child.next_attempt_at = 0.0
            if child.status == "pending":
                self._set_status(child, "running", now)
            else:
                child.updated_at = now
            self.audit.append(
                {
                    "event": "attempt.dispatched",
                    "child_job_id": child.child_job_id,
                    "attempt_id": attempt_id,
                    "attempts": child.attempts,
                    "at": now,
                }
            )
            try:
                outcome = self.adapter.post(child, attempt_id, child.child_job_id, now)
            except WorkerCrash:
                # DB keeps the dispatch marker and lease; another worker will
                # detect lease expiry and mark the child unknown.
                processed.append(child.child_job_id)
                continue
            processed.append(child.child_job_id)
            self._apply_outcome(child, outcome, now, key)
        return processed

    def _apply_outcome(
        self, child: ChildJob, outcome: tuple[Any, ...], now: float, key: tuple[str, str, str]
    ) -> None:
        kind = outcome[0]
        if kind == "ok":
            child.external_id = str(outcome[1])
            child.external_url = str(outcome[2])
            child.error = None
            child.unknown_reason = None
            self._release(child)
            self._set_status(child, "succeeded", now)
            self._refresh_parent(child.parent_job_id)
            self._breaker_result(key, "success", now)
            self.audit.append(
                {"event": "attempt.succeeded", "child_job_id": child.child_job_id, "at": now}
            )
            return
        if kind == "permanent":
            code = str(outcome[1])
            child.error = {"code": code, "message": f"provider rejected the request ({code})"}
            self._release(child)
            self._set_status(child, "failed", now)
            self._refresh_parent(child.parent_job_id)
            self._breaker_result(key, "permanent", now)
            self._dlq(child, "permanent_error", now)
            self.audit.append(
                {"event": "attempt.failed", "child_job_id": child.child_job_id, "at": now}
            )
            return
        if kind == "ambiguous":
            reason = str(outcome[1]) if len(outcome) > 1 and outcome[1] else "ambiguous_response"
            self._release(child)
            child.unknown_reason = reason
            self._set_status(child, "unknown", now)
            self._refresh_parent(child.parent_job_id)
            self._breaker_result(key, "ambiguous", now)
            self.audit.append(
                {
                    "event": "child.unknown",
                    "child_job_id": child.child_job_id,
                    "reason": reason,
                    "at": now,
                }
            )
            return
        if kind in {"rate_limited", "retryable"}:
            code = "rate_limited" if kind == "rate_limited" else str(outcome[1])
            retry_after = None
            if kind == "rate_limited" and len(outcome) > 1 and outcome[1] is not None:
                retry_after = min(float(outcome[1]), self.config.max_retry_after_seconds)
            child.error = {"code": code, "message": f"temporary failure ({code})"}
            if child.attempts >= self.config.max_attempts:
                self._release(child)
                child.next_attempt_at = 0.0
                self._set_status(child, "failed", now)
                self._refresh_parent(child.parent_job_id)
                self._breaker_result(key, "transient", now)
                self._dlq(child, "retry_exhausted", now)
                self.audit.append(
                    {"event": "attempt.failed", "child_job_id": child.child_job_id, "at": now}
                )
                return
            backoff_cap = min(
                self.config.max_backoff_seconds,
                self.config.base_backoff_seconds * (2 ** (child.attempts - 1)),
            )
            delay = backoff_cap * self.jitter
            if retry_after is not None:
                delay = max(delay, retry_after)
                bucket = self._bucket(key)
                bucket["cooldown_until"] = max(bucket["cooldown_until"], now + retry_after)
            self._release(child)
            child.next_attempt_at = now + delay
            child.updated_at = now
            self._breaker_result(key, "transient", now)
            self.audit.append(
                {
                    "event": "retry.scheduled",
                    "child_job_id": child.child_job_id,
                    "attempts": child.attempts,
                    "next_attempt_at": child.next_attempt_at,
                    "at": now,
                }
            )
            return
        raise RunnerError(f"unknown adapter outcome: {outcome}")

    # ------------------------------------------------------ manual resolution
    def resolve_unknown(
        self,
        tenant_id: str,
        child_job_id: str,
        actor_role: str,
        resolution: str,
        now: float,
        external_id: str | None = None,
        external_url: str | None = None,
        reason: str | None = None,
    ) -> None:
        child = self.children[child_job_id]
        if child.tenant_id != tenant_id:
            raise TenantMismatch("tenant mismatch")
        if actor_role.lower() not in RESOLVER_ROLES:
            raise AuthorizationError("only Owner/Administrator/Super Editor may resolve unknown")
        if child.status != "unknown":
            raise InvalidTransition(f"child is not unknown: {child.status}")
        if not isinstance(reason, str) or not reason.strip():
            raise ResolutionError("manual resolution requires a non-blank reason")
        reason = reason.strip()
        if resolution == "succeeded":
            if not external_id or not external_url:
                raise ResolutionError("succeeded resolution requires external_id and external_url")
            child.external_id = external_id
            child.external_url = external_url
            child.error = None
            self._set_status(child, "succeeded", now)
        elif resolution == "failed":
            child.error = {"code": "unknown_resolved_failed", "message": reason}
            self._set_status(child, "failed", now)
        else:
            raise ResolutionError(f"unsupported resolution: {resolution}")
        child.resolution = {
            "actor_role": actor_role,
            "resolution": resolution,
            "at": now,
            "reason": reason,
        }
        child.updated_at = now
        self._refresh_parent(child.parent_job_id)
        self.audit.append(
            {
                "event": "child.resolved",
                "child_job_id": child.child_job_id,
                "resolution": resolution,
                "actor_role": actor_role,
                "at": now,
            }
        )
