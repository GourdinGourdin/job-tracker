"""One fetcher per job system. Each takes the company's id on that system
and returns a list of Job objects.

To support a new job system: write fetchers/<name>.py with a fetch()
function, then add it to FETCHERS below.
"""

from . import ashby, greenhouse, lever, workable

FETCHERS = {
    "greenhouse": greenhouse.fetch,
    "lever": lever.fetch,
    "lever_eu": lambda site: lever.fetch(site, eu=True),
    "ashby": ashby.fetch,
    "workable": workable.fetch,
}
