"""One fetcher per job system. Each takes the company's id on that system
and returns a list of Job objects.

To support a new job system: write fetchers/<name>.py with a fetch()
function, then add it to FETCHERS below. If its list has no descriptions,
also add a way to download one job's description to DESCRIPTIONS: scoring
calls it only for jobs that passed the pre-filter.
"""

from . import (amazon, ashby, avature, deel, greenhouse, jibe, lever, microsoft, phenom, radancy, revolut,
               teamtailor, workable, workday)

FETCHERS = {
    "greenhouse": greenhouse.fetch,
    "lever": lever.fetch,
    "lever_eu": lambda site: lever.fetch(site, eu=True),
    "ashby": ashby.fetch,
    "workable": workable.fetch,
    "workday": workday.fetch,
    "jibe": jibe.fetch,
    "teamtailor": teamtailor.fetch,
    "amazon": amazon.fetch,
    "microsoft": microsoft.fetch,
    # HTML-based sites: more fragile, they break if the site changes its pages.
    "phenom": phenom.fetch,
    "radancy": radancy.fetch,
    "avature": avature.fetch,
    "deel": deel.fetch,
    "revolut": revolut.fetch,
}

# Job systems whose list has no description. Each takes the job (a dict with
# ats_id, ats_job_id and url) and returns its description as plain text.
DESCRIPTIONS = {
    "workable": lambda job: workable.fetch_description(job["ats_id"], job["ats_job_id"]),
    "workday": lambda job: workday.fetch_description(job["url"]),
    "microsoft": lambda job: microsoft.fetch_description(job["ats_id"], job["ats_job_id"]),
    "phenom": lambda job: phenom.fetch_description(job["url"]),
    "radancy": lambda job: radancy.fetch_description(job["url"]),
    "avature": lambda job: avature.fetch_description(job["url"]),
    "deel": lambda job: deel.fetch_description(job["url"]),
    "revolut": lambda job: revolut.fetch_description(job["url"]),
}
