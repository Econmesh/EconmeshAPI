"""Staff-visible assignment history for DMC support tickets."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from src.modules.auth.repository import AuthRepository
from src.modules.dmc.model import AuditAction, AuditEventDocument
from src.modules.dmc.repository import AuditEventsRepository
from src.modules.support.model import (
    SYSTEM_AUTHOR_ID,
    SupportAuthorRole,
    SupportContactInterest,
    SupportMessageDocument,
    SupportMessageType,
    SupportTicketDocument,
)
from src.modules.support.schema import SupportMessageResponse

_ASSIGNMENT_ACTIONS = {
    AuditAction.TICKET_ASSIGNED.value,
    AuditAction.TICKET_REASSIGNED.value,
    AuditAction.TICKET_UNASSIGNED.value,
}


def _as_uuid(value: object) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _name(users: dict[UUID, str], user_id: UUID | None) -> str:
    if user_id is None:
        return "agente"
    return users.get(user_id) or "agente"


def assignment_event_body(
    event: AuditEventDocument, names: dict[UUID, str]
) -> str:
    before = event.before or {}
    after = event.after or {}
    previous_id = _as_uuid(before.get("assigned_agent_id"))
    next_id = _as_uuid(after.get("assigned_agent_id"))
    actor_id = event.actor_user_id
    actor_name = names.get(actor_id) if actor_id is not None else None

    if event.action == AuditAction.TICKET_UNASSIGNED.value:
        if after.get("reason") == "no_eligible_agent":
            return "Nenhum agente disponível para atribuição automática."
        previous_name = _name(names, previous_id)
        who = actor_name or "Sistema"
        return f"{who} desatribuiu a solicitação (estava com {previous_name})."

    target_name = _name(names, next_id)
    if event.action == AuditAction.TICKET_REASSIGNED.value:
        who = actor_name or "Sistema"
        return (
            f"{who} reatribuiu a solicitação de {_name(names, previous_id)} "
            f"para {target_name}."
        )
    if actor_id is None:
        return f"Solicitação atribuída automaticamente a {target_name}."
    if actor_id == next_id:
        return f"{actor_name or target_name} assumiu a solicitação."
    return f"{actor_name or 'Administrador'} atribuiu a solicitação a {target_name}."


def _legacy_events(
    events: list[AuditEventDocument],
    messages: list[SupportMessageDocument],
) -> list[AuditEventDocument]:
    assignment_events = [event for event in events if event.action in _ASSIGNMENT_ACTIONS]
    system_times = [
        message.created_at
        for message in messages
        if message.message_type == SupportMessageType.SYSTEM_EVENT
    ]
    if not system_times:
        return assignment_events
    cutoff = min(system_times)
    return [event for event in assignment_events if event.created_at < cutoff]


async def merge_assignment_history(
    *,
    ticket: SupportTicketDocument,
    messages: list[SupportMessageDocument],
    responses: list[SupportMessageResponse],
    audit_events: AuditEventsRepository | None,
    auth: AuthRepository,
) -> list[SupportMessageResponse]:
    if audit_events is None or ticket.interest != SupportContactInterest.DMC:
        return responses
    events = _legacy_events(
        await audit_events.list_for_resource("support_ticket", ticket.id),
        messages,
    )
    if not events:
        return responses

    user_ids: list[UUID] = []
    for event in events:
        if event.actor_user_id is not None:
            user_ids.append(event.actor_user_id)
        for payload in (event.before, event.after):
            if not payload:
                continue
            parsed = _as_uuid(payload.get("assigned_agent_id"))
            if parsed is not None:
                user_ids.append(parsed)
    users = await auth.get_by_ids(user_ids)
    names = {user.id: (user.name or user.email or "agente") for user in users}

    extras = [
        SupportMessageResponse(
            id=event.id,
            ticket_id=ticket.id,
            author_id=SYSTEM_AUTHOR_ID,
            author_role=SupportAuthorRole.SYSTEM,
            author_name="Sistema",
            message_type=SupportMessageType.SYSTEM_EVENT,
            body=assignment_event_body(event, names),
            created_at=event.created_at,
        )
        for event in events
    ]
    merged = [*responses, *extras]
    merged.sort(key=lambda item: item.created_at or datetime.min)
    return merged


__all__ = ["assignment_event_body", "merge_assignment_history"]
