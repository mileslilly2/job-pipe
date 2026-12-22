"""Compatibility exports for the former :mod:`jobpipe.analytics` module.

New internal code imports implementation modules such as
``jobpipe.analytics.report`` directly. Explicit aliases preserve the previous
module-level names while keeping each implementation in one canonical module.
"""

from jobpipe.analytics.report import AnalyticsReport as AnalyticsReport
from jobpipe.analytics.report import Any as Any
from jobpipe.analytics.report import Counter as Counter
from jobpipe.analytics.report import HIGH_FIT_THRESHOLD as HIGH_FIT_THRESHOLD
from jobpipe.analytics.report import TOP_LIMIT as TOP_LIMIT
from jobpipe.analytics.report import _decorate_jobs as _decorate_jobs
from jobpipe.analytics.report import _display_status as _display_status
from jobpipe.analytics.report import _is_actionable as _is_actionable
from jobpipe.analytics.report import _is_active_job as _is_active_job
from jobpipe.analytics.report import _is_high_fit_active as _is_high_fit_active
from jobpipe.analytics.report import _job_bucket as _job_bucket
from jobpipe.analytics.report import _parse_timestamp as _parse_timestamp
from jobpipe.analytics.report import _role_family_rates as _role_family_rates
from jobpipe.analytics.report import _skip_reasons as _skip_reasons
from jobpipe.analytics.report import _source_label as _source_label
from jobpipe.analytics.report import _top_apply_candidates as _top_apply_candidates
from jobpipe.analytics.report import _top_role_families_by_score as _top_role_families_by_score
from jobpipe.analytics.report import _top_sources_by_high_fit_jobs as _top_sources_by_high_fit_jobs
from jobpipe.analytics.report import application_package_paths as application_package_paths
from jobpipe.analytics.report import build_analytics_report as build_analytics_report
from jobpipe.analytics.report import dataclass as dataclass
from jobpipe.analytics.report import datetime as datetime
from jobpipe.analytics.report import defaultdict as defaultdict
from jobpipe.analytics.report import due_followups as due_followups
from jobpipe.analytics.report import fetch_all as fetch_all
from jobpipe.analytics.report import field as field
from jobpipe.analytics.report import list_jobs as list_jobs
from jobpipe.analytics.report import load_learned_weights as load_learned_weights
from jobpipe.analytics.report import load_search_profile as load_search_profile
from jobpipe.analytics.report import normalize_role_family as normalize_role_family
from jobpipe.analytics.report import score_job_fit_breakdown as score_job_fit_breakdown
from jobpipe.analytics.report import timedelta as timedelta
from jobpipe.analytics.report import timezone as timezone
