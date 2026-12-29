"""Compatibility exports for the historical :mod:`jobpipe.db` API.

Canonical code imports persistence, job services, and initialization directly.
"""

from jobpipe.core.persistence.schema import SCHEMA as SCHEMA
from jobpipe.core.persistence.schema import APPLICATION_EXECUTION_SCHEMA as APPLICATION_EXECUTION_SCHEMA
from jobpipe.core.persistence.schema import OPPORTUNITY_ACTION_SCHEMA as OPPORTUNITY_ACTION_SCHEMA
from jobpipe.core.persistence.database import connect as connect
from jobpipe.core.persistence.database import initialize_schema as initialize_schema
from jobpipe.core.persistence.database import _migrate_discovery_verifications as _migrate_discovery_verifications
from jobpipe.core.persistence.database import _migrate_jobs as _migrate_jobs
from jobpipe.core.persistence.database import _migrate_job_analysis as _migrate_job_analysis
from jobpipe.core.persistence.database import _migrate_source_run_stats as _migrate_source_run_stats
from jobpipe.discovery.index import _manual_external_id as _manual_external_id
from jobpipe.discovery.index import insert_job as insert_job
from jobpipe.discovery.index import update_job as update_job
from jobpipe.core.persistence.jobs import set_review_status as set_review_status
from jobpipe.core.persistence.jobs import fetch_one as fetch_one
from jobpipe.core.persistence.jobs import fetch_all as fetch_all
from jobpipe.core.persistence.jobs import get_job as get_job
from jobpipe.core.persistence.jobs import get_job_by_provider_external_id as get_job_by_provider_external_id
from jobpipe.core.persistence.jobs import get_analysis as get_analysis
from jobpipe.core.persistence.jobs import get_classification as get_classification
from jobpipe.discovery.index import upsert_classification as upsert_classification
from jobpipe.core.persistence.jobs import get_application as get_application
from jobpipe.core.persistence.jobs import set_followup_at as set_followup_at
from jobpipe.core.persistence.jobs import upsert_analysis as upsert_analysis
from jobpipe.core.persistence.jobs import upsert_packet_paths as upsert_packet_paths
from jobpipe.core.persistence.jobs import set_status as set_status
from jobpipe.core.persistence.jobs import list_jobs as list_jobs
from jobpipe.core.persistence.jobs import insert_feedback as insert_feedback
from jobpipe.core.persistence.jobs import list_feedback_with_analysis as list_feedback_with_analysis
from jobpipe.assessment.search import list_review_jobs as list_review_jobs
from jobpipe.core.persistence.jobs import shortlist_jobs as shortlist_jobs
from jobpipe.core.persistence.jobs import due_followups as due_followups
from jobpipe.core.persistence.jobs import export_applications_csv as export_applications_csv
from jobpipe.use_cases.initialize import init_database as init_database
