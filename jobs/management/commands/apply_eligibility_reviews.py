"""Store hand-read eligibility for jobs whose source didn't say where applicants may live.

Input: a JSON list of {"pk", "scope", "countries", "regions", "evidence", "onsite", "note"} as written by
a reviewer reading each listing. A review is stored only when its quote is found in the listing text
(or it records that the listing says nothing); the job is then saved so its eligibility and label update.
"""
import json
import sys

from django.core.management.base import BaseCommand

from jobs.models import Job
from jobs.services import eligibility


class Command(BaseCommand):
    help = "Apply reviewed eligibility from a JSON file (or - for stdin). Dry run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--method", default="claude_code_reading")

    def handle(self, *args, **options):
        rows = json.load(sys.stdin if options["path"] == "-" else open(options["path"]))
        jobs = Job.objects.in_bulk([row["pk"] for row in rows])
        counts = {"stored": 0, "rejected": 0, "missing": 0}
        for row in rows:
            job = jobs.get(row["pk"])
            if job is None:
                counts["missing"] += 1
                continue
            evidence = " ".join(str(row.get("evidence") or "").split())
            regions = [r for r in row.get("regions") or [] if r in eligibility.REVIEW_REGIONS]
            scope = row.get("scope")
            decisive = scope in (eligibility.WORLDWIDE, eligibility.RESTRICTED)
            if scope not in (eligibility.WORLDWIDE, eligibility.RESTRICTED, eligibility.UNKNOWN) or (
                    decisive and (not evidence or evidence not in eligibility.listing_text(job))) or (
                    scope == eligibility.RESTRICTED and not (row.get("countries") or regions)):
                counts["rejected"] += 1
                self.stdout.write(f"  rejected {job.pk}: {scope} {evidence[:80]!r}")
                continue
            review = eligibility.make_review(job, scope, row.get("countries") or [], regions, evidence,
                                             row.get("onsite"), options["method"])
            counts["stored"] += 1
            if options["apply"]:
                job.raw_data = {**(job.raw_data or {}), "eligibility_review": review}
                job.save(update_fields=["raw_data"])
        self.stdout.write(f"{'Applied' if options['apply'] else 'Would apply'}: {counts}")
