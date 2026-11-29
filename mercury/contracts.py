from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, field_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: str = Field(min_length=8, max_length=200)
    name: str = Field(default="", max_length=100)

    @field_validator("email", "name", mode="before")
    @classmethod
    def trim_identity(cls, v):
        return v.strip() if isinstance(v, str) else v


class Profile(Input):
    name: str = Field(default="", max_length=100)
    target: str = Field(default="", max_length=200)
    location: str = Field(default="", max_length=200)
    skills: str = Field(default="", max_length=20000)
    experience: str = Field(default="", max_length=20000)


class Resume(Input):
    name: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=30000)


class Generate(Input):
    name: str = Field(default="", max_length=200)


class Revise(Resume):
    resumeId: str


class Tailor(Generate):
    resumeId: str
    jobId: str


class Job(Input):
    title: str = Field(min_length=1, max_length=200)
    company: str = Field(min_length=1, max_length=200)
    location: str = Field(default="", max_length=200)
    description: str = Field(min_length=1, max_length=20000)
    url: str = Field(default="", max_length=2000)
    match: dict | None = None


class Application(Input):
    jobId: str
    resumeId: str


class ApplicationStatus(Input):
    applicationId: str
    status: Literal["Draft", "Submitted", "Interview", "Offer", "Rejected", "Withdrawn"]
    confirmed: bool = False


class Guide(Input):
    applicationId: str


class Chat(Input):
    threadId: str
    message: str = Field(min_length=1, max_length=8000)


class ThreadDelete(Input):
    threadId: str
    confirmed: Literal[True]


class Execute(Input):
    threadId: str
    proposalId: str
    confirmed: Literal[True]


class WorkflowStart(Input):
    name: str = Field(default="Career workflow", max_length=200)
    resumeId: str = ""
    jobId: str = ""


class WorkflowAdvance(Input):
    workflowId: str
    expectedStep: str
    confirmed: Literal[True]
    jobId: str = ""


class WorkflowCancel(Input):
    workflowId: str


class PlanCreate(Input):
    goal: str = Field(min_length=1, max_length=2000)
    objective: Literal[
        "research", "tailor", "apply", "interview", "full", "resume", "web_research"
    ] = "full"
    resumeId: str = ""
    jobIds: list[str] = Field(default_factory=list, max_length=3)
    applicationId: str = ""
    query: str = Field(default="", max_length=200)
    location: str = Field(default="", max_length=200)
    useModel: bool = False


class PlanStep(Input):
    planId: str
    stepId: str
    revision: int = Field(ge=1)
    confirmed: Literal[True]


class PlanChange(Input):
    planId: str
    revision: int = Field(ge=1)
    confirmed: Literal[True]


class PlanGrant(PlanChange):
    stepIds: list[str] = Field(min_length=1, max_length=16)
    minutes: int = Field(default=15, ge=1, le=30)


class GrantedRun(Input):
    planId: str
    revision: int = Field(ge=1)
    grantId: str


class GrantRevoke(Input):
    grantId: str
    confirmed: Literal[True]


class MemorySettings(Input):
    shortEnabled: bool = True
    midEnabled: bool = True
    longEnabled: bool = True
    reflectionEnabled: bool = True
    recentMessages: int = Field(default=12, ge=2, le=40)
    shortBudget: int = Field(default=12000, ge=1000, le=30000)
    midBudget: int = Field(default=6000, ge=1000, le=20000)
    longBudget: int = Field(default=8000, ge=1500, le=30000)


class MemoryNote(Input):
    label: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=20000)
    confirmed: Literal[True]


class MemoryRevision(Input):
    sourceId: str
    text: str = Field(min_length=1, max_length=20000)
    confirmed: Literal[True]


class MemoryForget(Input):
    sourceId: str
    confirmed: Literal[True]


class WebSearch(Input):
    query: str = Field(min_length=1, max_length=300)
    limit: int = Field(default=5, ge=1, le=10)


class PageRead(Input):
    url: str = Field(min_length=1, max_length=2000)


class FormFields(Input):
    first_name: str = Field(default="", max_length=100)
    last_name: str = Field(default="", max_length=100)
    full_name: str = Field(default="", max_length=200)
    email: str = Field(default="", max_length=254)
    phone: str = Field(default="", max_length=80)
    linkedin: str = Field(default="", max_length=500)
    portfolio: str = Field(default="", max_length=500)


class FormPrepare(Input):
    applicationId: str
    fields: FormFields = Field(default_factory=FormFields)


class FormFill(Input):
    draftId: str


class JobSearch(Input):
    q: str = Field(default="", max_length=200)
    location: str = Field(default="", max_length=200)
    resumeId: str = ""


class ResumeMatch(Input):
    resumeId: str
    jobId: str


class MemorySearch(Input):
    query: str = Field(min_length=1, max_length=500)


class ToolPrepare(Input):
    name: str = Field(min_length=1, max_length=100)
    arguments: dict


class ToolCall(Input):
    approvalId: str
    confirmed: Literal[True]


class ToolPolicy(Input):
    name: str
    enabled: bool


class SkillPolicy(Input):
    name: str = Field(min_length=1, max_length=64)
    enabled: bool
