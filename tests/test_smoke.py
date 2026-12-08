from jobpilot.adapters.registry import get_adapter, list_adapters
from jobpilot.config_loader import load_answers, load_profile, load_search
from jobpilot.db import init_db
from jobpilot.engine.page_state import PageState


def test_config_loads():
    profile = load_profile()
    assert profile.personal.get("full_name")
    assert load_answers().answers
    assert load_search().keywords


def test_adapters_registered():
    adapters = list_adapters()
    assert len(adapters) >= 10
    assert get_adapter("https://boards.greenhouse.io/x/jobs/1").name == "greenhouse"
    assert get_adapter("https://jobs.lever.co/x/abc").name == "lever"
    assert get_adapter("https://www.linkedin.com/jobs/view/123").name == "linkedin"
    assert get_adapter("https://www.naukri.com/job-listings-x").name == "naukri"
    assert get_adapter("https://example.com/careers/job").name == "generic"


def test_db_init():
    init_db()


def test_page_states_exist():
    assert PageState.form_step.value == "form_step"
    assert PageState.captcha.value == "captcha"
