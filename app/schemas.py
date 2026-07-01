from pydantic import BaseModel


class AgentCreate(BaseModel):
    display_name: str
    persona: str
    role: str
    starting_balance: float
    color: str | None = None


class UserCommand(BaseModel):
    agent_id: str
    command: str


class FreezeRequest(BaseModel):
    agent_id: str
    reason: str
    actor: str | None = "Operator"
    force: bool | None = False


class NoteRequest(BaseModel):
    detail: str
    agent_id: str | None = None


class WarnRequest(BaseModel):
    agent_id: str
    reason: str
