"""Measure local discovery ingest and retrieval on deterministic synthetic boards."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from jobpipe.core.models import DiscoveredJob, JobSource, SearchProfile
from jobpipe.discovery.index import search
from jobpipe.discovery.service import ingest_sync
from jobpipe.use_cases.initialize import init_database


def benchmark(size: int) -> dict:
    """Time first and repeated ingest, FTS, and complete fit ranking in seconds."""
    previous = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="jobpipe-discovery-") as directory:
        try:
            os.chdir(directory)
            init_database()
            source = JobSource(provider="greenhouse", company="Synthetic Research",
                               company_slug="synthetic", include_keywords=["nevermatch"])
            profile = SearchProfile(name="benchmark")
            postings = [
                DiscoveredJob(provider="greenhouse", external_id=str(number),
                              company=source.company,
                              title=f"Data Engineer / Team {number % 100}",
                              location="Remote US", remote=True,
                              description="Build Python data pipelines and maintain PostgreSQL analytics.",
                              source_url=f"https://boards.greenhouse.io/synthetic/jobs/{number}",
                              apply_url=f"https://boards.greenhouse.io/synthetic/jobs/{number}")
                for number in range(1, size + 1)
            ]
            result = {"postings": size}
            with patch("jobpipe.discovery.ingest.discover_provider_jobs", return_value=postings):
                for key in ("initial_ingest_seconds", "repeat_ingest_seconds"):
                    started = perf_counter()
                    ingest_sync([source], profile)
                    result[key] = round(perf_counter() - started, 4)
            for sort in ("relevance", "fit"):
                durations = []
                for _ in range(3):
                    started = perf_counter()
                    page = search(query="python", sort_by=sort, limit=20)
                    durations.append(perf_counter() - started)
                    assert page["total"] == size
                result[f"{sort}_median_seconds"] = round(statistics.median(durations), 4)
            return result
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sizes", type=int, nargs="*", default=[1000, 10000])
    for count in parser.parse_args().sizes:
        print(json.dumps(benchmark(count)), flush=True)
