from __future__ import annotations

import logging
from pathlib import Path
from typing import List

from .config import Settings
from .models import BatchEvaluationResponse, JobEvaluation, JobPosting

logger = logging.getLogger(__name__)


def score_jobs_with_gemini(
    jobs: List[JobPosting],
    settings: Settings,
) -> List[JobEvaluation]:
    """Score filtered fresh jobs in small batches via current google-genai Interactions API."""
    if not settings.gemini_api_key:
        logger.info("GEMINI_API_KEY not set; skipping LLM scoring (heuristic pre-score active).")
        return []
    if not jobs:
        return []

    from google import genai  # lazy import so heuristic-only mode works without API calls

    profile_text = Path(settings.profile_path).read_text(encoding="utf-8")
    client = genai.Client(api_key=settings.gemini_api_key)
    all_evals: List[JobEvaluation] = []
    target_jobs = jobs[: settings.max_ai_score_per_run]

    for i in range(0, len(target_jobs), settings.ai_batch_size):
        batch = target_jobs[i : i + settings.ai_batch_size]
        items_txt = []
        for idx, job in enumerate(batch, 1):
            items_txt.append(
                f"### Job {idx}\n"
                f"job_key: {job.job_key}\n"
                f"company: {job.company}\n"
                f"title: {job.title}\n"
                f"location: {job.location} (remote={job.is_remote}, visa_tag={job.visa_sponsorship})\n"
                f"freshness: {job.freshness_tag}\n"
                f"initial_tier: {job.tier}\n"
                f"url: {job.url}\n"
                f"description: {job.description[:1400]}\n"
            )

        prompt = (
            "You are a brutally honest, realistic career scout for a junior AI/ML & Python backend engineer in Turkey.\n"
            "Evaluate each job against the candidate profile below. Do NOT inflate scores: if a job secretly demands "
            "4+ years senior experience or US-only work authorization, score it <= 35 and set junior_friendly=false.\n"
            "Prioritize:\n"
            "1) Katman 1 (Global/EU Remote & Visa): Remote EMEA/Worldwide or visa sponsorship / relocation pathway.\n"
            "2) Katman 2 (TR Remote): Remote anywhere in Turkey.\n"
            "3) Katman 3 (TR Ofis/Hibrit): İzmir, Ankara, İstanbul, Eskişehir, Aydın, Muğla (+ Denizli/Manisa/Antalya).\n"
            "Write match_reason and gap_or_risk in crisp Turkish. Never invent candidate experience.\n\n"
            f"## Candidate Profile\n{profile_text}\n\n"
            "## Jobs to Evaluate\n" + "\n".join(items_txt)
        )

        try:
            interaction = client.interactions.create(
                model=settings.gemini_model,
                input=prompt,
                store=False,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": BatchEvaluationResponse.model_json_schema(),
                },
            )
            parsed = BatchEvaluationResponse.model_validate_json(interaction.output_text)
            all_evals.extend(parsed.evaluations)
            logger.info("Gemini batch %d-%d scored (%d evals)", i + 1, i + len(batch), len(parsed.evaluations))
        except Exception as exc:
            logger.error("Gemini batch %d failed: %s", i + 1, exc)

    return all_evals
