from __future__ import annotations

from typing import Any

from jobpilot.config_loader import Profile, load_cover_letter_template, load_search
from jobpilot.llm.router import LLMRouter
from jobpilot.rag.store import search_chunks


def generate_cover_letter(
    *,
    profile: Profile,
    job_title: str,
    company: str,
    description: str,
    llm: LLMRouter | None = None,
) -> str:
    search = load_search()
    max_words = int((search.cover_letter or {}).get("max_words", 180))
    if not (search.cover_letter or {}).get("enabled", True):
        return ""

    template = load_cover_letter_template()
    personal = profile.personal
    guidance = (
        template.replace("{{ max_words }}", str(max_words))
        .replace("{{ personal.full_name }}", str(personal.get("full_name", "")))
        .replace("{{ personal.email }}", str(personal.get("email", "")))
        .replace("{{ personal.phone }}", str(personal.get("phone", "")))
        .replace("{{ personal.linkedin_url }}", str(personal.get("linkedin_url", "")))
    )

    resume_bits = search_chunks(f"{job_title} {company} {description[:800]}", k=4)
    context = "\n\n".join(
        (h.chunk.text if hasattr(h, "chunk") else str(h)) for h in resume_bits
    )

    if llm is None:
        from jobpilot.llm.router import get_router

        llm = get_router()

    messages = [
        {
            "role": "system",
            "content": (
                "You write short, honest job cover letters. "
                "Never invent employers, degrees, or metrics."
            ),
        },
        {
            "role": "user",
            "content": (
                f"{guidance}\n\n"
                f"Role: {job_title}\nCompany: {company}\n"
                f"Job description (excerpt):\n{description[:2500]}\n\n"
                f"Resume context:\n{context}\n\n"
                f"Return only the cover letter text, under {max_words} words."
            ),
        },
    ]
    try:
        result = llm.chat(messages, purpose="cover_letter")
        return (result.text or "").strip()
    except Exception:
        name = personal.get("full_name", "Applicant")
        return (
            f"Dear Hiring Team at {company},\n\n"
            f"I am writing to apply for the {job_title} role. "
            f"My background aligns with the position and I would welcome the chance "
            f"to contribute.\n\nSincerely,\n{name}"
        )
