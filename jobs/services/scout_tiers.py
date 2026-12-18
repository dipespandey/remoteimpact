"""Consistent Scout tiers, including results restored from persisted reasons."""
import re


CLOSE_LABEL = 'Close match, not exact'
ORDER = {'good': 0, 'consider': 1, 'also': 2}
# Details the seeker should check on a listing that fits what they asked for. They
# stay visible as checks, but they don't make the fit itself uncertain. A worldwide
# listing for a stated country is not one: the requested location is unconfirmed.
INFORMATIONAL = frozenset({'location_required', 'listing_age'})
# Below this score an exact fit with details to confirm stays "worth considering":
# on the Dec 8 eval set, promoted picks under 40 were mostly graded loosely related or worse.
INFORMATIONAL_MIN_SCORE = 40
DOUBT_WORDING = re.compile(r'needs? confirmation|not established', re.I)


def tier_for_job(job):
    from jobs.services.scout_constraints import CAVEAT_TEXT

    reasons = [str(reason) for reason in getattr(job, 'scout_reasons', []) or []]
    if getattr(job, 'scout_close_match', False) or any(reason.startswith(CLOSE_LABEL) for reason in reasons):
        return 'also'
    caveats = list(getattr(job, 'scout_caveats', []) or [])
    informational_text = {CAVEAT_TEXT[key] for key in INFORMATIONAL}
    checks = [reason for reason in reasons if reason.startswith('Check:')]
    doubts = ([caveat for caveat in caveats if caveat not in INFORMATIONAL]
              or [check for check in checks if check not in informational_text]
              or [reason for reason in reasons if reason.startswith('Worth considering:') or DOUBT_WORDING.search(reason)])
    if doubts:
        return 'consider'
    explained = bool(caveats) or bool(checks)
    if getattr(job, 'scout_needs_confirmation', False) and not explained:
        return 'consider'
    # Reviewer picks are scored after ranking; the final tier uses the recorded score.
    score = getattr(job, 'scout_score', None)
    if explained and score is not None and score < INFORMATIONAL_MIN_SCORE:
        return 'consider'
    return 'good'


def groups(jobs):
    jobs = list(jobs or [])
    return [
        {'key': 'good', 'heading': 'Good matches',
         'description': 'Roles that match your requested work and pass our eligibility checks.',
         'jobs': [job for job in jobs if tier_for_job(job) == 'good']},
        {'key': 'consider', 'heading': 'Worth considering',
         'description': 'Relevant work with differences or details to confirm. Review the checks before applying.',
         'jobs': [job for job in jobs if tier_for_job(job) == 'consider']},
        {'key': 'also', 'heading': 'We also found these',
         'description': 'Close to what you asked for, but not an exact match. Each one says how it differs.',
         'jobs': [job for job in jobs if tier_for_job(job) == 'also']},
    ]
