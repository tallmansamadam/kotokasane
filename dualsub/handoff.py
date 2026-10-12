"""Manual translation through a Claude chat instead of an API key.

export_job() writes `<name>.<src>-to-<dst>.srt` (the lines to translate) plus a `.job.json` that
remembers the exact source cues. You give the .srt to Claude, and save its answer as
`<name>.<src>-to-<dst>.<dst>.srt` in the same folder (or pass any path to import_job).

On import the timing always comes from the job, matched by cue number, never from the returned
file, so a typo in a returned timestamp cannot desynchronise anything. Count mismatches are
reported instead of silently shifting every later line.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

from . import subs
from .config import handoff_dir
from .subs import Cue

INSTRUCTIONS = """\
Translate the subtitle file {job} from {src} to {dst} and save it as {answer}.
Rules: keep every cue, its number and its timestamp exactly as they are; change only the text;
one translation per cue (never merge or split cues); keep each character's register.
"""


def _slug(name: str) -> str:
    s = re.sub(r"[^\w\-]+", "_", Path(name).stem if "." in name else name).strip("_")
    return s[:80] or "subtitles"


def job_paths(name: str, src: str, dst: str, folder: Path | None = None) -> tuple[Path, Path, Path]:
    folder = folder or handoff_dir()
    base = f"{_slug(name)}.{src}-to-{dst}"
    return folder / f"{base}.srt", folder / f"{base}.{dst}.srt", folder / f"{base}.job.json"


def export_job(cues: list[Cue], src: str, dst: str, name: str, folder: Path | None = None) -> Path:
    job, answer, meta = job_paths(name, src, dst, folder)
    job.write_text(subs.write_srt(cues), "utf-8")
    meta.write_text(json.dumps({"src": src, "dst": dst, "name": name, "cues": [asdict(c) for c in cues],
                                "answer": answer.name}, ensure_ascii=False, indent=1), "utf-8")
    (job.parent / "README.txt").write_text(
        "Each *.srt here (without a language suffix) is waiting to be translated.\n"
        "Ask Claude: 'translate <file> following the rules in its .job.json', then save the result\n"
        "with the language code before .srt, e.g. Show_05.en-to-ja.ja.srt\n", "utf-8")
    return job


def instructions(job: Path) -> str:
    meta = json.loads(job.with_suffix(".job.json").read_text("utf-8"))
    return INSTRUCTIONS.format(job=job.name, src=meta["src"], dst=meta["dst"], answer=meta["answer"])


def completed(name: str, src: str, dst: str, folder: Path | None = None) -> Path | None:
    _, answer, meta = job_paths(name, src, dst, folder)
    return answer if answer.exists() and meta.exists() else None


def import_job(answer: Path, job_meta: Path | None = None) -> tuple[list[Cue], list[str]]:
    """Return (translated cues with the job's timing, list of problems found)."""
    answer = Path(answer)
    if job_meta is None:
        # Show_05.en-to-ja.ja.srt -> Show_05.en-to-ja.job.json
        base = re.sub(r"\.[a-z]{2}\.srt$", "", answer.name)
        job_meta = answer.with_name(base + ".job.json")
    meta = json.loads(Path(job_meta).read_text("utf-8"))
    source = [Cue(**c) for c in meta["cues"]]
    text = subs.decode_bytes(answer.read_bytes())
    numbered = _parse_numbered(text)
    problems = []
    if numbered:
        by_num = numbered
    else:  # no usable numbers: fall back to order
        by_num = {i + 1: c.text for i, c in enumerate(subs.parse_srt(text))}
        problems.append("cue numbers missing; matched by order")
    out = []
    for i, cue in enumerate(source, 1):
        t = by_num.get(i)
        if not t:
            problems.append(f"cue {i} missing ({cue.text[:30]!r})")
            continue
        out.append(Cue(cue.start, cue.end, t, cue.style, cue.kind, mt=True))
    extra = sorted(set(by_num) - set(range(1, len(source) + 1)))
    if extra:
        problems.append(f"{len(extra)} extra cues ignored (numbers {extra[:5]}...)")
    return out, problems


def _parse_numbered(text: str) -> dict[int, str]:
    """SRT blocks keyed by their cue number."""
    out = {}
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = block.strip().split("\n")
        if len(lines) >= 2 and lines[0].strip().isdigit() and "-->" in lines[1]:
            body = subs._clean_markup("\n".join(lines[2:]))
            if body:
                out[int(lines[0].strip())] = body
    return out
