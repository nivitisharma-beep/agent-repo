"""Bulk processing controller.

Runs the LangGraph pipeline over many Excel rows with bounded concurrency, so
a 50-row sheet never fires 50 simultaneous LLM requests. One row failing never
stops the batch, and failed rows can be retried on their own.
"""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Sequence

from app.agents.graph import run_application
from app.config import settings
from app.models.candidate import CandidateProfile
from app.models.schemas import ApplicationResult, JobInput
from app.services import database as db

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, ApplicationResult], None]


@dataclass
class BatchEstimate:
    row_count: int
    llm_calls_min: int
    llm_calls_max: int

    @property
    def summary(self) -> str:
        return (
            f"{self.row_count} applications → roughly "
            f"{self.llm_calls_min}–{self.llm_calls_max} LLM calls"
        )


def estimate_batch(rows: Sequence[JobInput]) -> BatchEstimate:
    """Per row: job analysis + company research + matching + email + critique = 5.
    Plus an optional title-extraction call, plus up to MAX_REVISIONS × 2 more."""
    n = len(rows)
    needs_title = sum(1 for r in rows if not r.job_title.strip())
    base = 5 * n + needs_title
    worst = base + (2 * settings.max_revisions * n)
    return BatchEstimate(row_count=n, llm_calls_min=base, llm_calls_max=worst)


@dataclass
class BatchState:
    batch_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    results: list[ApplicationResult] = field(default_factory=list)

    @property
    def succeeded(self) -> list[ApplicationResult]:
        return [r for r in self.results if r.status in {"Generated", "Needs Review", "Draft Created"}]

    @property
    def failed(self) -> list[ApplicationResult]:
        return [r for r in self.results if r.status == "Failed"]


def process_batch(
    profile: CandidateProfile,
    profile_id: int,
    rows: Sequence[JobInput],
    resume_text: str = "",
    max_workers: Optional[int] = None,
    progress: Optional[ProgressCallback] = None,
    batch_id: Optional[str] = None,
    persist: bool = True,
) -> BatchState:
    """Process rows with bounded concurrency. Always returns one result per row."""
    state = BatchState(batch_id=batch_id or uuid.uuid4().hex[:12])
    total = len(rows)
    if total == 0:
        return state

    workers = max(1, min(max_workers or settings.max_concurrent_applications, 8, total))
    logger.info("Processing %s applications with %s worker(s)", total, workers)

    completed = 0
    ordered: dict[int, ApplicationResult] = {}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures: dict[Future, int] = {
            pool.submit(_run_one, profile, job, resume_text): idx
            for idx, job in enumerate(rows)
        }
        for future in as_completed(futures):
            idx = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # a worker itself blew up
                logger.exception("Worker crashed on row %s", idx)
                result = ApplicationResult(
                    job=rows[idx], status="Failed", error=f"{type(exc).__name__}: {exc}"
                )

            if persist:
                try:
                    result.db_id = db.save_application(profile_id, result, state.batch_id)
                except Exception as exc:
                    logger.error("Could not save application for %s: %s", result.job.company_name, exc)

            ordered[idx] = result
            completed += 1
            if progress:
                try:
                    progress(completed, total, result)
                except Exception:
                    logger.debug("Progress callback raised; ignoring.", exc_info=True)

    state.results = [ordered[i] for i in sorted(ordered)]
    return state


def _run_one(profile: CandidateProfile, job: JobInput, resume_text: str) -> ApplicationResult:
    try:
        return run_application(profile, job, resume_text)
    except Exception as exc:
        logger.exception("Application failed for %s", job.company_name)
        return ApplicationResult(job=job, status="Failed", error=f"{type(exc).__name__}: {exc}")


def retry_failed(
    profile: CandidateProfile,
    profile_id: int,
    previous: BatchState,
    resume_text: str = "",
    max_workers: Optional[int] = None,
    progress: Optional[ProgressCallback] = None,
) -> BatchState:
    """Re-run only the rows that failed, merging results back in order."""
    failed_indices = [i for i, r in enumerate(previous.results) if r.status == "Failed"]
    if not failed_indices:
        return previous

    rows = [previous.results[i].job for i in failed_indices]
    redo = process_batch(
        profile,
        profile_id,
        rows,
        resume_text=resume_text,
        max_workers=max_workers,
        progress=progress,
        batch_id=previous.batch_id,
    )

    merged = list(previous.results)
    for slot, new_result in zip(failed_indices, redo.results):
        merged[slot] = new_result
    previous.results = merged
    return previous
