"""Impact areas employers ask about, with live counts of the remote roles we list in each."""
from django.core.cache import cache
from django.db.models import Q

from jobs.services.job_service import JobService

ENGINEERING_TITLE = Q(title__iregex=r"engineer|developer|software|data scientist|machine learning")

AREAS = (
    {"key": "climate", "label": "Climate and clean energy", "category": "climate-environment",
     "slugs": ("climate-environment", "energy", "transportation", "buildings", "food-agriculture-land-use",
               "materials-manufacturing")},
    {"key": "ai_safety", "label": "AI safety and governance", "category": "ai-safety", "slugs": ("ai-safety",)},
    {"key": "global_health", "label": "Global health and biosecurity", "category": "global-health",
     "slugs": ("global-health", "biosecurity")},
)


def hiring_areas():
    """{key: {"label", "category", "roles", "organizations", "engineering_roles"}} for open roles, cached briefly."""
    cached = cache.get("hiring-areas:v1")
    if cached is not None:
        return cached
    live = JobService.get_available_jobs()
    result = {}
    for area in AREAS:
        roles = live.filter(category__slug__in=area["slugs"])
        result[area["key"]] = {
            "label": area["label"], "category": area["category"], "roles": roles.count(),
            "organizations": roles.values("organization").distinct().count(),
            "engineering_roles": roles.filter(ENGINEERING_TITLE).count(),
        }
    cache.set("hiring-areas:v1", result, 600)
    return result


def summary():
    """One sentence for agents: how many remote roles we list in each area."""
    areas = hiring_areas()
    climate, safety, health = areas["climate"], areas["ai_safety"], areas["global_health"]
    return (
        f"It currently lists {climate['roles']:,} remote climate and clean-energy roles "
        f"({climate['engineering_roles']:,} of them engineering or data roles), {safety['roles']:,} AI safety and "
        f"governance roles and {health['roles']:,} global health and biosecurity roles."
    )
