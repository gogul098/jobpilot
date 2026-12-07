"""Shapes the LLM must return. Validated with pydantic; invalid output is retried on another model."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Skill(BaseModel):
    name: str
    importance: Literal["must", "nice"] = "must"
    aliases: list[str] = Field(default_factory=list)


class Contact(BaseModel):
    name: str | None = None
    role: str | None = None          # "HR Manager", "Talent Acquisition" ...
    email: str | None = None


class JDProfile(BaseModel):
    title: str
    company: str | None = None
    location: str | None = None
    work_mode: Literal["onsite", "hybrid", "remote", "unknown"] = "unknown"
    employment_type: str | None = None          # internship, full-time ...
    seniority: str | None = None                # intern, junior, mid ...
    duration: str | None = None
    stipend_or_salary: str | None = None
    eligibility: list[str] = Field(default_factory=list)   # batch, degree, CGPA ...
    responsibilities: list[str] = Field(default_factory=list)
    hard_skills: list[Skill] = Field(default_factory=list)
    soft_skills: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)       # other ATS phrases worth mirroring
    deadline: str | None = None
    apply_email: str | None = None
    contacts: list[Contact] = Field(default_factory=list)   # recruiters / HR named in the posting
    company_website: str | None = None                       # domain or URL if the posting gives one
    red_flags: list[str] = Field(default_factory=list)
    interview_focus: list[str] = Field(default_factory=list)


class Revision(BaseModel):
    id: str
    new_text: str
    reason: str
    keywords_added: list[str] = Field(default_factory=list)


class SkillPlacement(BaseModel):
    skill: str
    category: str          # one of the resume's existing Skills line labels


class RevisionSet(BaseModel):
    revisions: list[Revision]
    skill_placements: list[SkillPlacement] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)   # in JD, absent from resume; never auto-added
    general_advice: list[str] = Field(default_factory=list)


class HumanizedItem(BaseModel):
    id: str
    text: str


class HumanizedSet(BaseModel):
    items: list[HumanizedItem]


class EmailDraft(BaseModel):
    subject: str
    body: str
    projects_used: list[str] = Field(default_factory=list)


class TargetRole(BaseModel):
    title: str                                   # a searchable job title, e.g. "Machine Learning Engineer"
    seniority: str | None = None                 # intern | entry | junior | mid | senior
    why: str = ""                                # one line, from the resume


class ResumeProfile(BaseModel):
    """What jobs this resume is a good fit for (resume only, no job description)."""
    name: str | None = None
    experience_level: Literal["student", "intern", "entry", "junior", "mid", "senior"] = "entry"
    target_roles: list[TargetRole] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)          # tools/skills the resume really shows
    domains: list[str] = Field(default_factory=list)         # e.g. "computer vision", "fintech"
    locations: list[str] = Field(default_factory=list)       # places named in the resume header/education


# ---------------- PDF import ----------------

class ContactItem(BaseModel):
    text: str                                     # as shown, e.g. "github.com/gogul098"
    url: str | None = None                        # link target if any (mailto:, https://)


class ImportedEntry(BaseModel):
    title: str = ""                               # company / project / school
    subtitle: str = ""                            # role / degree
    dates: str = ""
    location: str = ""
    stack: str = ""                               # tech list shown next to a project title
    bullets: list[str] = Field(default_factory=list)


class SkillRow(BaseModel):
    label: str = ""
    items: str = ""                               # "Python, SQL, Java" exactly as written


class ImportedSection(BaseModel):
    title: str
    kind: Literal["summary", "entries", "skills", "list", "text"] = "text"
    text: str = ""                                # summary / text
    entries: list[ImportedEntry] = Field(default_factory=list)
    skills: list[SkillRow] = Field(default_factory=list)
    items: list[str] = Field(default_factory=list)   # list sections (certifications, achievements ...)


class ImportedResume(BaseModel):
    name: str = ""
    contact: list[ContactItem] = Field(default_factory=list)
    sections: list[ImportedSection] = Field(default_factory=list)
