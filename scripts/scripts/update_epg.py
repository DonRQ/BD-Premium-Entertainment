
import gzip
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from html import unescape

# ============================================================
# B&D PREMIUM ENTERTAINMENT
# MULTI-SOURCE EPG UPDATER - MASTER PLAYLIST VERSION
# ============================================================

PLAYLIST = Path("BD_Premium_Entertainment_MASTER.m3u")
BASE_URL = "https://epgshare01.online/epgshare01/"

# Sources are processed in priority order.
# Once a playlist channel is assigned, later sources cannot replace it.
SOURCES = [
    # Country-specific sources
    ("Canada", BASE_URL + "epg_ripper_CA2.xml.gz"),
    ("USA", BASE_URL + "epg_ripper_US2.xml.gz"),

    # Specialist US coverage
    ("US Locals", BASE_URL + "epg_ripper_US_LOCALS1.xml.gz"),
    ("US Sports", BASE_URL + "epg_ripper_US_SPORTS1.xml.gz"),
    ("SSPORTPLUS", BASE_URL + "epg_ripper_SSPORTPLUS1.xml.gz"),
    ("THESPORTPLUS", BASE_URL + "epg_ripper_THESPORTPLUS1.xml.gz"),
    ("FanDuel", BASE_URL + "epg_ripper_FANDUEL1.xml.gz"),
    ("Sportklub", BASE_URL + "epg_ripper_SPORTKLUB1.xml.gz"),

    # Additional country coverage
    ("UK", BASE_URL + "epg_ripper_UK1.xml.gz"),
    ("Ireland", BASE_URL + "epg_ripper_IE1.xml.gz"),
    ("Australia", BASE_URL + "epg_ripper_AU1.xml.gz"),
    ("New Zealand", BASE_URL + "epg_ripper_NZ1.xml.gz"),

    # Entertainment sources
    ("MusicBox", BASE_URL + "epg_ripper_MUSICBOX1.xml.gz"),
    ("Plex", BASE_URL + "epg_ripper_PLEX1.xml.gz"),

    # Catch-all source
    ("All Sources", BASE_URL + "epg_ripper_ALL_SOURCES1.xml.gz"),

    # Dummy schedules must remain last resort
    ("Dummy Channels (last resort)",
     BASE_URL + "epg_ripper_DUMMY_CHANNELS.xml.gz"),
]

BASELINE_URL = (
    "https://raw.githubusercontent.com/DonRQ/BD-Premium-Entertainment/"
    "main/BD_Premium_Entertainment_Final_EPG_Enhanced.xml.gz"
)

OUTPUT = Path("dist/BD_Premium_Entertainment_EPG.xml.gz")
REPORT = Path("dist/epg-update-report.txt")


def normalize(value):
    return re.sub(
        r"[^a-z0-9]",
        "",
        unescape(value or "").casefold()
    )


def download(url, destination, minimum_size=1000):
    last_error = None

    for attempt in range(1, 6):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "BD-Premium-Entertainment-EPG/8.0"
                }
            )

            print(f"Downloading: {url} (attempt {attempt}/5)")

            with urllib.request.urlopen(request, timeout=600) as response:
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

            print(f"Download successful: {url}")
            return

        except Exception as error:
            last_error = error
            destination.unlink(missing_ok=True)

            print(f"Download attempt {attempt} failed: {error}")

            if attempt < 5:
                delay = attempt * 15
                print(f"Retrying in {delay} seconds...")
                time.sleep(delay)

    raise RuntimeError(
        f"Download failed after 5 attempts: {url}. "
        f"Last error: {last_error}"
    )


def read_playlist():
    playlist_names = defaultdict(set)
    playlist_ids = set()

    with PLAYLIST.open("r", encoding="utf-8", errors="ignore") as file:
        for line in file:
            if not line.startswith("#EXTINF"):
                continue

            id_match = re.search(
                r'\btvg-id="([^"]*)"', line, re.IGNORECASE
            )
            name_match = re.search(
                r'\btvg-name="([^"]*)"', line, re.IGNORECASE
            )

            if not id_match:
                continue

            channel_id = id_match.group(1).strip()
            if not channel_id:
                continue

            playlist_ids.add(channel_id)

            if name_match:
                name = normalize(name_match.group(1).strip())
                if name:
                    playlist_names[name].add(channel_id)

    if not playlist_ids:
        raise RuntimeError("No playlist tvg-id values were found.")

    return playlist_ids, playlist_names


def scan_source(path):
    channels = {}
    programme_ids = set()
    total_channels = 0
    total_programmes = 0
    depth = 0

    with gzip.open(path, "rb") as stream:
        for event, element in ET.iterparse(
            stream, events=("start", "end")
        ):
            if event == "start":
                depth += 1
                continue

            if depth == 2:
                if element.tag == "channel":
                    total_channels += 1
                    channel_id = element.get("id")

                    if channel_id:
                        names = set()
                        for child in element:
                            if child.tag == "display-name" and child.text:
                                name = normalize(child.text)
                                if name:
                                    names.add(name)
                        channels[channel_id] = names

                elif element.tag == "programme":
                    total_programmes += 1
                    channel_id = element.get("channel")
                    if channel_id:
                        programme_ids.add(channel_id)

                element.clear()

            depth -= 1

    return channels, programme_ids, total_channels, total_programmes


def build_source_mapping(
    channels, programme_ids, playlist_ids, playlist_names
):
    normalized_playlist_ids = defaultdict(set)

    for playlist_id in playlist_ids:
        normalized_playlist_ids[normalize(playlist_id)].add(playlist_id)

    source_name_index = defaultdict(set)

    for source_id, names in channels.items():
        if source_id in programme_ids:
            for name in names:
                source_name_index[name].add(source_id)

    candidates = {}

    for source_id, names in channels.items():
        if source_id not in programme_ids:
            continue

        if source_id in playlist_ids:
            candidates[source_id] = (source_id, "exact")
            continue

        possible_ids = normalized_playlist_ids.get(
            normalize(source_id), set()
        )

        if len(possible_ids) == 1:
            candidates[source_id] = (
                next(iter(possible_ids)), "normalized"
            )
            continue

        name_candidates = set()

        for name in names:
            if len(source_name_index[name]) != 1:
                continue

            targets = playlist_names.get(name, set())
            if len(targets) == 1:
                name_candidates.update(targets)

        if len(name_candidates) == 1:
            candidates[source_id] = (
                next(iter(name_candidates)), "name"
            )

    by_target = defaultdict(list)
    priority = {"exact": 0, "normalized": 1, "name": 2}

    for source_id, (target_id, method) in candidates.items():
        by_target[target_id].append((source_id, method))

    mapping = {}
    methods = {}

    for target_id, options in by_target.items():
        best_priority = min(priority[method] for _, method in options)

        best = [
            (source_id, method)
            for source_id, method in options
            if priority[method] == best_priority
        ]

        if len(best) != 1:
            continue

        source_id, method = best[0]
        mapping[source_id] = target_id
        methods[source_id] = method

    return mapping, methods


def write_records(path, output, mapping, record_type):
    written = 0
    seen_channels = set()
    depth = 0

    with gzip.open(path, "rb") as stream:
        for event, element in ET.iterparse(
            stream, events=("start", "end")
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
                                ET.tostring(element, encoding="utf-8")
                            )
                            output.write(b"\n")
                            seen_channels.add(target_id)
                            written += 1
                    else:
                        element.set("channel", target_id)
                        output.write(
                            ET.tostring(element, encoding="utf-8")
                        )
                        output.write(b"\n")
                        written += 1

                element.clear()

            depth -= 1

    return written


def main():
    if not PLAYLIST.exists():
        raise FileNotFoundError(f"Playlist not found: {PLAYLIST}")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    baseline_file = OUTPUT.parent / "baseline-source.xml.gz"
    temporary_file = OUTPUT.with_name(OUTPUT.name + ".tmp.gz")

    source_files = []
    source_selections = []
    source_stats = []

    try:
        playlist_ids, playlist_names = read_playlist()
        print(f"Unique playlist IDs: {len(playlist_ids)}")

        assigned = set()
        total_exact = 0
        total_normalized = 0
        total_name = 0

        for index, (name, url) in enumerate(SOURCES, start=1):
            source_file = OUTPUT.parent / f"source-{index}.xml.gz"

            try:
                download(url, source_file)
                source_files.append(source_file)

                (
                    channels,
                    programme_ids,
                    total_ch,
                    total_prog
                ) = scan_source(source_file)

                mapping, methods = build_source_mapping(
                    channels,
                    programme_ids,
                    playlist_ids,
                    playlist_names
                )

                # Earlier sources retain priority.
                available_mapping = {
                    source_id: target_id
                    for source_id, target_id in mapping.items()
                    if target_id not in assigned
                }

                selected_targets = set(available_mapping.values())

                exact = sum(
                    1 for source_id in available_mapping
                    if methods[source_id] == "exact"
                )
                normalized = sum(
                    1 for source_id in available_mapping
                    if methods[source_id] == "normalized"
                )
                name_matches = sum(
                    1 for source_id in available_mapping
                    if methods[source_id] == "name"
                )

                total_exact += exact
                total_normalized += normalized
                total_name += name_matches

                source_selections.append({
                    "name": name,
                    "path": source_file,
                    "mapping": available_mapping,
                })

                assigned.update(selected_targets)

                source_stats.append(
                    f"{name}: downloaded; "
                    f"{len(selected_targets)} matched; "
                    f"exact={exact}; normalized={normalized}; "
                    f"name={name_matches}; "
                    f"{total_prog} programme records"
                )

                print(f"{name}: {len(selected_targets)} matched channels")

            except Exception as error:
                source_stats.append(f"{name}: FAILED - {error}")
                print(f"WARNING: {name} source failed: {error}")
                source_file.unlink(missing_ok=True)

        if not source_selections:
            raise RuntimeError("All live EPG sources failed.")

        download(BASELINE_URL, baseline_file, minimum_size=100_000)

        (
            baseline_channels,
            baseline_programmes,
            _,
            _
        ) = scan_source(baseline_file)

        baseline_usable = set(baseline_channels) & baseline_programmes
        fallback_ids = playlist_ids - assigned

        if not fallback_ids.issubset(baseline_usable):
            missing = fallback_ids - baseline_usable
            raise RuntimeError(
                f"Baseline cannot cover {len(missing)} remaining channels. "
                "Previous output preserved."
            )

        if not assigned:
            raise RuntimeError(
                "No live source matched playlist channels. "
                "Previous output preserved."
            )

        print(f"Live source coverage: {len(assigned)}")
        print(f"Baseline fallback coverage: {len(fallback_ids)}")

        with gzip.open(temporary_file, "wb") as output:
            output.write(
                b'<?xml version="1.0" encoding="UTF-8"?>\n'
                b"<tv>\n"
            )

            for source in source_selections:
                write_records(
                    source["path"], output, source["mapping"], "channel"
                )

            baseline_mapping = {
                channel_id: channel_id for channel_id in fallback_ids
            }

            write_records(
                baseline_file, output, baseline_mapping, "channel"
            )

            for source in source_selections:
                write_records(
                    source["path"], output, source["mapping"], "programme"
                )

            write_records(
                baseline_file, output, baseline_mapping, "programme"
            )

            output.write(b"</tv>\n")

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
                f"Missing channel definitions: {len(missing_channels)}. "
                f"Missing schedules: {len(missing_schedules)}. "
                "Previous output preserved."
            )

        if len(final_channels) != len(playlist_ids):
            raise RuntimeError(
                "Final channel count does not match playlist."
            )

        # Replace existing output only after validation succeeds.
        temporary_file.replace(OUTPUT)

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
            f"Channels with programme schedules: {len(final_programmes)}",
            f"Final programme records: {total_programmes}",
            "",
            "SOURCE STATUS:",
            *source_stats,
            "",
            "VALIDATION: PASSED",
        ]

        report_text = "\n".join(report) + "\n"
        REPORT.write_text(report_text, encoding="utf-8")
        print(report_text)

    finally:
        baseline_file.unlink(missing_ok=True)
        temporary_file.unlink(missing_ok=True)

        for source_file in source_files:
            source_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
