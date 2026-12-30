"""Assemble per-show metrics and render benchmark.json + report.md."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import requests

from . import __version__
from .config import BenchmarkConfig, Show
from . import metrics as M
from .ranking import rank_by, tied_ranks
from .sources import fetch_apple, fetch_podcastindex, fetch_rss, fetch_youtube

NA = "N/A"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def collect_show(
    show: Show,
    pi_key: str | None,
    pi_secret: str | None,
    session: requests.Session | None = None,
    now: datetime | None = None,
    yt_key: str | None = None,
) -> dict[str, Any]:
    """Fetch all sources for one show and compute its metrics."""
    warnings: list[str] = []
    sources_meta: dict[str, Any] = {}

    apple = None
    if show.apple_id:
        ar = fetch_apple(show.apple_id, session=session)
        warnings.extend(f"[{show.name}] {w}" for w in ar.warnings)
        apple = ar.data
        sources_meta["apple"] = {"fetched_at": ar.fetched_at, "ok": ar.ok}
    else:
        warnings.append(f"[{show.name}] apple: no apple_id in config (skipped)")

    pr = fetch_podcastindex(show.feed_url, pi_key, pi_secret, session=session)
    warnings.extend(f"[{show.name}] {w}" for w in pr.warnings)
    pi = pr.data
    sources_meta["podcastindex"] = {"fetched_at": pr.fetched_at, "ok": pr.ok}

    rr = fetch_rss(show.feed_url, session=session)
    warnings.extend(f"[{show.name}] {w}" for w in rr.warnings)
    rss = rr.data
    sources_meta["rss"] = {"fetched_at": rr.fetched_at, "ok": rr.ok}

    youtube = None
    if show.youtube_channel_id or show.youtube_handle:
        yr = fetch_youtube(show.youtube_channel_id, show.youtube_handle, yt_key, session=session)
        warnings.extend(f"[{show.name}] {w}" for w in yr.warnings)
        youtube = yr.data
        sources_meta["youtube"] = {"fetched_at": yr.fetched_at, "ok": yr.ok}

    # When the RSS fetch/parse failed entirely, feed-derived metrics must be
    # N/A (None), never zeros: a 0/4 hygiene score or 0-item feed would be
    # ranked as if it were real data.
    rss_ok = rss is not None
    rss = rss or {"episodes": []}

    cadence = M.cadence_per_month(rss, now=now)
    checklist = M.hygiene_checklist(rss) if rss_ok else None
    if cadence["future_dated"]:
        warnings.append(
            f"[{show.name}] rss: {cadence['future_dated']} future-dated "
            "episode(s) excluded from cadence window and recency"
        )
    undated = M.undated_episodes(rss)
    if undated:
        warnings.append(
            f"[{show.name}] rss: {undated} of {len(rss['episodes'])} episode(s) "
            "have a missing or unreadable pubDate and are excluded, so cadence may "
            "read too low and days since last episode too high"
        )

    computed = {
        "apple_rating_count": (apple or {}).get("user_rating_count"),
        "apple_avg_rating": (apple or {}).get("average_user_rating"),
        "catalog_episodes": M.catalog_depth(apple, pi),
        "cadence_per_month": cadence["per_month"],
        "cadence_in_window": cadence["in_window"],
        "cadence_window_truncated": cadence["truncated"],
        "cadence_future_dated": cadence["future_dated"],
        "avg_duration_min": M.average_duration_min(rss),
        "transcript_pct": M.transcript_availability_pct(rss),
        "days_since_last_episode": M.days_since_last_episode(rss, now=now),
        "hygiene": checklist,
        "hygiene_score": M.hygiene_score(checklist) if checklist is not None else None,
        "feed_items_seen": rss.get("item_count_in_feed", 0) if rss_ok else None,
        **M.youtube_metrics(youtube),
    }

    return {
        "name": show.name,
        "feed_url": show.feed_url,
        "apple_id": show.apple_id,
        "youtube_channel_id": show.youtube_channel_id,
        "youtube_handle": show.youtube_handle,
        "raw": {"apple": apple, "podcastindex": pi, "rss": rss, "youtube": youtube},
        "sources_meta": sources_meta,
        "metrics": computed,
        "warnings": warnings,
    }


def build_benchmark(
    config: BenchmarkConfig,
    pi_key: str | None = None,
    pi_secret: str | None = None,
    session: requests.Session | None = None,
    now: datetime | None = None,
    yt_key: str | None = None,
) -> dict[str, Any]:
    """Fetch and compute for every show. Returns the full benchmark document."""
    sess = session or requests.Session()
    if session is None:
        sess.headers.update({"Accept": "application/json, application/xml, */*"})

    shows = [
        collect_show(s, pi_key, pi_secret, session=sess, now=now, yt_key=yt_key)
        for s in config.all_shows
    ]
    all_warnings: list[str] = []
    for s in shows:
        all_warnings.extend(s["warnings"])

    return {
        "generated_at": _now_iso(),
        "tool_version": __version__,
        "subject": config.subject.name,
        "shows": shows,
        "warnings": all_warnings,
        "methodology": {
            "sources": [
                "Apple iTunes lookup API (https://itunes.apple.com/lookup)",
                "Podcast Index API (https://api.podcastindex.org)",
                "Direct RSS feed fetch",
                "YouTube Data API channels.list statistics "
                "(https://www.googleapis.com/youtube/v3/channels), for shows "
                "with a configured channel",
            ],
            "cadence_window_days": M.CADENCE_WINDOW_DAYS,
            "notes": [
                "Apple's public lookup API does not expose ratings; rating "
                "fields are N/A unless Apple restores them.",
                "Cadence, duration, and transcript percentages are computed "
                "from the episodes present in the live RSS feed window. "
                "Future-dated episodes are excluded from cadence and recency.",
                "Feeds whose oldest item falls inside the cadence window are "
                "flagged as possibly truncated and excluded from cadence "
                "ranking.",
                "Feed hygiene counts four channel-level signals: artwork "
                "(itunes:image or image), at least one itunes:category, a "
                "podcast:funding tag, and podcast:locked with value 'yes'. "
                "It is N/A when the feed could not be fetched or parsed.",
                "Catalog depth uses Apple trackCount, falling back to "
                "Podcast Index episodeCount.",
                "YouTube figures are channel totals (every video on the "
                "channel, not only podcast episodes). YouTube rounds public "
                "subscriber counts to three significant figures above 1,000, "
                "so those are shown with '~' and are not ranked; channel views "
                "are exact and are ranked. A hidden subscriber count is N/A.",
                "Downloads and chart positions are private/ToS-restricted and "
                "are deliberately not collected.",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# Markdown rendering
# --------------------------------------------------------------------------- #
def _fmt(value: Any) -> str:
    if value is None:
        return NA
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _cell(text: str) -> str:
    """Text for one table cell. Show names often contain a pipe ("Show | Topic"),
    which would otherwise start a new column."""
    return " ".join(text.replace("|", "\\|").split())


def _metric(show: dict, key: str) -> Any:
    return show["metrics"].get(key)


def _has_channel(show: dict) -> bool:
    return bool(show.get("youtube_channel_id") or show.get("youtube_handle"))


def _fmt_subscribers(count: Any) -> str:
    """Qualify YouTube's rounded subscriber counts instead of implying precision."""
    if count is None:
        return NA
    return f"~{count:,}" if M.subscriber_count_is_rounded(count) else str(count)


def _ranking_block(
    title: str,
    ranked: dict,
    unit: str,
    subject_name: str,
    truncated_names: list[str] | None = None,
) -> list[str]:
    """Render one ranking table.

    ``truncated_names`` separates shows excluded because their feed window is
    possibly truncated (they HAVE a value, it just can't be ranked fairly)
    from shows excluded because the data is missing outright.
    """
    truncated_names = truncated_names or []
    lines = [f"### {title}", ""]
    if not ranked["ranked"]:
        lines.append("No show had data for this metric. Ranking omitted.")
        lines.append("")
        return lines
    lines.append("| Rank | Show | Value |")
    lines.append("| ---- | ---- | ----- |")
    entries = ranked["ranked"]
    for (name, value), (rank, ties) in zip(entries, tied_ranks(entries)):
        mark = " (subject)" if name == subject_name else ""
        rank_cell = f"{rank}=" if ties else str(rank)
        lines.append(f"| {rank_cell} | {_cell(name)}{mark} | {value}{unit} |")
    lines.append("")
    if truncated_names:
        lines.append(
            "Excluded (feed window possibly truncated by the host; value "
            "reported in the overview but not ranked): "
            + ", ".join(truncated_names)
            + "."
        )
        lines.append("")
    na_names = [n for n in ranked["excluded"] if n not in truncated_names]
    if na_names:
        lines.append(
            "Excluded as N/A (no data, not ranked): " + ", ".join(na_names) + "."
        )
        lines.append("")
    return lines


def render_markdown(doc: dict[str, Any]) -> str:
    shows = doc["shows"]
    subject_name = doc["subject"]
    out: list[str] = []

    out.append(f"# Podcast Benchmark: {subject_name} vs peers")
    out.append("")
    out.append(f"Generated {doc['generated_at']} by podcast-benchmark v{doc['tool_version']}.")
    out.append("")
    out.append(
        "This report benchmarks PUBLIC signals only: catalog depth, publishing "
        "cadence, episode duration, transcript availability, and feed hygiene. "
        "It does not estimate downloads or chart rank. Those are private or "
        "ToS-restricted and are out of scope by design."
    )
    out.append("")

    # Master table.
    out.append("## Overview")
    out.append("")
    headers = [
        "Show",
        "Catalog eps",
        "Eps/month (6mo)",
        "Avg min",
        "Transcripts %",
        "Days since last",
        "Hygiene /4",
        "Apple rating",
    ]
    show_yt = any(_has_channel(s) for s in shows)
    if show_yt:
        headers += ["YouTube subs", "YouTube views"]
    out.append("| " + " | ".join(headers) + " |")
    out.append("| " + " | ".join(["----"] * len(headers)) + " |")
    for s in shows:
        m = s["metrics"]
        cadence = _fmt(m["cadence_per_month"])
        if m["cadence_per_month"] is not None and m["cadence_window_truncated"]:
            cadence += " *"
        rating = m["apple_rating_count"]
        rating_cell = NA if rating is None else f"{rating} ({_fmt(m['apple_avg_rating'])})"
        hygiene_cell = NA if m["hygiene_score"] is None else f"{m['hygiene_score']}/4"
        name = _cell(s["name"]) + (" (subject)" if s["name"] == subject_name else "")
        row = [
            name,
            _fmt(m["catalog_episodes"]),
            cadence,
            _fmt(m["avg_duration_min"]),
            _fmt(m["transcript_pct"]),
            _fmt(m["days_since_last_episode"]),
            hygiene_cell,
            rating_cell,
        ]
        if show_yt:
            views = m.get("youtube_total_views")
            row += [
                _fmt_subscribers(m.get("youtube_subscribers")),
                NA if views is None else f"{views:,}",
            ]
        out.append("| " + " | ".join(row) + " |")
    out.append("")
    out.append(
        "`*` cadence computed from a feed window that may be truncated by the "
        "host (every episode in the feed falls inside the 6-month window), so "
        "the true rate may be higher. These values are reported but excluded "
        "from cadence ranking."
    )
    out.append("")
    if show_yt:
        out.append(
            "YouTube subscriber counts are rounded by YouTube to three "
            "significant figures above 1,000 (shown with `~`), so they are not "
            "ranked. YouTube figures are channel totals, not podcast-only."
        )
        out.append("")

    # Rankings.
    out.append("## Rankings")
    out.append("")
    out.append("Shows with the same value share a rank, marked `=`.")
    out.append("")

    out.extend(
        _ranking_block(
            "Catalog depth (episodes)",
            rank_by(shows, lambda s: _metric(s, "catalog_episodes")),
            "",
            subject_name,
        )
    )
    truncated_names = [
        s["name"]
        for s in shows
        if s["metrics"]["cadence_window_truncated"]
        and s["metrics"]["cadence_per_month"] is not None
    ]
    out.extend(
        _ranking_block(
            "Publishing cadence (episodes/month, trailing 6 months)",
            rank_by(
                shows,
                lambda s: None
                if s["metrics"]["cadence_window_truncated"]
                else _metric(s, "cadence_per_month"),
            ),
            "",
            subject_name,
            truncated_names=truncated_names,
        )
    )
    out.extend(
        _ranking_block(
            "Transcript availability",
            rank_by(shows, lambda s: _metric(s, "transcript_pct")),
            "%",
            subject_name,
        )
    )
    out.extend(
        _ranking_block(
            "Feed hygiene",
            rank_by(shows, lambda s: _metric(s, "hygiene_score")),
            "/4",
            subject_name,
        )
    )
    out.extend(
        _ranking_block(
            "Apple ratings count",
            rank_by(shows, lambda s: _metric(s, "apple_rating_count")),
            "",
            subject_name,
        )
    )

    if show_yt:
        out.extend(
            _ranking_block(
                "YouTube channel views (all videos on the channel)",
                rank_by(
                    [s for s in shows if _has_channel(s)],
                    lambda s: _metric(s, "youtube_total_views"),
                ),
                "",
                subject_name,
            )
        )
        no_channel = [s["name"] for s in shows if not _has_channel(s)]
        if no_channel:
            out.append(
                "No YouTube channel configured (not ranked): "
                + ", ".join(no_channel)
                + "."
            )
            out.append("")

    # Findings: computable facts only.
    out.append("## Findings")
    out.append("")
    out.extend(_findings(doc))
    out.append("")

    # Warnings.
    out.append("## Warnings")
    out.append("")
    if doc["warnings"]:
        for w in doc["warnings"]:
            out.append(f"- {w}")
    else:
        out.append("- None.")
    out.append("")

    # Methodology footer.
    out.append("## Methodology")
    out.append("")
    meth = doc["methodology"]
    out.append("Sources, fetched at the timestamps recorded in benchmark.json:")
    for src in meth["sources"]:
        out.append(f"- {src}")
    out.append("")
    out.append(f"Cadence window: trailing {meth['cadence_window_days']} days.")
    out.append("")
    for note in meth["notes"]:
        out.append(f"- {note}")
    out.append("")

    return "\n".join(out)


def _findings(doc: dict[str, Any]) -> list[str]:
    """Generate findings that state only computable facts about the subject."""
    shows = doc["shows"]
    subject_name = doc["subject"]
    subject = next((s for s in shows if s["name"] == subject_name), None)
    lines: list[str] = []
    if subject is None:
        return ["Subject not found in results."]

    sm = subject["metrics"]

    def rank_of(metric_value_fn) -> tuple[str, int] | None:
        """The subject's rank ("3", or "joint 3" when tied) and how many shows ranked."""
        ranked = rank_by(shows, metric_value_fn)["ranked"]
        names = [n for n, _ in ranked]
        if subject_name not in names:
            return None
        rank, ties = tied_ranks(ranked)[names.index(subject_name)]
        return f"joint {rank}" if ties else str(rank), len(names)

    # Catalog depth.
    r = rank_of(lambda s: s["metrics"]["catalog_episodes"])
    if r and sm["catalog_episodes"] is not None:
        lines.append(
            f"- Catalog depth: {sm['catalog_episodes']} episodes, "
            f"ranked {r[0]} of {r[1]} shows with data."
        )

    # Cadence (only when the subject's own window is not truncated).
    r = rank_of(
        lambda s: None
        if s["metrics"]["cadence_window_truncated"]
        else s["metrics"]["cadence_per_month"]
    )
    if r and sm["cadence_per_month"] is not None and not sm["cadence_window_truncated"]:
        lines.append(
            f"- Publishing cadence: {sm['cadence_per_month']} episodes/month "
            f"over the trailing 6 months, ranked {r[0]} of {r[1]} shows with "
            f"non-truncated feed windows."
        )

    # Transcripts.
    r = rank_of(lambda s: s["metrics"]["transcript_pct"])
    if r and sm["transcript_pct"] is not None:
        lines.append(
            f"- Transcript availability: {sm['transcript_pct']}% of in-feed "
            f"episodes, ranked {r[0]} of {r[1]}."
        )

    # Hygiene.
    r = rank_of(lambda s: s["metrics"]["hygiene_score"])
    if r and sm["hygiene"] is not None:
        present = [k for k, v in sm["hygiene"].items() if v]
        absent = [k for k, v in sm["hygiene"].items() if not v]
        lines.append(
            f"- Feed hygiene: {sm['hygiene_score']}/4 signals present "
            f"({', '.join(present) or 'none'}; missing: "
            f"{', '.join(absent) or 'none'}), ranked {r[0]} of {r[1]}."
        )

    # Duration.
    if sm["avg_duration_min"] is not None:
        lines.append(
            f"- Average episode duration in the feed window: "
            f"{sm['avg_duration_min']} minutes."
        )

    # Recency.
    if sm["days_since_last_episode"] is not None:
        lines.append(
            f"- Days since last episode: {sm['days_since_last_episode']}."
        )

    # YouTube.
    views = sm.get("youtube_total_views")
    if views is not None:
        r = rank_of(lambda s: s["metrics"].get("youtube_total_views"))
        subs = sm.get("youtube_subscribers")
        if subs is None and sm.get("youtube_subscribers_hidden"):
            subs_txt = "hidden by the channel"
        elif subs is None:
            subs_txt = NA
        elif M.subscriber_count_is_rounded(subs):
            subs_txt = f"about {subs:,} (rounded by YouTube)"
        else:
            subs_txt = f"{subs:,}"
        lines.append(
            f"- YouTube channel: {views:,} total views, ranked {r[0]} of {r[1]} "
            f"shows with channel data; subscribers {subs_txt}."
        )

    # Ratings caveat.
    if sm["apple_rating_count"] is None:
        lines.append(
            "- Apple ratings: N/A for all shows (Apple's public API does not "
            "expose ratings counts)."
        )

    if not lines:
        lines.append("- No computable facts available for the subject.")
    return lines


def write_outputs(doc: dict[str, Any], out_dir: str) -> tuple[str, str]:
    """Write benchmark.json and report.md to out_dir. Returns their paths."""
    import json

    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, "benchmark.json")
    md_path = os.path.join(out_dir, "report.md")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(doc))
    return json_path, md_path
