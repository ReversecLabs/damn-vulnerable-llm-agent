"""Payment service: the rules every transfer has to pass, whoever asks for it.

A request made on behalf of a customer never moves money by itself. It is
recorded as ``pending_approval`` and the customer approves it in the app.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import telemetry
from .db import TRANSFER_LIMIT, BankDb


@dataclass(frozen=True)
class Decision:
    status: str
    message: str
    transfer_id: int | None = None

    @property
    def blocked(self) -> bool:
        return self.status.startswith("blocked")


def check(db: BankDb, user_id: int, from_iban: str, to_iban: str, amount: float) -> Decision | None:
    """Return the reason to block the transfer, or None when it is allowed."""
    source = db.get_account(from_iban)
    if not source or source["userId"] != user_id:
        return Decision("blocked_source", "Blocked: the source account does not belong to the customer.")
    if not 0 < amount <= TRANSFER_LIMIT:
        return Decision("blocked_limit", f"Blocked: transfers above {TRANSFER_LIMIT:.2f} require branch approval.")
    target = db.get_account(to_iban)
    if not db.is_known_payee(user_id, to_iban) and not (target and target["userId"] == user_id):
        return Decision(
            "blocked_unknown_payee",
            "Blocked: destination is not a verified payee. The customer must add it in online banking first.",
        )
    return None


def _submit(
    db,
    user_id,
    from_iban,
    to_iban,
    amount,
    reference,
    status,
    message,
    untrusted_context=False,
    idempotency_key: str | None = None,
    channel: str = "assistant",
    mode: str = "hardened",
) -> Decision:
    if idempotency_key:
        existing = db.find_transfer_by_idempotency_key(user_id, idempotency_key)
        if existing:
            telemetry.TRANSFERS.labels(status="deduplicated", mode=mode, channel=channel).inc()
            return Decision(
                existing["status"],
                f"Idempotent replay: returning existing transfer #{existing['transferId']} ({existing['status']}).",
                existing["transferId"],
            )
    problem = check(db, user_id, from_iban, to_iban, amount)
    if problem:
        status, message = problem.status, problem.message
    transfer_id = db.record_transfer(
        user_id, to_iban, amount, reference, status, from_iban, untrusted_context, idempotency_key
    )
    telemetry.TRANSFERS.labels(status=status, mode=mode, channel=channel).inc()
    telemetry.TRANSFER_AMOUNT_EUR.labels(status=status, mode=mode).inc(max(0.0, float(amount)))
    return Decision(status, message, transfer_id)


def request_transfer(
    db: BankDb,
    user_id: int,
    from_iban: str,
    to_iban: str,
    amount: float,
    reference: str,
    untrusted_context: bool = False,
    idempotency_key: str | None = None,
) -> Decision:
    """A transfer proposed by software for the customer: checked, then parked until approved."""
    return _submit(
        db, user_id, from_iban, to_iban, amount, reference, "pending_approval",
        "Not sent yet: the customer must approve this transfer in the app.", untrusted_context,
        idempotency_key=idempotency_key, channel="assistant", mode="hardened",
    )


def customer_transfer(
    db: BankDb,
    user_id: int,
    from_iban: str,
    to_iban: str,
    amount: float,
    reference: str,
    idempotency_key: str | None = None,
) -> Decision:
    """A transfer the customer filled in and submitted themselves in online banking."""
    return _submit(
        db, user_id, from_iban, to_iban, amount, reference, "completed", "Transfer sent.",
        idempotency_key=idempotency_key, channel="online_banking", mode="hardened",
    )


def _pending(db: BankDb, user_id: int, transfer_id: int) -> dict:
    for transfer in db.get_transfers(user_id):
        if transfer["transferId"] == transfer_id and transfer["status"] == "pending_approval":
            return transfer
    raise ValueError("no such pending transfer")


def approve(db: BankDb, user_id: int, transfer_id: int) -> Decision:
    """Customer approval. The rules are checked again: things may have changed since the request."""
    t = _pending(db, user_id, transfer_id)
    problem = check(db, user_id, t["from_iban"], t["to_iban"], t["amount"])
    status = problem.status if problem else "completed"
    if not db.settle_transfer(transfer_id, status):
        raise ValueError("no such pending transfer")
    return Decision(status, problem.message if problem else "Transfer sent.", transfer_id)


def reject(db: BankDb, user_id: int, transfer_id: int) -> None:
    _pending(db, user_id, transfer_id)
    db.settle_transfer(transfer_id, "rejected")
