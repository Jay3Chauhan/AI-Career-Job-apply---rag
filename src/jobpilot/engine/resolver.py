from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from jobpilot.browser.dom_extract import FormField
from jobpilot.browser.widgets import choose_option
from jobpilot.config_loader import Profile, render_answer_template
from jobpilot.geo import is_india, location_fit
from jobpilot.llm.router import LLMRouter
from jobpilot.rag.store import AnswerBank, search_chunks
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

SKIP = "__skip__"


def normalize_label(label: str) -> str:
    text = (label or "").lower()
    text = re.sub(r"[\*✱]|\(required\)|\(optional\)", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" :?.-")
    return text


def _words(text: str) -> int:
    return len(text.split())


_LIVES_IN_RE = re.compile(
    r"^(are|do) you (currently |presently )?(living|live|based|located|residing|reside|staying|stay) in (?P<place>[a-z ,/]+?)( currently| right now| at present)?$",
    re.I,
)


def _yn(flag: Any) -> str:
    if isinstance(flag, str):
        return "Yes" if flag.strip().lower() in ("yes", "true", "1", "y") else "No"
    return "Yes" if flag else "No"


class Facts:
    """Answer helpers derived from profile.yaml + the job being applied to."""

    def __init__(self, profile: Profile, job: dict[str, Any]) -> None:
        self.p = profile.personal or {}
        self.c = profile.compensation or {}
        self.e = profile.experience or {}
        self.ed = profile.education or {}
        self.wa = profile.work_authorization or {}
        self.pref = profile.preferences or {}
        self.div = profile.diversity or {}
        self.scr = profile.screening or {}
        self.job = job
        self.job_location = str(job.get("location") or "")

    def s(self, d: dict[str, Any], key: str) -> str:
        v = d.get(key, "")
        return "" if v is None else str(v)

    def screening(self, key: str) -> str:
        """Declared yes/no answer from profile.screening; '' (→ review) when not declared."""
        if key not in self.scr or self.scr[key] is None or self.scr[key] == "":
            return ""
        return _yn(self.scr[key])

    def previous_employee(self) -> str:
        company = normalize_label(str(self.job.get("company") or ""))
        past = self.scr.get("previously_employed_at")
        if past is None:
            return ""
        past_norm = [normalize_label(str(c)) for c in past or []]
        if company and any(company in c or c in company for c in past_norm if c):
            return "Yes"
        return "No"

    def lives_in(self, field: FormField) -> str:
        """'Are you currently living in Hyderabad?' → Yes/No from profile city/state/country."""
        m = _LIVES_IN_RE.search(normalize_label(field.label))
        if not m:
            return ""
        place = m.group("place").strip()
        aliases = {"bangalore": "bengaluru", "gurgaon": "gurugram", "bombay": "mumbai", "calcutta": "kolkata", "madras": "chennai"}
        mine = {normalize_label(self.s(self.p, k)) for k in ("city", "state", "country")} - {""}
        mine |= {aliases.get(x, x) for x in mine}
        words = {aliases.get(w, w) for w in re.split(r"\s*(?:,|/|\bor\b|\band\b)\s*", place) if w}
        return "Yes" if words & mine or place in mine else "No"

    def location_text(self, field: FormField) -> str:
        city = self.s(self.p, "city")
        if field.field_type in ("combobox", "select", "radio") or re.search(r"\bcity\b", normalize_label(field.label)):
            return city
        parts = [city, self.s(self.p, "state"), self.s(self.p, "country")]
        return ", ".join(x for x in parts if x)

    def phone(self, field: FormField) -> str:
        phone = re.sub(r"[^\d+]", "", self.s(self.p, "phone"))
        code = self.s(self.p, "phone_country_code") or "+91"
        label = normalize_label(field.label)
        if phone.startswith("+"):
            return phone
        if "country code" in label or "include country" in label or "international" in label:
            return f"{code}{phone}"
        return phone

    def money(self, field: FormField, lpa_key: str) -> str:
        lpa = self.c.get(lpa_key)
        if lpa in (None, ""):
            return ""
        label = normalize_label(field.label)
        lpa_f = float(lpa)
        lpa_s = f"{lpa_f:g}"
        if field.field_type == "number":
            if any(k in label for k in ("lpa", "lakh", "lac")):
                return lpa_s
            return str(int(lpa_f * 100_000))
        if any(k in label for k in ("lpa", "lakh", "lac")):
            return lpa_s
        cur = self.s(self.c, "currency") or "INR"
        return f"{lpa_s} LPA ({cur} {int(lpa_f * 100_000):,})"

    def notice(self, field: FormField) -> str:
        days = self.s(self.c, "notice_period_days") or "30"
        if field.field_type == "number":
            return days
        if field.options:
            return choose_option(f"{days} days", field.options) or f"{days} days"
        return f"{days} days"

    def experience_months(self, field: FormField) -> str:
        years = self.s(self.e, "total_years")
        try:
            return str(round(float(years) * 12))
        except ValueError:
            return ""

    def degree_completed(self, level: str) -> str:
        highest = self.s(self.ed, "highest_degree").lower()
        if level == "post":
            return _yn(bool(re.search(r"master|m\.?tech|m\.?e\b|mba|m\.?sc|mca|ph\.?d|post ?grad", highest)))
        year = self.s(self.ed, "graduation_year")
        if not highest or not year.isdigit():
            return ""
        return _yn(int(year) <= date.today().year)

    def graduation_month(self, field: FormField) -> str:
        year, month = self.s(self.ed, "graduation_year"), self.s(self.ed, "graduation_month")
        if not (year.isdigit() and month.isdigit()):
            return ""
        if field.field_type == "month":
            return f"{year}-{int(month):02d}"
        if field.field_type == "date":
            return f"{year}-{int(month):02d}-01"
        return f"{int(month):02d}/{year}"

    def start_date(self, field: FormField) -> str:
        if field.field_type == "month":
            # month inputs only appear in employment-history blocks
            m = re.match(r"(\d{4})-(\d{1,2})", self.s(self.e, "current_start"))
            return f"{m.group(1)}-{int(m.group(2)):02d}" if m else ""
        days = int(self.c.get("notice_period_days") or 30)
        when = date.today() + timedelta(days=days)
        if field.field_type == "date":
            return when.isoformat()
        return f"Within {days} days of offer ({when.strftime('%d %b %Y')})"

    def job_start(self, part: str) -> str:
        """Month name or year the candidate joined the current employer (profile experience.current_start)."""
        m = re.match(r"(\d{4})-(\d{1,2})", self.s(self.e, "current_start"))
        if not m:
            return ""
        if part == "year":
            return m.group(1)
        return date(2000, int(m.group(2)), 1).strftime("%B")

    def history_date_part(self, field: FormField) -> str:
        """Workday "From (month)" / "To (year)" boxes inside a work-experience or education block."""
        m = re.match(r"^(from|start(?: date)?|to|end(?: date)?) \((month|year)\)$", normalize_label(field.label), re.I)
        if not m:
            return ""
        start, part = m.group(1).startswith(("from", "start")), m.group(2).lower()
        where = f"{field.selector} {field.name}".lower()
        if "education" in where:
            if start:
                year = self.s(self.ed, "start_year")
            else:
                year = str(self.ed.get("graduation_year") or "")
            return year if part == "year" else ""
        if not start:
            # only the current job is entered; "I currently work here" removes the end date
            return SKIP if self.s(self.e, "current_start") else ""
        js = re.match(r"(\d{4})-(\d{1,2})", self.s(self.e, "current_start"))
        if not js:
            return ""
        return js.group(1) if part == "year" else f"{int(js.group(2)):02d}"

    def today_part(self, field: FormField) -> str:
        """Workday splits dates into month / day / year boxes ("Date (month)")."""
        part = re.search(r"\((month|day|year)\)$", field.label or "", re.I)
        today = date.today()
        if not part:
            return ""
        return {"month": f"{today.month:02d}", "day": f"{today.day:02d}", "year": str(today.year)}[part.group(1).lower()]

    def today(self, field: FormField) -> str:
        today = date.today()
        if field.field_type == "date":
            return today.isoformat()
        ph = (field.placeholder or "").upper()
        if ph.startswith("MM"):
            return today.strftime("%m/%d/%Y")
        if ph.startswith("DD"):
            return today.strftime("%d/%m/%Y")
        if ph.startswith("YYYY"):
            return today.isoformat()
        return today.strftime("%m/%d/%Y")

    def experience_years(self, field: FormField) -> str:
        label = normalize_label(field.label)
        skills = self.e.get("skills") or {}
        for skill, years in skills.items():
            if re.search(rf"\b{re.escape(str(skill).lower())}\b", label):
                return str(years)
        if re.search(r"\b(with|in|using|of)\b\s+\w+", label.split("experience", 1)[-1]) and not re.search(
            r"(total|overall|professional|relevant|work|industry) experience", label
        ):
            return ""  # experience with a specific tool not in profile → LLM/review
        key = "relevant_years" if "relevant" in label else "total_years"
        return self.s(self.e, key)

    def work_auth(self, field: FormField) -> str:
        label = normalize_label(field.label)
        if re.search(r"\b(us|usa|u\.s\.|united states|america)\b", label):
            return _yn(self.wa.get("authorized_to_work_in_us"))
        if "india" in label:
            return _yn(self.wa.get("authorized_to_work_in_india", True))
        if re.search(r"\b(uk|united kingdom|canada|germany|europe|eu|australia|singapore)\b", label):
            return "No"
        fit = location_fit(self.job_location)
        if fit >= 0.7 or not self.job_location:
            return _yn(self.wa.get("authorized_to_work_in_india", True))
        return ""  # job abroad: let a human confirm

    def sponsorship(self, field: FormField) -> str:
        label = normalize_label(field.label)
        if "india" in label or is_india(self.job_location) or (not self.job_location):
            return _yn(self.wa.get("needs_visa_sponsorship"))
        if re.search(r"\b(us|usa|united states|uk|canada|europe)\b", label) or location_fit(self.job_location) == 0.0:
            return ""  # would need sponsorship abroad — confirm manually
        return _yn(self.wa.get("needs_visa_sponsorship"))

    def heard_about(self, field: FormField) -> str:
        if field.options:
            for cand in ("Company Website", "Careers Page", "Company Careers Page", "Job Board", "LinkedIn", "Online", "Other"):
                pick = choose_option(cand, field.options)
                if pick:
                    return pick
        return "Company careers page"

    def diversity(self, key: str, field: FormField) -> str:
        val = self.s(self.div if key != "gender" else self.p, key)
        if field.options:
            pick = choose_option(val, field.options) if val else None
            if pick:
                return pick
            for opt in field.options:
                if re.search(r"decline|prefer not|don.t wish|do not wish|not to (say|disclose|answer)", opt, re.I):
                    return opt
            return ""
        return val


Rule = tuple[re.Pattern[str], Callable[[Facts, FormField], str], int, str]


def _r(pattern: str, fn: Callable[[Facts, FormField], str], max_words: int = 10, name: str = "") -> Rule:
    return (re.compile(pattern, re.I), fn, max_words, name or pattern[:30])


# Ordered: the first matching rule wins. max_words keeps long questions away from
# short identity rules (e.g. "...work from our Bengaluru office location?").
RULES: list[Rule] = [
    _r(r"^(legal |preferred )?first name|^given name|^forename|^first$", lambda f, x: f.s(f.p, "first_name"), 6, "first_name"),
    _r(r"^preferred (first )?name", lambda f, x: f.s(f.p, "first_name"), 6, "preferred_name"),
    _r(r"^(legal )?last name|^surname|^family name|^last$", lambda f, x: f.s(f.p, "last_name"), 6, "last_name"),
    _r(r"^middle name", lambda f, x: SKIP, 4, "middle_name"),
    _r(r"^(your |full |legal |candidate |applicant )?(full )?name$|^full legal name", lambda f, x: f.s(f.p, "full_name"), 5, "full_name"),
    _r(
        r"^(your |electronic |e-?)?signature$|^sign (here|your name)|typ(e|ing) (in )?your (full |legal )?name",
        lambda f, x: f.s(f.p, "full_name") if x.field_type in ("text", "input", "") else "",
        30,
        "signature",
    ),
    _r(r"^((today'?s )?date|signature date|date signed|date of signature) \((month|day|year)\)$", lambda f, x: f.today_part(x), 6, "today_part"),
    _r(r"^(from|start( date)?|to|end( date)?) \((month|year)\)$", lambda f, x: f.history_date_part(x), 6, "history_date"),
    _r(r"^(today'?s )?date$|^signature date$|^date signed$|^date of signature$", lambda f, x: f.today(x), 4, "today"),
    _r(r"e-?mail", lambda f, x: f.s(f.p, "email"), 8, "email"),
    _r(r"(country|dial|phone) code", lambda f, x: (choose_option("India (+91)", x.options) or choose_option("+91", x.options) or choose_option("India", x.options) or "+91") if x.options else (f.s(f.p, "phone_country_code") or "+91"), 6, "phone_code"),
    _r(r"^(phone|mobile|cell|contact)( number| no\.?)?$|phone number|mobile number|contact number|telephone|whatsapp", lambda f, x: f.phone(x), 10, "phone"),
    _r(r"^phone (device )?type|^device type|^type of phone", lambda f, x: choose_option("Mobile", x.options) or choose_option("Cell", x.options) or "Mobile", 5, "phone_type"),
    _r(r"linked ?in", lambda f, x: f.s(f.p, "linkedin_url"), 10, "linkedin"),
    _r(r"git ?hub", lambda f, x: f.s(f.p, "github_url"), 10, "github"),
    _r(r"portfolio|personal (web)?site|^website|website url|blog|other (website|url|link)", lambda f, x: f.s(f.p, "portfolio_url") or f.s(f.p, "website"), 10, "website"),
    _r(r"twitter|^x (url|profile)|dribbble|behance|stack ?overflow", lambda f, x: SKIP, 6, "social_skip"),
    _r(_LIVES_IN_RE.pattern, lambda f, x: f.lives_in(x) if x.options or x.field_type in ("radio", "select", "combobox", "checkbox") else "", 14, "lives_in"),
    _r(r"^(current |present )?(city|location)( \(city\))?$|^location|where are you (currently )?(based|located)|current (city|location)|city of residence", lambda f, x: f.location_text(x), 9, "location"),
    _r(
        r"^country|country of residence|which country (do you|are you)|country (do|are) you (currently )?(live|based|reside|located)|current country",
        lambda f, x: f.s(f.p, "country"),
        10,
        "country",
    ),
    _r(r"^(state|province|region)( / province)?$", lambda f, x: f.s(f.p, "state"), 4, "state"),
    _r(r"postal|zip|pin ?code", lambda f, x: f.s(f.p, "postal_code"), 5, "postal"),
    _r(r"^(street |home |mailing |current )?address( line 1)?$", lambda f, x: f.s(f.p, "address_line1"), 5, "address"),
    _r(r"date of birth|^dob$|birth ?date", lambda f, x: f.s(f.p, "date_of_birth"), 5, "dob"),
    _r(r"pronoun", lambda f, x: f.s(f.p, "pronouns"), 6, "pronouns"),
    _r(r"^gender|gender identity|^sex$", lambda f, x: f.diversity("gender", x), 8, "gender"),
    _r(r"race|ethnic", lambda f, x: f.diversity("race_ethnicity", x), 12, "race"),
    _r(r"veteran", lambda f, x: f.diversity("veteran_status", x), 14, "veteran"),
    _r(r"disabilit", lambda f, x: f.diversity("disability_status", x), 14, "disability"),
    _r(r"lgbt|sexual orientation", lambda f, x: f.diversity("lgbtq", x), 12, "lgbtq"),
    _r(
        r"^current role$|^(i )?currently work here$|^current(ly)? (job|position|employer)$",
        lambda f, x: "Yes" if x.field_type in ("checkbox", "checkbox_group", "radio", "select", "combobox") else f.s(f.e, "current_title"),
        5,
        "current_role",
    ),
    _r(r"(current|present|most recent|latest) (company|employer|organi[sz]ation)|^company( name)?$|^employer", lambda f, x: f.s(f.e, "current_company"), 8, "company"),
    _r(r"(current|present|most recent|latest) (job )?(title|role|designation|position)|^(job )?title$|^designation$", lambda f, x: f.s(f.e, "current_title"), 8, "title"),
    _r(r"experience in months|months of (total |overall |work |professional )?experience", lambda f, x: f.experience_months(x), 16, "experience_months"),
    _r(r"years of (total |overall |professional |relevant |work |industry )?experience|total (years of )?experience|experience \(in years\)|how many years", lambda f, x: f.experience_years(x), 16, "experience"),
    _r(r"completed (your )?(post ?graduate|post-graduate|master'?s?) (degree|education)", lambda f, x: f.degree_completed("post"), 14, "pg_completed"),
    _r(r"completed (your )?(graduate|graduation|bachelor'?s?|under ?graduate) (degree|education)", lambda f, x: f.degree_completed("grad"), 14, "grad_completed"),
    # Employment-history blocks (Greenhouse "Company name / Title / Start date month…"): current job only.
    _r(r"^start date month$|^(employment )?start month$|^from month$", lambda f, x: f.job_start("month"), 4, "job_start_month"),
    _r(r"^start date year$|^(employment )?start year$|^from year$", lambda f, x: f.job_start("year"), 4, "job_start_year"),
    _r(r"^end date (month|year)$|^end (month|year)$|^to (month|year)$", lambda f, x: SKIP, 4, "job_end"),
    _r(r"notice period|how soon can you join|joining time", lambda f, x: f.notice(x), 12, "notice"),
    _r(r"(current|present|existing) (ctc|salary|compensation|package|annual)", lambda f, x: f.money(x, "current_ctc_lpa"), 14, "current_ctc"),
    _r(
        r"expected (ctc|salary|compensation|package)|salary expectation|desired (salary|compensation)|compensation expectation"
        r"|(minimum|min\.?) (annual |yearly |base )?(salary|ctc|compensation|pay)|salary requirement|(salary|ctc|compensation) (are you|do you) (looking for|expect)",
        lambda f, x: f.money(x, "expected_ctc_lpa"),
        16,
        "expected_ctc",
    ),
    _r(r"(earliest )?start date|available to start|when can you (start|join)|date of joining|availability", lambda f, x: f.start_date(x), 12, "start_date"),
    _r(r"(city|location|state) (is )?(of )?your (college|university|school|institute)|(college|university) (city|location)", lambda f, x: f.s(f.ed, "city"), 12, "edu_city"),
    _r(r"(month (and|&) year|date|month) of (completion|graduation|passing)|completion (date|month)", lambda f, x: f.graduation_month(x), 8, "grad_month"),
    _r(
        r"university|college|school|institution",
        lambda f, x: (f.s(f.ed, "college_name") if "college" in normalize_label(x.label) else "") or f.s(f.ed, "university"),
        8,
        "university",
    ),
    _r(r"^(highest )?(degree|qualification|education( level)?)$|highest (level of )?education", lambda f, x: f.s(f.ed, "highest_degree"), 8, "degree"),
    _r(r"field of study|discipline|major|specialization|branch", lambda f, x: f.s(f.ed, "field_of_study"), 8, "field_of_study"),
    _r(r"graduation (year|date)|year of (graduation|passing)|passing year", lambda f, x: f.s(f.ed, "graduation_year"), 8, "grad_year"),
    _r(r"\b(c?gpa|grade point|percentage)\b", lambda f, x: f.s(f.ed, "gpa"), 8, "gpa"),
    _r(r"how did you (hear|find|learn|come across)|^source$|where did you (hear|find)", lambda f, x: f.heard_about(x), 14, "source"),
    _r(r"(legally )?(authori[sz]ed|eligible|permitted|able) to work|work[- ]?(authori[sz]ation|permit|visa)|right to work", lambda f, x: f.work_auth(x), 30, "work_auth"),
    _r(r"passport|overseas citizenship|\boci\b", lambda f, x: f.screening("has_passport" if "passport" in normalize_label(x.label) else "has_oci"), 20, "passport"),
    _r(r"sponsor", lambda f, x: f.sponsorship(x), 30, "sponsorship"),
    _r(r"relocat", lambda f, x: _yn(f.pref.get("willing_to_relocate", True)), 25, "relocate"),
    _r(r"hybrid|on-?site|in[- ]office|work from (the )?office|office \d", lambda f, x: _yn(f.pref.get("hybrid_ok", True) or f.pref.get("onsite_ok", True)), 25, "work_mode"),
    _r(r"work remotely|remote work|fully remote", lambda f, x: _yn(f.pref.get("remote_ok", True)), 20, "remote"),
    _r(r"(over|at least|older than) (the age of )?18|18 years|legal age", lambda f, x: "Yes", 20, "age18"),
    # Polarity differs per employer ("are you a citizen of…" / "are you a US person…"): always asked, then
    # remembered in the answer bank once you answer it in the review queue.
    _r(r"export control|embargoed|sanctioned countr|\bitar\b|deemed export", lambda f, x: "", 200, "export_control"),
    # Ahead of "previously employed" ("have you been employed by the federal … government") and of
    # "conflict of interest" (HP prefixes these with "Conflict of Interest Question 2:").
    _r(
        r"government (official|employee|entity|agency|body|organi[sz]ation|department|office)|public (official|servant|sector employee|body|institution)"
        r"|politically exposed|state[- ]owned|(employee|official|officer) of (a|any) (government|state|public)"
        r"|(relationships?|dealings?) with government officials|(serv(ed|ing)|employed|work(ed|ing)?) (in|for|by) (a |any |the )?(federal |state |local |central )?(government|public)"
        r"|(federal|state|local|central) (or (any )?(state|local) )*(or (local )?)?government",
        lambda f, x: f.screening("government_official"),
        120,
        "gov_official",
    ),
    # Contract influence / outside interests are their own declared fact, not "relatives at the company".
    _r(
        r"(commercial|government) contracts?|authority to (influence|sign|negotiate)"
        r"|(in|as part of) your current (role|job|position).{0,80}\b(engage|interact|deal|negotiate|do business)"
        r"|business (relationship|dealings?) with|do business with|conflicts? of interest",
        lambda f, x: f.screening("conflict_of_interest"),
        120,
        "conflict_of_interest",
    ),
    _r(
        r"(previously|ever) (been )?(worked|employed|consulted)|former employee|worked (here|for us|at \w+ before)"
        r"|been employed by|employed (by|with|at) .{0,80}(in the past|before|previously)|(worked|consulted) (at|for) .{0,60}(before|in the past|previously)"
        r"|current(ly)? employ(ed|ee) (of|at|by) (this company|us)",
        lambda f, x: f.previous_employee(),
        40,
        "previous_employee",
    ),
    _r(r"relatives?|family members?|personal relationships?|related to (anyone|someone|any )", lambda f, x: f.screening("relatives_at_company"), 160, "relatives"),
    _r(r"outside (business|employment|activit)|side business|moonlight|advisory,? (or )?board|board (role|member|seat)", lambda f, x: f.screening("outside_business_activities"), 60, "outside_business"),
    _r(r"non-?compete|employment agreements?|post-employment restrictions?|restrictive covenants?|non-?solicit", lambda f, x: f.screening("non_compete_or_restrictions"), 50, "non_compete"),
    _r(r"background (check|verification|screening)", lambda f, x: f.screening("background_check_ok"), 30, "background_check"),
    _r(
        r"were you referred|referred (to this position |to this role )?by|employee referral|did (someone|anyone) refer",
        lambda f, x: f.screening("was_referred") if x.field_type in ("radio", "select", "combobox", "checkbox") else (SKIP if f.screening("was_referred") == "No" else ""),
        60,
        "referral",
    ),
    _r(r"(privacy|consent|acknowledg|i agree|agree to|terms|certify|attest|confirm (that|the)|accurate and complete|true and complete)", lambda f, x: "Yes" if x.field_type in ("checkbox", "checkbox_group", "radio", "select", "combobox") else SKIP, 80, "consent"),
]


# Facts only the candidate knows: when the profile doesn't declare them, ask (never let the LLM guess).
_PERSONAL_FACT_RULES = frozenset(
    {"work_auth", "sponsorship", "passport", "relatives", "outside_business", "non_compete",
     "background_check", "gov_official", "previous_employee", "lives_in", "edu_city", "grad_month",
     "conflict_of_interest", "export_control", "history_date"}
)


def _apply_rule(field: FormField, facts: Facts) -> tuple[str, str] | None:
    label = normalize_label(field.label or field.name)
    if not label:
        return None
    for pattern, fn, max_words, name in RULES:
        if _words(label) > max_words or not pattern.search(label):
            continue
        value = fn(facts, field)
        part = _DATE_PART_LABEL_RE.search(label)
        if part and value and value != SKIP and name not in ("today_part", "history_date"):
            value = _date_part(value, part.group(1))
        return name, value
    return None


_DATE_PART_LABEL_RE = re.compile(r"\((month|day|year)\)$", re.I)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _date_part(value: str, part: str) -> str:
    """One box of a split date ("When can you start? (day)") from a rule's full date; '' when there is no date."""
    m = re.search(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", value)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
    else:
        m = re.search(r"(\d{1,2}) ([a-z]{3})[a-z]* (\d{4})", value, re.I) or re.search(r"([a-z]{3})[a-z]* (\d{1,2}),? (\d{4})", value, re.I)
        if not m:
            return ""
        a, b, y = m.group(1), m.group(2), int(m.group(3))
        day, mon = (a, b) if a.isdigit() else (b, a)
        if mon.lower()[:3] not in _MONTHS:
            return ""
        mo, d = _MONTHS[mon.lower()[:3]], int(day)
    return {"month": f"{mo:02d}", "day": f"{d:02d}", "year": str(y)}[part.lower()]


_EDU_LABEL_RE = re.compile(r"school|university|college|institution|discipline|major|field of study", re.I)


def _fit_to_field(value: str, field: FormField) -> str | None:
    """Validate/normalise an answer against the field's options. None = unusable."""
    if value == SKIP:
        return SKIP
    value = (value or "").strip()
    if not value:
        return None
    if field.field_type in ("select", "radio", "combobox") and field.options:
        picked = choose_option(value, field.options)
        if picked is None and field.field_type == "combobox" and len(field.options) >= 300:
            return value  # huge/searchable list (schools, cities): let typing search it
        if picked is None and field.field_type == "combobox" and _EDU_LABEL_RE.search(field.label or ""):
            return next((o for o in field.options if re.match(r"^(\d+\s*-\s*)?other\b", o, re.I)), None)
        return picked
    if field.field_type == "checkbox_group" and field.options:
        picks = [choose_option(v, field.options) for v in re.split(r"[,;\n]", value)]
        picks = [p for p in picks if p]
        return ", ".join(picks) if picks else None
    if field.field_type == "number":
        m = re.search(r"-?\d+(\.\d+)?", value.replace(",", ""))
        return m.group(0) if m else None
    return value


def _is_cover_letter(field: FormField) -> bool:
    label = normalize_label(field.label or field.name)
    return "cover letter" in label or "covering letter" in label or "motivation letter" in label


def resolve_fields(
    fields: list[FormField],
    profile: Profile,
    answer_bank: AnswerBank,
    job_context: dict[str, Any],
    llm: LLMRouter | None = None,
    confidence_threshold: float | None = None,
) -> dict[str, Any]:
    """Resolve values: deterministic profile rules → answer bank → one batched LLM call.

    Returns {"filled": {selector: meta}, "review": [items], "skipped": [labels]}.
    Optional fields we cannot answer are left blank instead of creating review noise.
    """
    settings = get_settings()
    threshold = confidence_threshold if confidence_threshold is not None else settings.llm_confidence_threshold
    facts = Facts(profile, job_context)
    filled: dict[str, dict[str, Any]] = {}
    review: list[dict[str, Any]] = []
    skipped: list[str] = []
    unresolved: list[FormField] = []

    for field in fields:
        if field.field_type == "file":
            continue
        label = field.label or field.name
        if field.current_value and not field.validation_error:
            prefilled = _check_prefilled(field, facts, profile, answer_bank)
            if prefilled == "review":
                # the site will not stop us (the field has a value), so the apply loop must hold the final Submit
                review.append({"field": field, "label": label, "suggested": field.current_value, "confidence": 0.0, "reason": "low_confidence", "prefilled": True})
            elif prefilled:
                filled[field.selector] = {"value": prefilled, "source": "profile:prefill_fix", "confidence": 0.97, "field": field}
            continue

        if _is_cover_letter(field) and field.field_type in ("textarea", "text"):
            filled[field.selector] = {"value": "__cover_letter__", "source": "cover_letter", "confidence": 0.9, "field": field}
            continue

        ask_human = False
        ruled = _apply_rule(field, facts)
        if ruled is not None:
            name, raw = ruled
            fitted = _fit_to_field(raw, field)
            if fitted == SKIP:
                skipped.append(label)
                continue
            if fitted:
                filled[field.selector] = {"value": fitted, "source": f"profile:{name}", "confidence": 0.97, "field": field}
                continue
            ask_human = raw == "" and name in _PERSONAL_FACT_RULES

        hit = answer_bank.find_best(label, threshold=0.82) if _words(normalize_label(label)) >= 2 else None
        if hit:
            answer = render_answer_template(hit.entry.answer, profile)
            fitted = _fit_to_field(answer, field)
            if fitted and fitted != SKIP:
                filled[field.selector] = {"value": fitted, "source": "answer_bank", "confidence": round(hit.score, 3), "field": field}
                continue
        if ask_human:
            if field.required:
                review.append({"field": field, "label": label, "suggested": "", "confidence": 0.0, "reason": "low_confidence"})
            else:
                skipped.append(label)
            continue

        is_question = "?" in label or field.field_type in ("radio", "select", "combobox", "textarea")
        if field.required or (is_question and field.field_type != "checkbox"):
            unresolved.append(field)
        else:
            skipped.append(label)

    if unresolved and llm is not None:
        _llm_batch(unresolved, facts, profile, job_context, llm, threshold, filled, review)
    else:
        for field in unresolved:
            if field.required:
                review.append({"field": field, "label": field.label or field.name, "suggested": "", "confidence": 0.0, "reason": "unresolved"})

    return {"filled": filled, "review": review, "skipped": skipped}


def _check_prefilled(field: FormField, facts: Facts, profile: Profile, answer_bank: AnswerBank) -> str:
    """Saved drafts (Workday keeps every Save and Continue) can hold answers from an older run.

    Returns "review" when a required personal fact is pre-answered but the profile/answer bank does not
    back it, a corrected value for a bare-number salary ("10" reads as ₹10), else "" (keep as is).
    """
    ruled = _apply_rule(field, facts)
    if ruled is None:
        return ""
    name, raw = ruled
    if name in _PERSONAL_FACT_RULES and raw == "" and field.required:
        label = field.label or field.name
        hit = answer_bank.find_best(label, threshold=0.82) if _words(normalize_label(label)) >= 2 else None
        if hit is None:
            return "review"
        fitted = _fit_to_field(render_answer_template(hit.entry.answer, profile), field)
        if fitted and fitted != SKIP and normalize_label(fitted) != normalize_label(field.current_value):
            return fitted
        return ""
    if name in ("expected_ctc", "current_ctc") and re.fullmatch(r"\s*\d+(\.\d+)?\s*", field.current_value or ""):
        fitted = _fit_to_field(raw, field)
        if fitted and fitted != SKIP and not re.fullmatch(r"\s*\d+(\.\d+)?\s*", fitted):
            return fitted
    return ""


def _profile_brief(profile: Profile) -> str:
    flat = profile.flat_map()
    keep = {k: v for k, v in flat.items() if v and "." in k and len(str(v)) < 300 and not k.startswith("files.")}
    return "\n".join(f"{k}: {v}" for k, v in keep.items())


def _llm_batch(
    unresolved: list[FormField],
    facts: Facts,
    profile: Profile,
    job: dict[str, Any],
    llm: LLMRouter,
    threshold: float,
    filled: dict[str, dict[str, Any]],
    review: list[dict[str, Any]],
) -> None:
    from jobpilot.llm.router import chat_json

    payload = []
    for i, f in enumerate(unresolved):
        item: dict[str, Any] = {"id": i, "question": (f.label or f.name)[:300], "type": f.field_type, "required": f.required}
        if f.options:
            item["options"] = f.options[:40]
            if len(f.options) > 40:
                item["options_note"] = f"{len(f.options)} options (list truncated); answer with the plain value, e.g. a country name"
        payload.append(item)

    title, company = str(job.get("title", "")), str(job.get("company", ""))
    try:
        chunks = search_chunks(f"{title} {company} {str(job.get('description', ''))[:600]}", k=4)
        rag_text = "\n---\n".join(c.chunk.text[:700] for c in chunks)
    except Exception:
        rag_text = ""

    system = (
        "You answer job application form questions for the candidate described below.\n"
        "Rules:\n"
        "- Use ONLY facts from the profile and resume. Never invent employers, degrees, skills, "
        "certifications, or numbers.\n"
        "- For questions with options, the value MUST be copied exactly from the options list.\n"
        "- Yes/No questions: answer Yes or No truthfully based on the profile.\n"
        "- Skill-years questions: use the profile skills; if a skill is not in the profile or "
        "resume, answer 0 (or the closest honest option).\n"
        "- Open questions (motivation, about you): write 2-4 concise, specific sentences grounded "
        "in the resume and the job.\n"
        "- If the honest answer is unknown, return an empty value with confidence 0.\n"
        "- confidence: 0.9+ when the fact is explicit in the profile/resume, 0.6-0.8 when "
        "reasonably inferred, below 0.5 when guessing."
    )
    user = (
        f"Job: {title} at {company} (location: {job.get('location', '') or 'n/a'})\n\n"
        f"Candidate profile:\n{_profile_brief(profile)}\n\n"
        f"Resume excerpts:\n{rag_text}\n\n"
        f"Questions (JSON):\n{payload}"
    )
    try:
        parsed = chat_json(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            schema_hint='{"answers": [{"id": 0, "value": "text", "confidence": 0.0}]}',
            purpose="field_resolve",
            router=llm,
        )
    except Exception as exc:
        logger.warning("LLM field resolution failed: %s", exc)
        for f in unresolved:
            if f.required:
                review.append({"field": f, "label": f.label or f.name, "suggested": "", "confidence": 0.0, "reason": "unresolved"})
        return

    answered: set[int] = set()
    for item in parsed.get("answers") or []:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        if not 0 <= idx < len(unresolved):
            continue
        field = unresolved[idx]
        raw = str(item.get("value", "") or "").strip()
        try:
            conf = float(item.get("confidence", 0.5) or 0)
        except (TypeError, ValueError):
            conf = 0.5
        fitted = _fit_to_field(raw, field)
        answered.add(idx)
        if not fitted or fitted == SKIP:
            if field.required:
                review.append({"field": field, "label": field.label or field.name, "suggested": raw, "confidence": conf, "reason": "unresolved"})
            continue
        filled[field.selector] = {"value": fitted, "source": "llm", "confidence": conf, "field": field}
        if conf < threshold and field.required:
            review.append({"field": field, "label": field.label or field.name, "suggested": fitted, "confidence": conf, "reason": "low_confidence"})
    for idx, field in enumerate(unresolved):
        if idx not in answered and field.required:
            review.append({"field": field, "label": field.label or field.name, "suggested": "", "confidence": 0.0, "reason": "unresolved"})
