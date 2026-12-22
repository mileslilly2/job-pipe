"""Transitional imports for verified applicant and eligibility contracts.

Applicant fact types now live in :mod:`jobpipe.applicant.models`; assessment
operations live in :mod:`jobpipe.assessment.eligibility`.
"""

from jobpipe.applicant.models import ApplicantFacts as ApplicantFacts
from jobpipe.applicant.models import Authorization as Authorization
from jobpipe.applicant.models import VerifiedFact as VerifiedFact
from jobpipe.assessment.eligibility import Assessment as Assessment
from jobpipe.assessment.eligibility import Check as Check
from jobpipe.assessment.eligibility import EligibilityStatus as EligibilityStatus
from jobpipe.assessment.eligibility import assess_eligibility as assess_eligibility
from jobpipe.assessment.eligibility import load_applicant as load_applicant
