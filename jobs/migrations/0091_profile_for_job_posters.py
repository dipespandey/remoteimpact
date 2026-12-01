from django.db import migrations


def give_posters_an_employer_profile(apps, schema_editor):
    """Posting a role never created a profile, so paying posters were sent to account-type onboarding."""
    Job = apps.get_model("jobs", "Job")
    UserProfile = apps.get_model("jobs", "UserProfile")
    posters = Job.objects.filter(poster__isnull=False, poster__profile__isnull=True).values_list("poster_id", flat=True)
    UserProfile.objects.bulk_create(
        [UserProfile(user_id=user_id, account_type="employer") for user_id in set(posters)],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [("jobs", "0090_feature_trial")]
    operations = [migrations.RunPython(give_posters_an_employer_profile, migrations.RunPython.noop)]
