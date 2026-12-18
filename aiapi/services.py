"""Document retrieval, timeout/retry orchestration, safe storage and report jobs."""
import hashlib
import json
import logging
import os
import pathlib
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import BoundedSemaphore

import httpx
from sqlalchemy.exc import IntegrityError

from .config import Settings
from .errors import AppError
from .providers import Provider
from .repo import Repo
from .retrieval import Passage, load_passages, search

log = logging.getLogger("api")
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="provider")
_slots = BoundedSemaphore(4)  # Prevent an unbounded queue when the provider hangs.


def find_passages(settings: Settings, question: str, top_k: int, repo: Repo | None = None) -> list[Passage]:
    """Retrieve built-in docs and committed uploads with human-readable source names."""
    passages = load_passages(settings.docs_dir)
    if repo is not None:
        names = {d.stored_name: d.original_name for d in repo.list_documents()}
        for passage in load_passages(settings.upload_dir):
            if passage.source in names:
                passages.append(Passage(names[passage.source], passage.text))
    else:
        passages.extend(load_passages(settings.upload_dir))
    return search(question, passages, top_k)


def call_provider(settings: Settings, provider: Provider, question: str, passages: list[Passage]) -> str:
    """Apply a deadline to every attempt, retry timeouts, and sanitize all failures."""
    for attempt in range(1, settings.provider_retries + 1):
        if not _slots.acquire(blocking=False):
            raise AppError("PROVIDER_BUSY", "The model provider is busy; try again later", 503)
        try:
            future = _pool.submit(provider.complete, question, passages)
        except Exception:
            _slots.release()
            raise AppError("PROVIDER_ERROR", "The model provider failed", 502) from None
        future.add_done_callback(lambda _: _slots.release())
        try:
            answer = future.result(timeout=settings.provider_timeout_seconds)
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("Invalid provider response")
            return answer
        except (FutureTimeout, httpx.TimeoutException):
            future.cancel()  # Running Python threads cannot be forcibly cancelled.
            log.warning("provider timeout: attempt %d/%d", attempt, settings.provider_retries)
            if attempt < settings.provider_retries:
                time.sleep(0.1 * attempt)  # bounded backoff between attempts
        except Exception:
            log.warning("provider failed")  # Never log potentially sensitive provider details.
            raise AppError("PROVIDER_ERROR", "The model provider failed", 502) from None
    raise AppError("PROVIDER_TIMEOUT", "The model took too long", 504)


def answer_question(settings: Settings, repo: Repo, provider: Provider, caller: str, text: str, top_k: int):
    passages = find_passages(settings, text, top_k, repo)
    answer = call_provider(settings, provider, text, passages)
    sources = sorted({p.source for p in passages})
    return repo.add_question(caller, text, answer, sources, provider.name)


def save_upload(settings: Settings, repo: Repo, caller: str, filename: str, data: bytes):
    """Allow only bounded UTF-8 files; never use the submitted name as a storage path."""
    name = pathlib.PurePosixPath(filename.replace("\\", "/")).name
    ext = pathlib.Path(name).suffix.lower()
    if ext not in settings.allowed_extensions:
        raise AppError("BAD_FILE_TYPE", "Only .md and .txt files are allowed", 415)
    if len(data) > settings.max_upload_bytes:
        raise AppError("FILE_TOO_LARGE", "File is too large", 413)
    if not data:
        raise AppError("EMPTY_FILE", "File is empty", 422)
    if len(name) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise AppError("BAD_FILENAME", "Filename is invalid or longer than 100 characters", 422)
    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError:
        raise AppError("NOT_TEXT", "File must be UTF-8 text", 422) from None
    if not decoded.strip():
        raise AppError("EMPTY_FILE", "File is empty", 422)
    if any((ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127 for c in decoded):
        raise AppError("NOT_TEXT", "File must be UTF-8 text", 422)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    stored = f"{uuid.uuid4().hex}{ext}"
    path = settings.upload_dir / stored
    # Exclusive creation and owner-only permissions where supported.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        return repo.add_document(caller, name, stored, len(data))
    except Exception:
        path.unlink(missing_ok=True)  # Do not leave an orphan file after a failed DB write.
        raise


def create_report_job(repo: Repo, caller: str, topic: str, key: str | None):
    """Scope keys to the caller; replay the same request, reject conflicting reuse."""
    if key is None:
        return repo.add_job("report", topic, caller, None), True
    if not key.strip() or len(key) > 128:
        raise AppError("BAD_IDEMPOTENCY_KEY", "Use a nonempty key of at most 128 characters", 422)
    scoped = hashlib.sha256(json.dumps([caller, key]).encode()).hexdigest()

    def replay(job):
        if job.topic != topic:
            raise AppError("IDEMPOTENCY_CONFLICT", "This key was used for a different report", 409)
        return job, False

    existing = repo.find_job_by_key(scoped)
    if existing:
        return replay(existing)
    try:
        return repo.add_job("report", topic, caller, scoped), True
    except IntegrityError:
        # The DB unique constraint is the final guard against concurrent duplicates.
        repo.s.rollback()
        existing = repo.find_job_by_key(scoped)
        if existing:
            return replay(existing)
        raise


def run_report(engine, settings: Settings, provider: Provider, job_id: int) -> None:
    """Open a new session for background work; persist success or a safe error."""
    from sqlmodel import Session

    with Session(engine) as session:
        repo = Repo(session)
        job = repo.get_job(job_id)
        if not job:
            return
        repo.set_job(job_id, "running")
        try:
            time.sleep(settings.report_delay_seconds)
            passages = find_passages(settings, job.topic, 5, repo)
            summary = call_provider(settings, provider, f"Summarise: {job.topic}", passages)
            repo.set_job(job_id, "complete", result=summary)
        except AppError as error:
            log.warning("report job %s failed (%s)", job_id, error.code)
            repo.set_job(job_id, "failed", error=error.message)
        except Exception:
            session.rollback()
            log.warning("report job %s failed", job_id)
            repo.set_job(job_id, "failed", error="Unexpected error")
