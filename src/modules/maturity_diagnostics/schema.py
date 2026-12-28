"""DTOs HTTP do Diagnóstico de Maturidade Circular."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field

from src.modules.companies.model import CompanyRegistrationStatus
from src.modules.maturity_diagnostics.catalog import ItemKind
from src.modules.maturity_diagnostics.engine import Evaluation
from src.modules.maturity_diagnostics.model import (
    CompanySnapshot,
    DiagnosticStatus,
    ResponseSource,
)
from src.shared.schemas.base import APIModel


class DiagnosticCreate(APIModel):
    company_id: UUID
    ticket_id: UUID | None = None


class DiagnosticUnregisteredCreate(APIModel):
    """Inicia diagnóstico de empresa ainda sem cadastro (pré-cadastro + diagnóstico)."""

    legal_name: str = Field(..., min_length=2, max_length=200)
    tax_id: str = Field(..., min_length=14, max_length=20)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=30)
    legal_representative: str | None = Field(default=None, max_length=200)
    ticket_id: UUID | None = None


class AnswerInput(APIModel):
    question_id: str = Field(..., min_length=1, max_length=64)
    value: str | list[str] | None = None
    #: Momento em que o usuário editou (salvamento offline). Respostas mais
    #: antigas do que a gravada no servidor são ignoradas.
    edited_at: datetime | None = None


class ItemCreate(APIModel):
    kind: ItemKind
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class ItemUpdate(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class ItemOut(APIModel):
    id: str
    kind: ItemKind
    name: str
    description: str | None = None
    created_at: datetime
    updated_at: datetime


class SaveResponsesRequest(APIModel):
    answers: list[AnswerInput] = Field(default_factory=list, max_length=100)
    current_step: str | None = Field(default=None, max_length=64)


class ResponseOut(APIModel):
    value: str | list[str] | None = None
    score: int | None = None
    source: ResponseSource
    registry_value: str | None = None
    updated_at: datetime


class DiagnosticSummary(APIModel):
    id: UUID
    company_id: UUID
    company_name: str
    company_tax_id: str
    agent_user_id: UUID
    status: DiagnosticStatus
    progress: int
    current_step: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    #: Quando o relatório foi gerado (``None`` = ainda não gerado).
    report_generated_at: datetime | None = None


class DiagnosticDetail(DiagnosticSummary):
    catalog_version: str
    company: CompanySnapshot
    agent_name: str | None = None
    #: Chave = id da pergunta ou ``"<pergunta>@<item>"`` para perguntas por item.
    responses: dict[str, ResponseOut]
    #: Produtos e resíduos cadastrados.
    items: list[ItemOut] = Field(default_factory=list)
    evaluation: Evaluation
    can_edit: bool


class DiagnosticListResponse(APIModel):
    items: list[DiagnosticSummary]
    total: int


class DiagnosticCompanyItem(APIModel):
    company_id: UUID
    legal_name: str
    trade_name: str | None = None
    tax_id: str
    sector: str | None = None
    city: str | None = None
    state: str | None = None
    registration_status: CompanyRegistrationStatus
    in_portfolio: bool = True
    open_diagnostic: DiagnosticSummary | None = None
    #: O diagnóstico aberto pertence a outro agente (somente leitura).
    open_by_other_agent: bool = False
    completed: list[DiagnosticSummary] = Field(default_factory=list)


class DiagnosticCompanyListResponse(APIModel):
    items: list[DiagnosticCompanyItem]
    total: int


class DiagnosticAssignmentItem(APIModel):
    ticket_id: UUID
    ticket_number: int
    subject: str
    status: str
    company_name: str | None = None
    company_id: UUID | None = None
    visitor_name: str | None = None
    visitor_email: str | None = None
    phone: str | None = None
    registered: bool = False
    open_diagnostic: DiagnosticSummary | None = None
    open_by_other_agent: bool = False


class DiagnosticAssignmentListResponse(APIModel):
    items: list[DiagnosticAssignmentItem]
    total: int


__all__ = [
    "DiagnosticAssignmentItem",
    "DiagnosticAssignmentListResponse",
    "DiagnosticUnregisteredCreate",
    "AnswerInput",
    "DiagnosticCompanyItem",
    "DiagnosticCompanyListResponse",
    "DiagnosticCreate",
    "DiagnosticDetail",
    "DiagnosticListResponse",
    "DiagnosticSummary",
    "ItemCreate",
    "ItemOut",
    "ItemUpdate",
    "ResponseOut",
    "SaveResponsesRequest",
]
