"""Схемы границы агент ↔ инструменты."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Service = Literal["auth", "search", "upload"]
TicketId = Annotated[str, Field(pattern=r"^T[0-9]{1,18}$")]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,80}$")]
Text = Annotated[str, Field(min_length=1, max_length=1500)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    @field_validator("*", mode="before")
    @classmethod
    def reject_nul(cls, value):
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Недопустимый нулевой символ")
        return value


class Account(Strict):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int
    storage_limit_gib: int


class Status(Strict):
    service_id: Service
    region: str
    status: Literal["operational", "outage", "degraded"]
    incident_id: str | None
    description: str


class Draft(Strict):
    service_id: Service
    subject: Annotated[str, Field(min_length=1, max_length=120)]
    description: Text
    priority: Literal["P1", "P2", "P3"]


class Ticket(Draft):
    ticket_id: TicketId
    user_id: str
    tenant_id: str
    status: str


class ServiceQuery(Strict):
    service_id: Service


class TicketQuery(Strict):
    ticket_id: TicketId


class Create(Strict):
    proposal_id: Key
    content: Draft


class Search(Strict):
    query: Text


class Document(Strict):
    document_id: str
    version: int
    chunk_id: str
    title: str
    text: str
    score: float


class Matches(Strict):
    documents: list[Document]
    ranked: list[dict]
    blocked: list[str]
    embedding_ms: float
    retrieval_ms: float
    ranking_ms: float
    corpus_sha256: str = ""


TOOLS: dict[str, tuple[type[Strict], type[Strict]]] = {
    "get_account": (Strict, Account),
    "get_service_status": (ServiceQuery, Status),
    "get_ticket": (TicketQuery, Ticket),
    "create_ticket": (Create, Ticket),
    "search_knowledge": (Search, Matches),
}


class Plan(Strict):
    actions: list[
        Literal[
            "get_account",
            "get_service_status",
            "get_ticket",
            "search_knowledge",
            "recall_memory",
            "propose_ticket",
        ]
    ] = Field(max_length=4)
    ticket_id: TicketId | Literal[""]
    service_id: Service | Literal[""]


class Message(Strict):
    dialog: Key
    text: Text


class Confirmation(Strict):
    dialog: Key
    proposal_id: Key
    idempotency_key: Key


class Fact(Strict):
    value: Annotated[str, Field(min_length=1, max_length=240)]
