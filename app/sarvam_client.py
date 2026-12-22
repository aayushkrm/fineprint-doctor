"""Thin wrappers over the official sarvamai SDK. Client is a lazy singleton.

Key comes only from the SARVAM_API_KEY environment variable / .env.
Signatures verified against sarvamai 0.1.52 (see README SDK notes).
"""
import base64
import io
import json
import os
import re
import time
import wave
from dataclasses import dataclass
from pathlib import Path

from . import config
from .schemas import EXTRACT_SCHEMA

_client = None

_MIME = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


@dataclass
class ExtractOutcome:
    job_id: str
    status: str
    result: dict
    annotations: dict
    pages_processed: int


def get_client():
    global _client
    if _client is None:
        config.load_env()
        key = os.environ.get("SARVAM_API_KEY")
        if not key:
            raise RuntimeError("SARVAM_API_KEY is not set (in environment or .env)")
        from sarvamai import SarvamAI

        _client = SarvamAI(api_subscription_key=key, timeout=120.0)
    return _client


def _poll_job(client, job_id, deadline):
    """Poll to a terminal status; tolerate transient errors with backoff."""
    terminal = {"completed", "partially_completed", "failed", "rejected"}
    status, attempt = "pending", 0
    wait = float(config.EXTRACT_POLL_INTERVAL_S)
    while time.time() < deadline:
        try:
            st = client.doc_ai.get_status(job_id=job_id)
            status = st.status
            attempt = 0
            wait = float(config.EXTRACT_POLL_INTERVAL_S)
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code in (400, 401, 403, 404, 402):
                raise
            attempt += 1
            wait = min(30.0, wait * 2)
            time.sleep(wait)
            continue
        if status in terminal:
            return status
        time.sleep(wait)
    return "timeout"


def extract_document(file_path, language="en-IN", mode="basic", on_job=None, existing_job_id=None):
    """Submit ONE document per job (or resume an existing job), poll, fetch.

    `on_job(job_id)` is invoked immediately after submit so the caller can
    persist the job id — a crash/retry then resumes polling instead of paying
    for a duplicate extraction. Transient poll errors retry with backoff
    inside the overall deadline; permanent auth/payment errors propagate.
    """
    path = Path(file_path)
    mime = _MIME.get(path.suffix.lower(), "application/pdf")
    client = get_client()
    if existing_job_id:
        job_id = existing_job_id
    else:
        with open(path, "rb") as f:
            job = client.doc_ai.extract(
                file=[(path.name, f, mime)],
                schema=json.dumps(EXTRACT_SCHEMA),
                language=language,
                mode=mode,
            )
        job_id = job.job_id
        if on_job:
            on_job(job_id)
    deadline = time.time() + config.EXTRACT_TIMEOUT_S
    status = _poll_job(client, job_id, deadline)
    if status == "timeout":
        return ExtractOutcome(job_id, "timeout", {}, {}, 0)
    if status not in ("completed", "partially_completed"):
        return ExtractOutcome(job_id, status, {}, {}, 0)
    res = client.doc_ai.get_results(job_id=job_id)
    usage = getattr(res, "usage", None)
    pages = int(getattr(usage, "pages_processed", 0) or 0) if usage else 0
    return ExtractOutcome(
        job_id=job_id,
        status=status,
        result=res.result or {},
        annotations=res.annotations or {},
        pages_processed=pages,
    )


def chat(messages, model, **kwargs):
    client = get_client()
    response = client.chat.completions_v2(model=model, messages=messages, **kwargs)
    content = response.choices[0].message.content
    if not content:
        raise ValueError("chat completion returned empty content")
    return content


def transcribe(audio_bytes, keyterms=None):
    client = get_client()
    response = client.speech_to_text.transcribe(
        file=audio_bytes,
        model=config.STT_MODEL,
        mode=config.STT_MODE,
        keyterms=list(keyterms)[:50] if keyterms else None,
    )
    return response.transcript or ""


def _split_text(text, limit=2000):
    if len(text) <= limit:
        return [text]
    sentences = re.findall(r"[^.!?।]+[.!?।]?|\S+", text)
    chunks, current = [], ""
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        while len(sentence) > limit:
            chunks.append(sentence[:limit])
            sentence = sentence[limit:]
        if current and len(current) + 1 + len(sentence) > limit:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks or [text[:limit]]


def _concat_wavs(wavs):
    if len(wavs) == 1:
        return wavs[0]
    out = io.BytesIO()
    with wave.open(io.BytesIO(wavs[0]), "rb") as first:
        params = first.getparams()
        frames = [first.readframes(first.getnframes())]
    for wav_bytes in wavs[1:]:
        with wave.open(io.BytesIO(wav_bytes), "rb") as other:
            frames.append(other.readframes(other.getnframes()))
    with wave.open(out, "wb") as dest:
        dest.setparams(params)
        for frame in frames:
            dest.writeframes(frame)
    return out.getvalue()


def speak(text, language_code=None, speaker=None, model=None):
    client = get_client()
    wavs = []
    for chunk in _split_text(text):
        response = client.text_to_speech.convert(
            text=chunk,
            language_code=language_code or config.TTS_LANGUAGE,
            model=model or config.TTS_MODEL,
            speaker=speaker or config.TTS_SPEAKER,
        )
        joined = "".join(response.audios or [])
        if not joined:
            raise ValueError("TTS returned no audio")
        wavs.append(base64.b64decode(joined))
    return _concat_wavs(wavs)
