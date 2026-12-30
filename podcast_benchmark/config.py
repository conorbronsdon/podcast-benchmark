"""Config parsing for podcast-benchmark.

The config is a small YAML document. To keep dependencies to requests +
feedparser-free stdlib, we parse the constrained subset of YAML we need with
a tiny hand-rolled parser rather than pulling in PyYAML. The accepted shape:

    subject:
      name: Chain of Thought
      feed_url: https://feeds.transistor.fm/chain-of-thought
      apple_id: 1776879655   # optional
      youtube_channel_id: UC...   # optional; or youtube_handle: "@handle"

    peers:
      - name: Latent Space
        feed_url: https://api.substack.com/feed/podcast/1084089.rss
        apple_id: 1674008350
      - name: ...

If PyYAML is installed it is used automatically (more robust); otherwise the
built-in mini-parser handles this exact structure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass
class Show:
    name: str
    feed_url: str
    apple_id: int | None = None
    # Optional YouTube channel, as a channel ID ("UC...") or a handle ("@name").
    # Nothing in RSS points at a show's channel, so it has to be configured.
    youtube_channel_id: str | None = None
    youtube_handle: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any], where: str) -> "Show":
        if not isinstance(d, dict):
            raise ValueError(
                f"config: {where} must have 'name' and 'feed_url' keys (got {d!r})"
            )
        name = d.get("name")
        feed_url = d.get("feed_url")
        if not name:
            raise ValueError(f"config: {where} missing 'name'")
        if not feed_url:
            raise ValueError(f"config: {where} ('{name}') missing 'feed_url'")
        apple_id = d.get("apple_id")
        if apple_id is not None:
            try:
                apple_id = int(apple_id)
            except (TypeError, ValueError):
                raise ValueError(
                    f"config: {where} ('{name}') apple_id must be the number "
                    f"after 'id' in the Apple Podcasts URL (got {apple_id!r})"
                ) from None
        yt_id = d.get("youtube_channel_id")
        yt_handle = d.get("youtube_handle")
        if yt_handle not in (None, "") and not isinstance(yt_handle, str):
            # YAML turns unquoted off/yes/0x1f/0123 into a bool or a different
            # number, which would select another channel; insist on a string.
            raise ValueError(
                f"config: {where} ('{name}') youtube_handle must be quoted "
                f"(got {type(yt_handle).__name__} {yt_handle!r})"
            )
        yt_id = str(yt_id).strip() if yt_id not in (None, "") else None
        yt_handle = str(yt_handle).strip() if yt_handle not in (None, "") else None
        if yt_id and yt_handle:
            raise ValueError(
                f"config: {where} ('{name}') sets both youtube_channel_id and "
                "youtube_handle; use one"
            )
        if yt_id and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", yt_id):
            raise ValueError(
                f"config: {where} ('{name}') youtube_channel_id should be one "
                "channel ID ('UC' plus 22 characters); use youtube_handle for "
                "an @handle"
            )
        if yt_handle and not yt_handle.startswith("@"):
            yt_handle = "@" + yt_handle
        if yt_handle and not re.fullmatch(r"@[^\s,/?#&@\x00-\x1f\x7f]{1,100}", yt_handle):
            raise ValueError(
                f"config: {where} ('{name}') youtube_handle {yt_handle!r} is not "
                "a single handle (no spaces or separators)"
            )
        return cls(
            name=str(name),
            feed_url=str(feed_url),
            apple_id=apple_id,
            youtube_channel_id=yt_id,
            youtube_handle=yt_handle,
        )


@dataclass
class BenchmarkConfig:
    subject: Show
    peers: list[Show]

    @property
    def all_shows(self) -> list[Show]:
        return [self.subject, *self.peers]


def _load_yaml(text: str) -> dict[str, Any]:
    try:
        import yaml  # type: ignore
    except ImportError:
        return _mini_yaml(text)
    try:
        return yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" on line {mark.line + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or "could not be parsed"
        raise ValueError(
            f"config: invalid YAML{where}: {problem} "
            "(quote any value that contains ': ')"
        ) from None


def _coerce_scalar(value: str) -> Any:
    value = value.strip()
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        return value[1:-1]
    if value.isdigit():
        return int(value)
    return value


def _strip_comment(line: str) -> str:
    """Strip a YAML comment: '#' at line start or preceded by whitespace.

    A bare '#' inside a value (e.g. a URL fragment) is NOT a comment, matching
    YAML semantics.
    """
    for i, ch in enumerate(line):
        if ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _mini_yaml(text: str) -> dict[str, Any]:
    """Minimal YAML parser for the constrained config shape.

    Supports two-space-indented mappings and a 'peers:' list of '- key: val'
    items. Comments (#) and blank lines are ignored. This is deliberately not
    a general YAML parser; install PyYAML for anything fancier.
    """
    root: dict[str, Any] = {}
    current_top: str | None = None
    current_map: dict[str, Any] | None = None  # subject map
    peers: list[dict[str, Any]] = []
    current_peer: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = _strip_comment(raw_line).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()

        if indent == 0:
            key = stripped.rstrip(":")
            current_top = key
            if key == "peers":
                root["peers"] = peers
                current_map = None
            else:
                current_map = {}
                root[key] = current_map
                current_peer = None
            continue

        if current_top == "peers":
            if stripped.startswith("- "):
                current_peer = {}
                peers.append(current_peer)
                stripped = stripped[2:].strip()
            if current_peer is not None and ":" in stripped:
                k, _, v = stripped.partition(":")
                current_peer[k.strip()] = _coerce_scalar(v)
            continue

        if current_map is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            current_map[k.strip()] = _coerce_scalar(v)

    return root


def parse_config(text: str) -> BenchmarkConfig:
    data = _load_yaml(text)
    if not isinstance(data, dict):
        raise ValueError("config: top level must be a mapping")

    subject_raw = data.get("subject")
    if not isinstance(subject_raw, dict):
        raise ValueError("config: missing 'subject' mapping")
    subject = Show.from_dict(subject_raw, "subject")

    peers_raw = data.get("peers") or []
    if not isinstance(peers_raw, list):
        raise ValueError("config: 'peers' must be a list")
    peers = [Show.from_dict(p, f"peers[{i}]") for i, p in enumerate(peers_raw)]

    return BenchmarkConfig(subject=subject, peers=peers)


def load_config(path: str) -> BenchmarkConfig:
    with open(path, "r", encoding="utf-8") as fh:
        return parse_config(fh.read())
