
import gzip
import re
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from html import unescape

# ============================================================
# B&D PREMIUM ENTERTAINMENT
# MULTI-SOURCE EPG UPDATER - MATCHING VERSION 2
# ============================================================

PLAYLIST = Path("BD_Premium_Entertainment_Final.m3u")

BASE_URL = "https://epgshare01.online/epgshare01/"

SOURCES = [
    ("Canada", BASE_URL + "epg_ripper_CA2.xml.gz"),
    ("USA", BASE_URL + "epg_ripper_US2.xml.gz"),
    ("US Locals", BASE_URL + "epg_ripper_US_LOCALS1.xml.gz"),
    ("US Sports", BASE_URL + "epg_ripper_US_SPORTS1.xml.gz"),
    ("UK", BASE_URL + "epg_ripper_UK1.xml.gz"),
    ("Australia", BASE_URL + "epg_ripper_AU1.xml.gz"),
    ("New Zealand", BASE_URL + "epg_ripper_NZ1.xml.gz"),
]

BASELINE_URL = (
    "https://raw.githubusercontent.com/DonRQ/BD-Premium-Entertainment/"
    "main/BD_Premium_Entertainment_Final_EPG_Enhanced.xml.gz"
)

OUTPUT = Path("dist/BD_Premium_Entertainment_EPG.xml.gz")
REPORT = Path("dist/epg-update-report.txt")


def normalize(value):
    """Normalize IDs and names for cautious secondary matching."""
    return re.sub(
        r"[^a-z0-9]",
        "",
        unescape(value or "").casefold()
    )


def download(url, destination, minimum_size=1000):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "BD-Premium-Entertainment-EPG/6.0"
        }
    )

    print(f"Downloading: {url}")

    with urllib.request.urlopen(request, timeout=300) as response:
        with destination.open("wb") as target:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                target.write(chunk)

    if destination.stat().st_size < minimum_size:
        raise RuntimeError(
            f"Source file is unexpectedly small: {url}"
        )

    with gzip.open(destination, "rb") as test:
        test.read(1)


def read_playlist():
    """Read unique playlist IDs and their display names."""
    playlist_names = defaultdict(set)
    playlist_ids = set()

    with PLAYLIST.open(
        "r", encoding="utf-8", errors="ignore"
    ) as file:
        for line in file:
            if not line.startswith("#EXTINF"):
                continue

            id_match = re.search(
                r'\btvg-id="([^"]*)"',
                line,
                re.IGNORECASE
            )

            name_match = re.search(
                r'\btvg-name="([^"]*)"',
                line,
                re.IGNORECASE
            )

            if not id_match:
                continue

            channel_id = id_match.group(1).strip()

            if not channel_id:
                continue

            playlist_ids.add(channel_id)

            if name_match:
                channel_name = name_match.group(1).strip()
                normalized_name = normalize(channel_name)

                if normalized_name:
                    playlist_names[normalized_name].add(
                        channel_id
                    )

    if not playlist_ids:
        raise RuntimeError(
            "No playlist tvg-id values were found."
        )

    return playlist_ids, playlist_names


def scan_source(path):
    """
    Read channel definitions and programme coverage.
    Keep channel display names for safe name matching.
    """
    channels = {}
    programme_ids = set()

    total_channels = 0
    total_programmes = 0
    depth = 0

    with gzip.open(path, "rb") as stream:
        for event, element in ET.iterparse(
            stream,
            events=("start", "end")
        ):
            if event == "start":
                depth += 1
                continue

            if depth == 2:
                if element.tag == "channel":
                    total_channels += 1

                    channel_id = element.get("id")

                    if channel_id:
                        display_names = set()

                        for child in element:
                            if child.tag == "display-name":
                                if child.text:
                                    name = normalize(child.text)

                                    if name:
                                        display_names.add(name)

                        channels[channel_id] = display_names

                elif element.tag == "programme":
                    total_programmes += 1

                    channel_id = element.get("channel")

                    if channel_id:
                        programme_ids.add(channel_id)

                element.clear()

            depth -= 1

    return (
        channels,
        programme_ids,
        total_channels,
        total_programmes
    )


def build_source_mapping(
    channels,
    programme_ids,
    playlist_ids,
    playlist_names
):
    """
    Match source IDs to playlist IDs.

    Priority:
      1. Exact ID
      2. Normalized ID, only if unique
      3. Normalized channel name, only if unique

    Reject ambiguous source-to-playlist mappings.
    """
    normalized_playlist_ids = defaultdict(set)

    for playlist_id in playlist_ids:
        normalized_playlist_ids[
            normalize(playlist_id)
        ].add(playlist_id)

    source_name_index = defaultdict(set)

    for source_id, names in channels.items():
        if source_id not in programme_ids:
            continue

        for name in names:
            source_name_index[name].add(source_id)

    candidates = {}

    for source_id, names in channels.items():
        if source_id not in programme_ids:
            continue

        # Priority 1: exact ID.
        if source_id in playlist_ids:
            candidates[source_id] = (
                source_id,
                "exact"
            )
            continue

        # Priority 2: normalized ID.
        normalized_id = normalize(source_id)
        possible_ids = normalized_playlist_ids.get(
            normalized_id,
            set()
        )

        if len(possible_ids) == 1:
            candidates[source_id] = (
                next(iter(possible_ids)),
                "normalized"
            )
            continue

        # Priority 3: unique normalized display name.
        name_candidates = set()

        for name in names:
            if len(source_name_index[name]) != 1:
                continue

            possible_targets = playlist_names.get(
                name,
                set()
            )

            if len(possible_targets) == 1:
                name_candidates.update(possible_targets)

        if len(name_candidates) == 1:
            candidates[source_id] = (
                next(iter(name_candidates)),
                "name"
            )

    # Prevent two source IDs from claiming the same playlist ID.
    by_target = defaultdict(list)

    priority = {
        "exact": 0,
        "normalized": 1,
        "name": 2
    }

    for source_id, (target_id, method) in candidates.items():
        by_target[target_id].append(
            (source_id, method)
        )

    mapping = {}
    counts = {
        "exact": 0,
        "normalized": 0,
        "name": 0
    }

    for target_id, options in by_target.items():
        best_priority = min(
            priority[method]
            for _, method in options
        )

        best = [
            (source_id, method)
            for source_id, method in options
            if priority[method] == best_priority
        ]

        # If equally ranked source IDs compete, reject the match.
        if len(best) != 1:
            continue

        source_id, method = best[0]

        mapping[source_id] = target_id
        counts[method] += 1

    return mapping, counts


def write_records(path, output, mapping, record_type):
    """
    Write selected records and rewrite their IDs to the
    canonical playlist IDs.
    """
    written = 0
    seen_channels = set()
    depth = 0

    with gzip.open(path, "rb") as stream:
        for event, element in ET.iterparse(
            stream,
            events=("start", "end")
        ):
            if event == "start":
                depth += 1
                continue

            if depth == 2 and element.tag == record_type:

                if record_type == "channel":
                    source_id = element.get("id")
                else:
                    source_id = element.get("channel")

                target_id = mapping.get(source_id)

                if target_id:

                    if record_type == "channel":
                        if target_id not in seen_channels:
                            element.set("id", target_id)

                            output.write(
                                ET.tostring(
                                    element,
                                    encoding="utf-8"
                                )
                            )
                            output.write(b"\n")

                            seen_channels.add(target_id)
                            written += 1

                    else:
                        element.set("channel", target_id)

                        output.write(
                            ET.tostring(
                                element,
                                encoding="utf-8"
                            )
                        )
                        output.write(b"\n")

                        written += 1

                element.clear()

            if depth == 2:
                element.clear()

            depth -= 1

    return written


def main():
    if not PLAYLIST.exists():
        raise FileNotFoundError(
            f"Playlist not found: {PLAYLIST}"
        )

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    baseline_file = OUTPUT.parent / "baseline-source.xml.gz"

    temporary_file = OUTPUT.with_name(
        OUTPUT.name + ".tmp.gz"
    )

    source_files = []
    source_stats = []

    try:
        # 1. Read playlist.
        playlist_ids, playlist_names = read_playlist()

        print(
            f"Unique playlist IDs: {len(playlist_ids)}"
        )

        # 2. Download and match live sources.
        source_selections = []
        assigned = set()

        total_exact = 0
        total_normalized = 0
        total_name = 0

        for index, (name, url) in enumerate(
            SOURCES,
            start=1
        ):
            source_file = (
                OUTPUT.parent / f"source-{index}.xml.gz"
            )

            try:
                download(url, source_file)

                (
                    channels,
                    programme_ids,
                    total_ch,
                    total_prog
                ) = scan_source(source_file)

                mapping, counts = build_source_mapping(
                    channels,
                    programme_ids,
                    playlist_ids,
                    playlist_names
                )

                # Earlier sources have priority.
                available_mapping = {
                    source_id: target_id
                    for source_id, target_id in mapping.items()
                    if target_id not in assigned
                }

                selected_targets = set(
                    available_mapping.values()
                )

                source_selections.append({
                    "name": name,
                    "path": source_file,
                    "mapping": available_mapping,
                    "targets": selected_targets
                })

                assigned.update(selected_targets)

                exact = sum(
                    1 for source_id, target_id
                    in available_mapping.items()
                    if source_id == target_id
                )

                normalized = counts["normalized"]
                name_matches = counts["name"]

                total_exact += exact
                total_normalized += normalized
                total_name += name_matches

                source_stats.append(
                    f"{name}: downloaded; "
                    f"{len(selected_targets)} matched channels; "
                    f"exact={exact}; "
                    f"normalized={normalized}; "
                    f"name={name_matches}; "
                    f"{total_prog} programme records"
                )

                print(
                    f"{name}: {len(selected_targets)} "
                    f"matched playlist channels"
                )

            except Exception as error:
                source_stats.append(
                    f"{name}: FAILED - {error}"
                )

                print(
                    f"WARNING: {name} source failed: {error}"
                )

                source_file.unlink(missing_ok=True)

        if not source_selections:
            raise RuntimeError(
                "All live EPG sources failed."
            )

        # 3. Download existing B&D fallback.
        download(
            BASELINE_URL,
            baseline_file,
            minimum_size=100_000
        )

        (
            baseline_channels,
            baseline_programmes,
            _,
            _
        ) = scan_source(baseline_file)

        baseline_usable = (
            set(baseline_channels) & baseline_programmes
        )

        # 4. Determine fallback channels.
        fallback_ids = playlist_ids - assigned

        if not fallback_ids.issubset(baseline_usable):
            missing = fallback_ids - baseline_usable

            raise RuntimeError(
                "Baseline cannot cover all remaining channels. "
                f"Missing schedules: {len(missing)}. "
                "Previous output preserved."
            )

        if not assigned:
            raise RuntimeError(
                "No live source matched playlist channels. "
                "Previous output preserved."
            )

        print(f"Live source coverage: {len(assigned)}")
        print(
            f"Baseline fallback coverage: {len(fallback_ids)}"
        )

        # 5. Build the temporary EPG.
        with gzip.open(temporary_file, "wb") as output:

            output.write(
                b'<?xml version="1.0" encoding="UTF-8"?>\n'
                b"<tv>\n"
            )

            # Channel definitions.
            for source in source_selections:
                write_records(
                    source["path"],
                    output,
                    source["mapping"],
                    "channel"
                )

            baseline_mapping = {
                channel_id: channel_id
                for channel_id in fallback_ids
            }

            write_records(
                baseline_file,
                output,
                baseline_mapping,
                "channel"
            )

            # Programme records.
            for source in source_selections:
                write_records(
                    source["path"],
                    output,
                    source["mapping"],
                    "programme"
                )

            write_records(
                baseline_file,
                output,
                baseline_mapping,
                "programme"
            )

            output.write(b"</tv>\n")

        # 6. Validate the completed EPG.
        (
            final_channels,
            final_programmes,
            _,
            total_programmes
        ) = scan_source(temporary_file)

        missing_channels = playlist_ids - set(final_channels)
        missing_schedules = playlist_ids - final_programmes

        if missing_channels or missing_schedules:
            raise RuntimeError(
                "Final validation failed. "
                f"Missing channel definitions: "
                f"{len(missing_channels)}. "
                f"Missing schedules: "
                f"{len(missing_schedules)}. "
                "Previous output preserved."
            )

        if len(final_channels) != len(playlist_ids):
            raise RuntimeError(
                "Final channel count does not match playlist."
            )

        # 7. Replace output only after all validation passes.
        temporary_file.replace(OUTPUT)

        # 8. Write detailed report.
        report = [
            "B&D PREMIUM ENTERTAINMENT - EPG REFRESH REPORT",
            "================================================",
            f"Updated: {datetime.now(timezone.utc).isoformat()}",
            f"Unique playlist IDs: {len(playlist_ids)}",
            f"Live source channels: {len(assigned)}",
            f"Baseline fallback channels: {len(fallback_ids)}",
            f"Exact ID matches: {total_exact}",
            f"Normalized ID matches: {total_normalized}",
            f"Channel-name matches: {total_name}",
            f"Final channel definitions: {len(final_channels)}",
            f"Channels with programme schedules: "
            f"{len(final_programmes)}",
            f"Final programme records: {total_programmes}",
            "",
            "SOURCE STATUS:",
            *source_stats,
            "",
            "VALIDATION: PASSED",
        ]

        report_text = "\n".join(report) + "\n"

        REPORT.write_text(
            report_text,
            encoding="utf-8"
        )

        print(report_text)

    finally:
        baseline_file.unlink(missing_ok=True)
        temporary_file.unlink(missing_ok=True)

        for source in source_files:
            source.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
