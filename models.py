"""Data shapes shared by every part of the tool.

pydantic checks the types for us: if a fetcher forgets a title or passes
a number where text is expected, we get a clear error instead of bad data.
"""

from datetime import datetime

from pydantic import BaseModel


class Company(BaseModel):
    id: str                      # short unique name, e.g. "mistral-ai"
    name: str
    category: str                # startup | scaleup | bigtech | corporate | fund
    ats: str                     # which job system: a key of fetchers.FETCHERS (greenhouse, workday...) or manual
    ats_id: str | None = None    # the company's name inside that job system
    careers_url: str
    starred: bool = False
    domain: str | None = None    # website, e.g. "mistral.ai": used to show the logo
    # Keep only jobs whose title contains one of these words (case and accents
    # ignored). For huge feeds (Vinci): other jobs never enter the database.
    title_keywords: list[str] = []


class Job(BaseModel):
    """One job posting, in the same shape whatever site it came from."""

    ats_job_id: str              # the posting's id on the job system
    title: str
    location: str = ""
    remote: str | None = None    # onsite | hybrid | remote (None = unknown)
    department: str = ""
    employment_type: str = ""    # as written by the company, e.g. "FullTime", "Intern"
    url: str
    description: str = ""        # plain text, no HTML
    posted_at: datetime | None = None
