"""Transitional imports for the former application-package module.

New code imports preparation APIs from :mod:`jobpipe.preparation.package` and
legacy profile types from :mod:`jobpipe.applicant.legacy`.
"""

from jobpipe.applicant.legacy import BaseProfile as BaseProfile
from jobpipe.applicant.legacy import ProfileProject as ProfileProject
from jobpipe.applicant.legacy import parse_base_profile as _parse_base_profile
from jobpipe.preparation.package import ApplicationPackagePaths as ApplicationPackagePaths
from jobpipe.preparation.package import PACKAGE_FOCUS_TERMS as PACKAGE_FOCUS_TERMS
from jobpipe.preparation.package import PACKAGE_READY_STATUSES as PACKAGE_READY_STATUSES
from jobpipe.preparation.package import PACKAGE_SKILL_PRIORITY as PACKAGE_SKILL_PRIORITY
from jobpipe.assessment.score import RESUME_KEYWORDS as RESUME_KEYWORDS
from jobpipe.preparation.package import application_package_paths as application_package_paths
from jobpipe.preparation.package import applications_dir as applications_dir
from jobpipe.preparation.package import build_application_package as build_application_package
from jobpipe.preparation.package import existing_package as existing_package
from jobpipe.preparation.package import load_base_profile as load_base_profile
from jobpipe.preparation.package import package_directory_for_job as package_directory_for_job
from jobpipe.preparation.package import profile_path as profile_path
