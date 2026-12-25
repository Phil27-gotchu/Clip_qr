"""Pure receive session-state machine for ClipQR protocol v2.

The machine owns lifecycle policy only: no I/O, threads, secrets, or wall
clock. Callers inject a monotonic clock and report events after their own
guards pass. Deadlines are evaluated against that clock and never move
backwards. ENDED is terminal and absorbing.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from enum import Enum

__all__ = [
    "APPROVAL_SECONDS",
    "IDLE_SECONDS",
    "NETWORK_FAILURE_SPAN_SECONDS",
    "NETWORK_FAILURE_THRESHOLD",
    "QR_SECONDS",
    "RECOVERY_NO_TRANSFER_SECONDS",
    "RECOVERY_TRANSFER_SECONDS",
    "SESSION_SECONDS",
    "Event",
    "InvalidTransition",
    "Reason",
    "ReasonCode",
    "SessionState",
    "State",
    "StateMachine",
]

QR_SECONDS = 120.0
APPROVAL_SECONDS = 30.0
IDLE_SECONDS = 15 * 60.0
SESSION_SECONDS = 2 * 60 * 60.0
RECOVERY_TRANSFER_SECONDS = 10 * 60.0
RECOVERY_NO_TRANSFER_SECONDS = 30.0
NETWORK_FAILURE_THRESHOLD = 3
NETWORK_FAILURE_SPAN_SECONDS = 3.0


class SessionState(str, Enum):
    """Lifecycle states; ENDED is the only terminal state."""

    PREPARING = "PREPARING"
    WAITING_FOR_PHONE = "WAITING_FOR_PHONE"
    SIGNALING = "SIGNALING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    LINKING = "LINKING"
    READY = "READY"
    TRANSFERRING = "TRANSFERRING"
    RECOVERING = "RECOVERING"
    ENDED = "ENDED"


State = SessionState


class ReasonCode(str, Enum):
    """Closed set of terminal reason codes."""

    FIREWALL_OR_ISOLATION = "FIREWALL_OR_ISOLATION"
    NETWORK_CHANGED = "NETWORK_CHANGED"
    PHONE_LEFT = "PHONE_LEFT"
    SERVER_UNREACHABLE = "SERVER_UNREACHABLE"
    VERSION_MISMATCH = "VERSION_MISMATCH"
    APPROVAL_TIMEOUT = "APPROVAL_TIMEOUT"
    QR_EXPIRED = "QR_EXPIRED"
    IDLE_TIMEOUT = "IDLE_TIMEOUT"
    SESSION_TIMEOUT = "SESSION_TIMEOUT"
    REJECTED = "REJECTED"
    STOPPED = "STOPPED"
    FAILED = "FAILED"
    INTERRUPTED = "INTERRUPTED"
    RELAY_CAP = "RELAY_CAP"
    EXPIRED = "EXPIRED"


Reason = ReasonCode


class Event(str, Enum):
    """Events accepted by :meth:`StateMachine.transition`."""

    QR_READY = "QR_READY"
    PHONE_JOINED = "PHONE_JOINED"
    SIGNALING_COMPLETE = "SIGNALING_COMPLETE"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    LINKED = "LINKED"
    TRANSFER_STARTED = "TRANSFER_STARTED"
    TRANSFER_FINISHED = "TRANSFER_FINISHED"
    DISCONNECTED = "DISCONNECTED"
    RECOVERY_AUTHENTICATED = "RECOVERY_AUTHENTICATED"
    RECOVERY_FAILED = "RECOVERY_FAILED"
    ACTIVITY = "ACTIVITY"
    NETWORK_FAILURE = "NETWORK_FAILURE"
    NETWORK_OK = "NETWORK_OK"
    PHONE_LEFT = "PHONE_LEFT"
    STOP = "STOP"
    FAIL = "FAIL"


class InvalidTransition(ValueError):
    """Event is not permitted from the current state."""


class StateMachine:
    """Deterministic session policy driven by an injected clock."""

    QR_SECONDS = QR_SECONDS
    APPROVAL_SECONDS = APPROVAL_SECONDS
    IDLE_SECONDS = IDLE_SECONDS
    SESSION_SECONDS = SESSION_SECONDS
    RECOVERY_TRANSFER_SECONDS = RECOVERY_TRANSFER_SECONDS
    RECOVERY_NO_TRANSFER_SECONDS = RECOVERY_NO_TRANSFER_SECONDS
    NETWORK_FAILURE_THRESHOLD = NETWORK_FAILURE_THRESHOLD
    NETWORK_FAILURE_SPAN_SECONDS = NETWORK_FAILURE_SPAN_SECONDS

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        if not callable(clock):
            raise TypeError("clock must be callable")
        self._clock = clock
        self._last_now = self._read_clock()
        self._session_deadline = self._last_now + SESSION_SECONDS
        self._state = SessionState.PREPARING
        self._reason: ReasonCode | None = None
        self._qr_deadline: float | None = None
        self._approval_deadline: float | None = None
        self._idle_deadline: float | None = None
        self._recovery_deadline: float | None = None
        self._recovery_expiry_reason: ReasonCode | None = None
        self._resume_state: SessionState | None = None
        self._network_failures = 0
        self._network_first_failure: float | None = None

    def _read_clock(self) -> float:
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("clock must return a finite number")
        now = float(value)
        if not math.isfinite(now):
            raise ValueError("clock must return a finite number")
        return now

    def _now(self) -> float:
        now = self._read_clock()
        if now < self._last_now:
            return self._last_now
        self._last_now = now
        return now

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def reason(self) -> ReasonCode | None:
        return self._reason

    @property
    def is_terminal(self) -> bool:
        return self._state is SessionState.ENDED

    @property
    def active_transfer(self) -> bool:
        return self._state is SessionState.TRANSFERRING

    @property
    def recovery_resume_state(self) -> SessionState | None:
        return self._resume_state

    @property
    def network_failure_count(self) -> int:
        return self._network_failures

    @property
    def recovery_deadline(self) -> float | None:
        return self._recovery_deadline

    @property
    def qr_deadline(self) -> float | None:
        return self._qr_deadline

    @property
    def idle_deadline(self) -> float | None:
        return self._idle_deadline

    @property
    def approval_deadline(self) -> float | None:
        return self._approval_deadline

    def __repr__(self) -> str:
        return (
            f"StateMachine(state={self._state.value!r}, "
            f"reason={self._reason.value if self._reason else None!r})"
        )

    def _end(self, reason: ReasonCode) -> SessionState:
        self._state = SessionState.ENDED
        self._reason = reason
        self._resume_state = None
        return self._state

    def _reset_network_failures(self) -> None:
        self._network_failures = 0
        self._network_first_failure = None

    def _expire_at(self, current: float) -> SessionState:
        if self._state is SessionState.ENDED:
            return self._state
        if current >= self._session_deadline:
            return self._end(ReasonCode.SESSION_TIMEOUT)
        if (
            self._state is SessionState.WAITING_FOR_PHONE
            and self._qr_deadline is not None
            and current >= self._qr_deadline
        ):
            return self._end(ReasonCode.QR_EXPIRED)
        if (
            self._state is SessionState.AWAITING_APPROVAL
            and self._approval_deadline is not None
            and current >= self._approval_deadline
        ):
            return self._end(ReasonCode.APPROVAL_TIMEOUT)
        if (
            self._state in (SessionState.READY, SessionState.TRANSFERRING)
            and self._idle_deadline is not None
            and current >= self._idle_deadline
        ):
            return self._end(ReasonCode.IDLE_TIMEOUT)
        if (
            self._state is SessionState.RECOVERING
            and self._recovery_deadline is not None
            and current >= self._recovery_deadline
        ):
            reason = self._recovery_expiry_reason or ReasonCode.INTERRUPTED
            return self._end(reason)
        return self._state

    def expire_if_due(self) -> SessionState:
        """End an expired session; no-op on active/terminal sessions."""
        if self._state is SessionState.ENDED:
            return self._state
        return self._expire_at(self._now())

    def check_timeouts(self) -> SessionState:
        """Advance deadline checks using the injected clock."""
        return self.expire_if_due()

    def _enter_recovery(
        self,
        now: float,
        resume: SessionState,
        expiry_reason: ReasonCode = ReasonCode.INTERRUPTED,
    ) -> SessionState:
        window = (
            RECOVERY_TRANSFER_SECONDS
            if resume is SessionState.TRANSFERRING
            else RECOVERY_NO_TRANSFER_SECONDS
        )
        deadline = now + window
        reason = expiry_reason
        if self._idle_deadline is not None and self._idle_deadline <= deadline:
            deadline = self._idle_deadline
            reason = ReasonCode.IDLE_TIMEOUT
        if self._session_deadline <= deadline:
            deadline = self._session_deadline
            reason = ReasonCode.SESSION_TIMEOUT
        self._resume_state = resume
        self._recovery_deadline = deadline
        self._recovery_expiry_reason = reason
        self._state = SessionState.RECOVERING
        self._reset_network_failures()
        return self._state

    def transition(
        self,
        event: Event | str,
        *,
        reason: ReasonCode | str | None = None,
    ) -> SessionState:
        """Apply one event after clock/deadline guards.

        Terminal ENDED is absorbing: further events return ENDED unchanged and
        never replace the first reason. Invalid state/event pairs raise
        InvalidTransition. ``reason`` is accepted only with FAIL.
        """
        if self._state is SessionState.ENDED:
            return self._state
        if isinstance(event, Event):
            ev = event
        elif isinstance(event, str):
            try:
                ev = Event(event.upper())
            except ValueError:
                raise InvalidTransition(f"unknown event: {event!r}") from None
        else:
            raise InvalidTransition(f"unknown event: {event!r}")

        fail_reason: ReasonCode | None = None
        if ev is Event.FAIL:
            if reason is None:
                fail_reason = ReasonCode.FAILED
            elif isinstance(reason, ReasonCode):
                fail_reason = reason
            elif isinstance(reason, str) and reason.upper() in ReasonCode.__members__:
                fail_reason = ReasonCode[reason.upper()]
            else:
                raise ValueError(f"unknown reason code: {reason!r}")
        elif reason is not None:
            raise ValueError("reason is only accepted with FAIL")

        if self._state is SessionState.ENDED:
            return self._state
        now = self._now()
        self._expire_at(now)
        if self._state is SessionState.ENDED:
            return self._state
        state = self._state

        if ev is Event.STOP:
            return self._end(ReasonCode.STOPPED)
        if ev is Event.FAIL:
            assert fail_reason is not None
            return self._end(fail_reason)
        if ev is Event.PHONE_LEFT:
            return self._end(ReasonCode.PHONE_LEFT)
        if ev is Event.NETWORK_OK:
            self._reset_network_failures()
            return state
        if ev is Event.NETWORK_FAILURE:
            if self._network_first_failure is None:
                self._network_first_failure = now
            self._network_failures += 1
            sustained = (
                self._network_failures >= NETWORK_FAILURE_THRESHOLD
                and now - self._network_first_failure
                >= NETWORK_FAILURE_SPAN_SECONDS
            )
            if state is SessionState.RECOVERING:
                return state
            if sustained:
                if state in (SessionState.READY, SessionState.TRANSFERRING):
                    return self._enter_recovery(
                        now, state, ReasonCode.NETWORK_CHANGED
                    )
                return self._end(ReasonCode.NETWORK_CHANGED)
            return state
        if ev is Event.ACTIVITY:
            if state not in (SessionState.READY, SessionState.TRANSFERRING):
                raise InvalidTransition(f"ACTIVITY is not valid in {state.value}")
            self._idle_deadline = now + IDLE_SECONDS
            return state
        if ev is Event.DISCONNECTED:
            if state in (SessionState.READY, SessionState.TRANSFERRING):
                return self._enter_recovery(now, state)
            if state is SessionState.RECOVERING:
                return state  # never extend an existing recovery deadline
            raise InvalidTransition(f"DISCONNECTED is not valid in {state.value}")

        if ev is Event.QR_READY and state is SessionState.PREPARING:
            self._qr_deadline = now + QR_SECONDS
            next_state = SessionState.WAITING_FOR_PHONE
        elif ev is Event.PHONE_JOINED and state is SessionState.WAITING_FOR_PHONE:
            next_state = SessionState.SIGNALING
        elif ev is Event.SIGNALING_COMPLETE and state is SessionState.SIGNALING:
            self._approval_deadline = now + APPROVAL_SECONDS
            next_state = SessionState.AWAITING_APPROVAL
        elif ev is Event.APPROVED and state is SessionState.AWAITING_APPROVAL:
            next_state = SessionState.LINKING
        elif ev is Event.REJECTED and state is SessionState.AWAITING_APPROVAL:
            return self._end(ReasonCode.REJECTED)
        elif ev is Event.LINKED and state is SessionState.LINKING:
            self._idle_deadline = now + IDLE_SECONDS
            self._reset_network_failures()
            next_state = SessionState.READY
        elif ev is Event.TRANSFER_STARTED and state is SessionState.READY:
            self._idle_deadline = now + IDLE_SECONDS
            next_state = SessionState.TRANSFERRING
        elif (
            ev is Event.TRANSFER_FINISHED
            and state is SessionState.TRANSFERRING
        ):
            self._idle_deadline = now + IDLE_SECONDS
            next_state = SessionState.READY
        elif (
            ev is Event.RECOVERY_AUTHENTICATED
            and state is SessionState.RECOVERING
            and self._resume_state is not None
        ):
            next_state = self._resume_state
            self._idle_deadline = now + IDLE_SECONDS
            self._recovery_deadline = None
            self._recovery_expiry_reason = None
            self._resume_state = None
            self._reset_network_failures()
        elif ev is Event.RECOVERY_FAILED and state is SessionState.RECOVERING:
            return self._end(ReasonCode.INTERRUPTED)
        else:
            raise InvalidTransition(f"{ev.value} is not valid in {state.value}")

        self._state = next_state
        return next_state
