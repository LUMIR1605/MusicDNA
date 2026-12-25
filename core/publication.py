"""Legacy publication helpers. The research repository must be treated as public."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from core.paths import (
    data_root,
    ensure_directory,
    ingestion_state_path,
    publication_config_path,
    publication_state_path,
    publication_workspace_directory,
    write_json_atomic,
    write_text_atomic,
)
from core.runtime import RuntimeCapabilityError, require_publication_capabilities
from core.subprocesses import run_process


RESEARCH_REPOSITORY_URL = "https://github.com/LUMIR1605/MusicDNA-Research.git"
DEFAULT_CONFIG = {
    "version": 1,
    "enabled": True,
    "repository_url": RESEARCH_REPOSITORY_URL,
    "branch": "main",
}
FOLDER_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class PublicationError(RuntimeError):
    """Raised for a user-actionable private publication failure."""


@dataclass
class _PackageTransaction:
    """Restore only MusicDNA-generated package files when a pre-commit step fails."""

    workspace: Path
    snapshots: dict[Path, dict[str, bytes | None]] = field(default_factory=dict)
    staged: bool = False
    committed: bool = False

    def track(self, directory: Path) -> None:
        if directory in self.snapshots:
            return
        self.snapshots[directory] = {
            name: (path.read_bytes() if (path := directory / name).is_file() else None)
            for name in ("analysis.json", "metadata.json", "status.json", "summary.md")
        }

    def rollback(self) -> None:
        """Undo only generated package changes made before a successful commit."""

        if self.committed:
            return
        try:
            directories = [str(directory.relative_to(self.workspace)) for directory in self.snapshots]
            if self.staged and directories:
                try:
                    _run_git(["restore", "--staged", "--", *directories], self.workspace)
                except PublicationError as error:
                    raise PublicationError(
                        "MusicDNA could not unstage generated publication files. "
                        "The publication workspace needs attention before retrying."
                    ) from error
            for directory, previous_files in self.snapshots.items():
                for name, content in previous_files.items():
                    path = directory / name
                    if content is None:
                        if path.exists():
                            path.unlink()
                    else:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(content)
                if directory.exists() and not any(directory.iterdir()):
                    directory.rmdir()
        except OSError as error:
            raise PublicationError(
                "MusicDNA could not restore generated publication files. "
                "The publication workspace needs attention before retrying."
            ) from error


@dataclass(frozen=True)
class CompletedAnalysis:
    video_id: str
    title: str
    metadata: dict[str, Any]
    dna_path: Path
    summary_path: Path


@dataclass
class PublicationResult:
    published: list[str] = field(default_factory=list)
    already_published: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    disabled: bool = False

    @property
    def has_failures(self) -> bool:
        return bool(self.failed or self.incomplete or self.unmatched)


def _root(root: Path | None = None) -> Path:
    return data_root() if root is None else Path(root)


def _config_path(root: Path | None = None) -> Path:
    return publication_config_path() if root is None else _root(root) / "publication" / "config.json"


def _state_path(root: Path | None = None) -> Path:
    return publication_state_path() if root is None else _root(root) / "publication" / "state.json"


def _workspace_path(root: Path | None = None) -> Path:
    return publication_workspace_directory() if root is None else _root(root) / "publication" / "MusicDNA-Research"


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise PublicationError("MusicDNA publication data is unreadable. Fix it locally and retry.") from error


def load_publication_config(root: Path | None = None) -> dict[str, Any]:
    """Create the local, credential-free publication configuration on first use."""

    path = _config_path(root)
    config = _load_json(path, None)
    if config is None:
        config = dict(DEFAULT_CONFIG)
        write_json_atomic(path, config)
    if not isinstance(config, dict) or not isinstance(config.get("enabled"), bool):
        raise PublicationError("MusicDNA publication configuration has an unsupported format.")
    if not isinstance(config.get("repository_url"), str) or not config["repository_url"]:
        raise PublicationError("MusicDNA publication repository is not configured.")
    if not isinstance(config.get("branch"), str) or not config["branch"]:
        raise PublicationError("MusicDNA publication branch is not configured.")
    return config


def _load_publication_state(root: Path | None = None) -> dict[str, Any]:
    state = _load_json(_state_path(root), {"version": 1, "tracks": {}})
    if not isinstance(state, dict) or not isinstance(state.get("tracks"), dict):
        raise PublicationError("MusicDNA publication state has an unsupported format.")
    return state


def _save_publication_state(state: dict[str, Any], root: Path | None = None) -> None:
    write_json_atomic(_state_path(root), state)


def _video_id_from_url(url: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":", 1)[0]
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        return parse_qs(parsed.query).get("v", [None])[0]
    if host in {"youtu.be", "www.youtu.be"}:
        return parsed.path.strip("/").split("/", 1)[0] or None
    return None


def _safe_track_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    safe = FOLDER_UNSAFE.sub("_", normalized).strip("._-")
    return safe[:80] or "untitled"


def _read_completed_record(video_id: str, record: dict[str, Any]) -> CompletedAnalysis:
    metadata = record.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("id") != video_id:
        raise PublicationError("metadata does not match the completed video ID")
    source_type = metadata.get("source_type", "url")
    if source_type not in {"url", "file"}:
        raise PublicationError("metadata has an unsupported source type")
    source_url = metadata.get("webpage_url")
    if source_type == "url":
        parsed = urlparse(source_url) if isinstance(source_url, str) else None
        if parsed is None or parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise PublicationError("source metadata has no valid URL")
        source_video_id = _video_id_from_url(source_url)
        if source_video_id is not None and source_video_id != video_id:
            raise PublicationError("source metadata does not match the completed video ID")
    dna_path = Path(str(record.get("dna_path", "")))
    summary_path = Path(str(record.get("report_path", "")))
    if not dna_path.is_file() or not summary_path.is_file():
        raise PublicationError("DNA or summary artifact is missing")
    try:
        dna = json.loads(dna_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise PublicationError("DNA artifact is unreadable") from error
    if not isinstance(dna, dict):
        raise PublicationError("DNA artifact has an unsupported format")
    summary = summary_path.read_text(encoding="utf-8")
    summary_id = next((line[10:].strip() for line in summary.splitlines() if line.startswith("Source ID:")), "")
    if summary_id and summary_id != video_id:
        raise PublicationError("summary does not match the completed source ID")
    if source_type == "url":
        summary_url = next(
            (
                line[11:].strip()
                for line in summary.splitlines()
                if line.startswith("Source URL:")
            ),
            "",
        )
        if not summary_url:  # Compatibility with reports written before source generalization.
            summary_url = next(
                (line[13:].strip() for line in summary.splitlines() if line.startswith("YouTube URL:")),
                "",
            )
        if summary_url != source_url:
            raise PublicationError("summary does not match the completed source URL")
    elif "Source: local audio file" not in summary:
        raise PublicationError("summary does not identify the local audio source")
    title = metadata.get("title")
    if not isinstance(title, str) or not title:
        raise PublicationError("completed analysis has no title")
    return CompletedAnalysis(video_id, title, dict(metadata), dna_path, summary_path)


def discover_completed_analyses(root: Path | None = None) -> tuple[list[CompletedAnalysis], list[str], list[str]]:
    """Find completed, matchable records without modifying local analysis artifacts."""

    state_path = ingestion_state_path() if root is None else _root(root) / "ingestion" / "state.json"
    ingestion_state = _load_json(state_path, {"version": 1, "items": {}})
    if not isinstance(ingestion_state, dict) or not isinstance(ingestion_state.get("items"), dict):
        raise PublicationError("MusicDNA ingestion state has an unsupported format.")

    records: list[CompletedAnalysis] = []
    incomplete: list[str] = []
    referenced: set[Path] = set()
    for video_id, record in ingestion_state["items"].items():
        if not isinstance(video_id, str) or not isinstance(record, dict) or record.get("stage") != "completed":
            continue
        try:
            completed = _read_completed_record(video_id, record)
        except PublicationError as error:
            incomplete.append(f"{video_id}: {error}")
            continue
        records.append(completed)
        referenced.update({completed.dna_path.resolve(), completed.summary_path.resolve()})

    base = _root(root)
    unmatched: list[str] = []
    for directory, pattern in ((base / "dna", "*.json"), (base / "reports", "*_summary.txt")):
        if directory.exists():
            for artifact in directory.glob(pattern):
                if artifact.resolve() not in referenced:
                    unmatched.append(f"{artifact.name}: no completed ingestion record")
    return records, incomplete, unmatched


def _safe_metadata(record: CompletedAnalysis) -> dict[str, Any]:
    source_type = record.metadata.get("source_type", "url")
    return {
        "source_id": record.video_id,
        "video_id": record.video_id,
        "source_type": source_type,
        "title": record.title,
        "source_url": record.metadata.get("webpage_url") if source_type == "url" else None,
        "uploader": record.metadata.get("uploader", ""),
        "duration_seconds": record.metadata.get("duration"),
    }


def _summary_markdown(record: CompletedAnalysis, dna: dict[str, Any]) -> str:
    rhythm = dna.get("rhythm", {}) if isinstance(dna.get("rhythm"), dict) else {}
    bpm = rhythm.get("bpm", {}) if isinstance(rhythm.get("bpm"), dict) else {}
    transients = rhythm.get("transients", {}) if isinstance(rhythm.get("transients"), dict) else {}
    bpm_value = bpm.get("value") if bpm.get("status") == "estimated" else "unavailable"
    source_type = record.metadata.get("source_type", "url")
    source_line = (
        f"- Source URL: {record.metadata['webpage_url']}"
        if source_type == "url"
        else "- Source: local audio file"
    )
    return "\n".join(
        [
            "# MusicDNA analysis summary",
            "",
            f"- Title: {record.title}",
            f"- Source ID: {record.video_id}",
            source_line,
            f"- Transient candidates: {transients.get('count', 'unavailable')}",
            f"- Estimated BPM: {bpm_value}",
            "",
        ]
    )


def _fingerprint(analysis: dict[str, Any], metadata: dict[str, Any], summary: str) -> str:
    digest = hashlib.sha256()
    for value in (analysis, metadata):
        digest.update(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    digest.update(summary.encode("utf-8"))
    return digest.hexdigest()


def _run_git(arguments: list[str], cwd: Path | None = None) -> str:
    result = run_process(
        ["git", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PublicationError("GitHub publication failed. Check your GitHub sign-in and retry.")
    return result.stdout


def _prepare_repository(config: dict[str, Any], root: Path | None = None) -> Path:
    require_publication_capabilities()
    workspace = _workspace_path(root)
    if not (workspace / ".git").is_dir():
        if workspace.exists() and any(workspace.iterdir()):
            raise PublicationError("MusicDNA publication workspace is not a Git repository.")
        ensure_directory(workspace.parent)
        _run_git(["clone", "--branch", config["branch"], "--single-branch", config["repository_url"], str(workspace)])
    else:
        _run_git(["fetch", "origin"], workspace)
        _run_git(["checkout", config["branch"]], workspace)
    relation = _repository_relation(workspace, config["branch"])
    if relation == "dirty":
        raise PublicationError(
            "MusicDNA publication workspace has uncommitted changes. "
            "It was left untouched; resolve them before retrying."
        )
    if relation == "remote_ahead":
        _run_git(["pull", "--ff-only", "origin", config["branch"]], workspace)
    elif relation == "ahead":
        _run_git(["push", "origin", config["branch"]], workspace)
        _run_git(["fetch", "origin"], workspace)
    elif relation == "diverged":
        raise PublicationError(
            "MusicDNA publication workspace has diverged from the remote branch. "
            "It was left untouched; resolve it before retrying."
        )
    if _repository_relation(workspace, config["branch"]) != "synchronized":
        raise PublicationError("MusicDNA publication workspace could not be synchronized with GitHub.")
    return workspace


def _repository_relation(workspace: Path, branch: str) -> str:
    """Return a deterministic local/remote relation after fetch and checkout."""

    if _run_git(["status", "--porcelain"], workspace).strip():
        return "dirty"
    counts = _run_git(
        ["rev-list", "--left-right", "--count", f"origin/{branch}...{branch}"],
        workspace,
    ).split()
    if len(counts) != 2 or not all(value.isdigit() for value in counts):
        raise PublicationError("MusicDNA could not determine publication repository status.")
    behind, ahead = (int(value) for value in counts)
    if behind and ahead:
        return "diverged"
    if behind:
        return "remote_ahead"
    if ahead:
        return "ahead"
    return "synchronized"


def _remote_directory(workspace: Path, record: CompletedAnalysis) -> Path:
    analyses = workspace / "analyses"
    if analyses.exists():
        for candidate in analyses.glob(f"{record.video_id}_*"):
            status_path = candidate / "status.json"
            if status_path.is_file():
                status = _load_json(status_path, {})
                if isinstance(status, dict) and status.get("video_id") == record.video_id:
                    return candidate
    return analyses / f"{record.video_id}_{_safe_track_name(record.title)}"


def _remote_package_fingerprint(workspace: Path, branch: str, directory: Path) -> str | None:
    """Read a package fingerprint from the fetched remote branch, if it exists."""

    relative = directory.relative_to(workspace).as_posix()
    try:
        content = _run_git(["show", f"origin/{branch}:{relative}/status.json"], workspace)
        status = json.loads(content)
    except (PublicationError, json.JSONDecodeError):
        return None
    fingerprint = status.get("content_fingerprint") if isinstance(status, dict) else None
    return fingerprint if isinstance(fingerprint, str) else None


def _write_package(
    workspace: Path,
    record: CompletedAnalysis,
    transaction: _PackageTransaction,
) -> tuple[Path, str, bool]:
    analysis = _load_json(record.dna_path, None)
    if not isinstance(analysis, dict):
        raise PublicationError("DNA artifact has an unsupported format")
    metadata = _safe_metadata(record)
    summary = _summary_markdown(record, analysis)
    fingerprint = _fingerprint(analysis, metadata, summary)
    directory = _remote_directory(workspace, record)
    status = {
        "version": 1,
        "video_id": record.video_id,
        "ingestion_status": "completed",
        "content_fingerprint": fingerprint,
    }
    if directory.exists():
        existing = _load_json(directory / "status.json", {})
        if isinstance(existing, dict) and existing.get("content_fingerprint") == fingerprint:
            return directory, fingerprint, True
    transaction.track(directory)
    write_json_atomic(directory / "analysis.json", analysis)
    write_json_atomic(directory / "metadata.json", metadata)
    write_json_atomic(directory / "status.json", status)
    write_text_atomic(directory / "summary.md", summary)
    return directory, fingerprint, False


def _mark_track(state: dict[str, Any], video_id: str, status: str, fingerprint: str | None = None) -> None:
    entry: dict[str, Any] = {"status": status}
    if fingerprint is not None:
        entry["content_fingerprint"] = fingerprint
    state["tracks"][video_id] = entry


def publish_pending_results(
    progress: Callable[[str], None] = print,
    root: Path | None = None,
) -> PublicationResult:
    """Reject automatic and manual publication in this build."""
    raise PublicationError("Local only")


def publication_status_label(root: Path | None = None) -> str:
    """Report local status without scanning prior records."""
    return "Local only"
