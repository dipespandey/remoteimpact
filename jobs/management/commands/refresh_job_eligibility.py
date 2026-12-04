"""Recompute where applicants may live for jobs, e.g. after a bulk update or a parser change."""
from django.core.management.base import BaseCommand

from jobs.models import Job
from jobs.services.eligibility import refresh
from jobs.services.job_service import JobService


class Command(BaseCommand):
    help = "Recompute Job.eligibility and its filter tokens (open roles only unless --all)."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Every job, not just open ones.")

    def handle(self, *args, **options):
        jobs = Job.objects.all() if options["all"] else JobService.get_available_jobs()
        self.stdout.write(f"Updated {refresh(jobs)} of {jobs.count()} jobs.")
