import json
import os
from django import forms
from jobs.services.employer_attribution import HEARD_FROM
from allauth.account.forms import LoginForm, SignupForm

from django_countries.widgets import CountrySelectWidget

from .models import (
    Application,
    AssistantSubscription,
    Category,
    Job,
    JobAlert,
    Organization,
    UserProfile,
)


class SignInForm(LoginForm):
    """Keep allauth's authentication flow with a shared email/username field."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["login"].label = "Email or username"
        self.fields["login"].widget.attrs.update({
            "placeholder": "Email or username",
            "autocomplete": "username",
            "autocapitalize": "none",
            "spellcheck": "false",
        })


class GuardedSignupForm(SignupForm):
    """Email signup that refuses form bots. Each account sends mail to an address nobody has verified."""

    def clean(self):
        cleaned = super().clean()
        from allauth.core.context import request
        from jobs.security import looks_like_form_bot, signup_quota_exceeded

        if self.errors or request is None:
            return cleaned
        if looks_like_form_bot(request) or signup_quota_exceeded(request):
            raise forms.ValidationError(
                "We couldn't create this account. Continue with Google or LinkedIn, or write to hello@remoteimpact.org.")
        return cleaned


class OnboardingTypeForm(forms.Form):
    account_type = forms.ChoiceField(
        choices=UserProfile.AccountType.choices,
        widget=forms.RadioSelect,
        label="I am here to...",
    )


class EmployerOnboardingForm(forms.ModelForm):
    class Meta:
        model = Organization
        fields = ["name", "website", "description"]
        labels = {
            "name": "Company Name",
            "description": "What do you do? (Short bio)",
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        base_class = "input"
        for field in self.fields.values():
            field.widget.attrs.update({"class": base_class})


class OrgImpactProfileForm(forms.ModelForm):
    """Form for organization impact profile during onboarding."""

    class Meta:
        model = Organization
        fields = [
            "organization_type",
            "founded_year",
            "team_size",
            "remote_culture",
            "impact_statement",
            "impact_metric_name",
            "impact_metric_value",
            "has_public_impact_report",
            "impact_report_url",
            "has_public_financials",
            "financials_url",
        ]
        labels = {
            "organization_type": "Organization type",
            "founded_year": "Year founded",
            "team_size": "Team size",
            "remote_culture": "Work culture",
            "impact_statement": "Your impact statement",
            "impact_metric_name": "Key impact metric",
            "impact_metric_value": "Metric value",
            "has_public_impact_report": "We publish an impact report",
            "impact_report_url": "Impact report URL",
            "has_public_financials": "Our financials are public",
            "financials_url": "Financials URL (990, annual report, etc.)",
        }
        widgets = {
            "impact_statement": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "We help reduce carbon emissions by providing renewable energy solutions to underserved communities...",
                }
            ),
            "impact_metric_name": forms.TextInput(
                attrs={"placeholder": "e.g., Lives saved, Trees planted, Students taught"}
            ),
            "impact_metric_value": forms.TextInput(
                attrs={"placeholder": "e.g., 50,000+, 1.2M, 10,000/year"}
            ),
            "impact_report_url": forms.URLInput(
                attrs={"placeholder": "https://yourorg.org/impact-report"}
            ),
            "financials_url": forms.URLInput(
                attrs={"placeholder": "https://yourorg.org/financials"}
            ),
            "founded_year": forms.NumberInput(
                attrs={"placeholder": "2019", "min": 1800, "max": 2030}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        base_class = "input"
        checkbox_class = "checkbox"

        for name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.update({"class": checkbox_class})
            else:
                field.widget.attrs.update({"class": base_class})


class SeekerOnboardingForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ["headline", "bio", "linkedin_url", "years_experience", "country"]
        labels = {
            "headline": "Professional Headline",
            "bio": "About Me",
            "years_experience": "Years of Experience",
            "country": "Country (for eligibility)",
        }
        widgets = {
            "bio": forms.Textarea(
                attrs={
                    "rows": 4,
                    "placeholder": "I am a product manager passionate about...",
                }
            ),
            "country": CountrySelectWidget(attrs={"class": "input select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        base_class = "input"
        for field in self.fields.values():
            field.widget.attrs.update({"class": base_class})


class JobSubmissionForm(forms.Form):
    """Collect job + organization details for manual postings."""

    heard_from = forms.ChoiceField(
        label="How did you hear about Remote Impact?",
        choices=HEARD_FROM,
        required=False,
    )

    organization_name = forms.CharField(
        label="Organization name",
        max_length=200,
        help_text="Who is hiring for this role?",
    )
    organization_website = forms.URLField(
        label="Organization website",
        required=False,
    )
    organization_description = forms.CharField(
        label="What does your organization do?",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    title = forms.CharField(
        label="Role title",
        max_length=200,
    )
    category = forms.ModelChoiceField(
        label="Impact area",
        queryset=Category.objects.none(),
        empty_label="Select a category",
    )
    job_type = forms.ChoiceField(
        label="Engagement type",
        choices=Job.JOB_TYPE_CHOICES,
    )
    location = forms.CharField(
        label="Location / time zone notes",
        max_length=200,
        required=False,
        initial="Remote",
    )

    description = forms.CharField(
        label="Role overview",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    requirements = forms.CharField(
        label="Key responsibilities & requirements",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    impact = forms.CharField(
        label="Impact you'll drive",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    benefits = forms.CharField(
        label="Benefits & perks",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    custom_questions = forms.JSONField(
        required=False,
        widget=forms.HiddenInput(),
        initial=[],
    )

    salary_currency = forms.CharField(
        label="Currency",
        max_length=3,
        initial="USD",
    )
    salary_min = forms.DecimalField(
        label="Salary / rate (min)",
        required=False,
        max_digits=10,
        decimal_places=2,
    )
    salary_max = forms.DecimalField(
        label="Salary / rate (max)",
        required=False,
        max_digits=10,
        decimal_places=2,
    )

    application_url = forms.URLField(
        label="External application URL",
        required=False,
        help_text="Optional. Leave blank to take applications through Remote Impact.",
    )
    application_email = forms.EmailField(
        label="Application email",
        required=False,
        help_text="Optional: email for direct applicants",
    )
    how_to_apply = forms.CharField(
        label="Application instructions",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    contact_email = forms.EmailField(
        label="Internal contact for this listing",
        required=False,
        help_text="For coordination; not shown publicly",
    )
    start_timeline = forms.CharField(
        label="Ideal start date / timeline",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.all()
        base_input = {
            "class": "input"
        }
        base_textarea = {
            "class": "input"
        }

        input_placeholders = {
            "organization_name": "Example: Climate Forward Labs",
            "organization_website": "https://",
            "title": "Senior Product Manager",
            "location": "Remote within GMT-4 to GMT+2",
            "salary_currency": "USD",
            "salary_min": "70000",
            "salary_max": "110000",
            "application_url": "https://jobs.yourorg.com/apply",
            "application_email": "talent@yourorg.org",
            "contact_email": "ops@yourorg.org",
        }
        textarea_placeholders = {
            "organization_description": "We build tools that help cities decarbonize their fleets...",
            "description": "What this team is shipping, the outcomes, and collaboration style...",
            "requirements": "Top responsibilities, must-have skills, tools, and experience level...",
            "impact": "How this role advances your mission",
            "benefits": "Salary bands, stipends, learning budget, etc.",
            "how_to_apply": "Links to portfolio, deadline, or short answers you need",
            "start_timeline": "Start in May, interviews rolling, offer by April 15",
        }

        for name, field in self.fields.items():
            if isinstance(field.widget, forms.HiddenInput):
                continue
            if isinstance(field.widget, forms.Textarea):
                field.widget.attrs.update(base_textarea)
                placeholder = textarea_placeholders.get(name)
                if placeholder:
                    field.widget.attrs.setdefault("placeholder", placeholder)
            else:
                field.widget.attrs.update(base_input)
                placeholder = input_placeholders.get(name)
                if placeholder:
                    field.widget.attrs.setdefault("placeholder", placeholder)

    def clean_custom_questions(self):
        questions = self.cleaned_data.get("custom_questions") or []
        if isinstance(questions, str):
            try:
                questions = json.loads(questions)
            except json.JSONDecodeError as exc:
                raise forms.ValidationError("Custom questions could not be read.") from exc
        if not isinstance(questions, list):
            raise forms.ValidationError("Custom questions must be a list.")

        cleaned_questions = []
        for question in questions:
            question = str(question or "").strip()
            if not question:
                continue
            if len(question) > 300:
                raise forms.ValidationError("Each custom question must be 300 characters or fewer.")
            cleaned_questions.append(question)

        if len(cleaned_questions) > 5:
            raise forms.ValidationError("You can add up to 5 custom questions.")
        return cleaned_questions

    def clean(self):
        cleaned = super().clean()
        salary_min = cleaned.get("salary_min")
        salary_max = cleaned.get("salary_max")
        if salary_min and salary_max and salary_max < salary_min:
            self.add_error(
                "salary_max",
                "Max should be greater than or equal to the minimum salary.",
            )
        return cleaned


class JobAlertForm(forms.ModelForm):
    intent_text = forms.CharField(
        label="What kind of job do you want?",
        min_length=20,
        max_length=2000,
        widget=forms.Textarea(
            attrs={
                "rows": 5,
                "placeholder": (
                    "Example: I'm looking for remote Python or data engineering roles "
                    "at climate organizations. Mid-level, open to Europe, at least $70k. "
                    "Exclude sales and internships."
                ),
            }
        ),
    )

    class Meta:
        model = JobAlert
        fields = ["name", "intent_text", "frequency"]
        labels = {
            "name": "Scout name (optional)",
            "frequency": "Email me",
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        is_pro = False
        if user and user.is_authenticated:
            subscription = AssistantSubscription.get_or_create_for_user(user)
            is_pro = subscription.is_pro_active()
        if is_pro:
            choices = [
                (JobAlert.Frequency.INSTANT, "As soon as possible"),
                (JobAlert.Frequency.DAILY, "Once a day"),
                (JobAlert.Frequency.WEEKLY, "Once a week"),
            ]
            self.initial.setdefault("frequency", JobAlert.Frequency.INSTANT)
            self.fields["frequency"].choices = choices
        else:
            # The free plan's schedule is fixed (weekly), so the view sets it.
            del self.fields["frequency"]
        base_class = "input"
        for field in self.fields.values():
            field.widget.attrs.update({"class": base_class})


class ScoutContactForm(forms.Form):
    """Optional, purpose-limited contact details for an anonymous Scout flow."""

    scout_flow = forms.CharField(
        max_length=32,
        widget=forms.HiddenInput,
    )
    email = forms.EmailField(
        required=False,
        label="Email (optional)",
        widget=forms.EmailInput(
            attrs={
                "class": "input",
                "autocomplete": "email",
                "placeholder": "you@example.org",
            }
        ),
    )
    contact_consent = forms.BooleanField(required=False, label="Contact me about this search.")
    marketing_opt_in = forms.BooleanField(required=False, label="Send me occasional Remote Impact job updates.")

    def clean(self):
        cleaned = super().clean()
        email = cleaned.get("email")
        contact_consent = cleaned.get("contact_consent")
        marketing_opt_in = cleaned.get("marketing_opt_in")
        if not email:
            if contact_consent or marketing_opt_in:
                self.add_error("email", "Enter an email address for this preference.")
            else:
                raise forms.ValidationError("Enter an email address and choose a follow-up preference.")
        elif not contact_consent and not marketing_opt_in:
            self.add_error("contact_consent", "Tick at least one box so we know how to use your email.")
        return cleaned


class ScoutComposerForm(ScoutContactForm):
    scout_flow = forms.CharField(required=False, widget=forms.HiddenInput)
    intent = forms.CharField(min_length=20, max_length=2000, widget=forms.Textarea(attrs={"class": "textarea"}), label="Your job brief")
    source = forms.CharField(max_length=80, required=False, widget=forms.HiddenInput)

    def clean(self):
        if not any(self.data.get(field) for field in ("email", "contact_consent", "marketing_opt_in")):
            return forms.Form.clean(self)
        return super().clean()


# ---------------------------------------------------------------------------
# Application Form
# ---------------------------------------------------------------------------

class ApplicationForm(forms.ModelForm):
    """On-platform job application form."""

    class Meta:
        model = Application
        fields = [
            "full_name",
            "email",
            "phone",
            "linkedin_url",
            "portfolio_url",
            "years_experience",
            "current_location",
            "available_from",
            "willing_to_relocate",
            "salary_expectation",
            "why_great_fit",
            "cover_letter",
            "resume",
        ]
        widgets = {
            "available_from": forms.DateInput(attrs={"type": "date"}),
            "why_great_fit": forms.Textarea(attrs={"rows": 4}),
            "cover_letter": forms.Textarea(
                attrs={
                    "rows": 8,
                    "placeholder": "Tell the organization why you're a great fit for this role...",
                }
            ),
            "resume": forms.ClearableFileInput(attrs={"accept": ".pdf,.doc,.docx"}),
        }
        labels = {
            "full_name": "Full name",
            "email": "Email",
            "phone": "Phone (optional)",
            "linkedin_url": "LinkedIn URL",
            "portfolio_url": "Portfolio / website / GitHub",
            "years_experience": "Years of experience",
            "current_location": "Current location / time zone",
            "available_from": "Earliest start date",
            "willing_to_relocate": "Open to relocation",
            "salary_expectation": "Salary expectation",
            "why_great_fit": "Why are you a great fit for this role?",
            "cover_letter": "Cover letter (optional, longer-form)",
            "resume": "Resume (PDF or DOC, max 5 MB)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Required-vs-optional rules
        self.fields["full_name"].required = True
        self.fields["email"].required = True
        for name in (
            "phone",
            "linkedin_url",
            "portfolio_url",
            "years_experience",
            "current_location",
            "available_from",
            "willing_to_relocate",
            "salary_expectation",
            "why_great_fit",
            "cover_letter",
            "resume",
        ):
            self.fields[name].required = False

        # Tailwind styling
        text_class = "input"
        for name, field in self.fields.items():
            widget = field.widget
            existing = widget.attrs.get("class", "")
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs["class"] = (existing + " checkbox").strip()
            elif isinstance(widget, forms.ClearableFileInput):
                widget.attrs["class"] = (existing + " block w-full text-sm text-muted-foreground file:mr-3 file:h-9 file:rounded-full file:border-0 file:bg-muted file:px-4 file:text-sm file:font-medium file:text-foreground hover:file:bg-accent").strip()
            else:
                widget.attrs["class"] = (existing + " " + text_class).strip()

    def clean_resume(self):
        f = self.cleaned_data.get("resume")
        if f:
            if f.size > 5 * 1024 * 1024:
                raise forms.ValidationError("Resume must be under 5 MB.")
            ext = os.path.splitext(f.name)[1].lower()
            if ext not in (".pdf", ".doc", ".docx"):
                raise forms.ValidationError("Only PDF and DOC/DOCX files are allowed.")
        return f
