"""Provider registry and dispatch for job discovery.

The registry maps the supported public source names, ``greenhouse`` and
``lever``, to their fetch adapters. Dispatch performs no network I/O itself;
the selected adapter owns source validation, retrieval, and normalization.
"""

from __future__ import annotations

from jobpipe.discovery.providers.greenhouse import fetch_greenhouse_jobs
from jobpipe.discovery.providers.lever import fetch_lever_jobs

# Each fetcher accepts the original JobSource and returns its DiscoveredJob list.
PROVIDER_FETCHERS = {
    "greenhouse": fetch_greenhouse_jobs,
    "lever": fetch_lever_jobs,
}


def discover_jobs(source):
    """Return jobs from the adapter named by ``source.provider``.

    Provider lookup ignores leading/trailing whitespace and letter case. The
    original, unmodified source is passed to the fetcher, so provider-specific
    configuration and result contracts remain with that adapter. Fetcher
    exceptions and return values pass through unchanged.

    Raises:
        ValueError: If the normalized provider name is absent or unsupported.
            The message contains the original ``source.provider`` value.
    """
    provider = (source.provider or "").lower().strip()
    fetcher = PROVIDER_FETCHERS.get(provider)
    if not fetcher:
        raise ValueError(f"Unsupported provider: {source.provider}")
    return fetcher(source)
