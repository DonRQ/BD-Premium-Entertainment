
import gzip
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

# ============================================================
# B&D PREMIUM ENTERTAINMENT - MULTI-SOURCE EPG UPDATER
# ============================================================

PLAYLIST = Path("BD_Premium_Entertainment_Final.m3u")

BASE_URL = "https://epgshare01.online/epgshare01/"

# Priority: Canada, USA, US locals, US sports, then international.
SOURCES = [
    ("Canada", BASE_URL + "epg_ripper_CA2.xml.gz"),
    ("USA", BASE_URL + "epg_ripper_US2.xml.gz"),
    ("US Locals", BASE_URL + "epg_ripper_US_LOCALS1.xml.gz"),
    ("US Sports", BASE_URL + "epg_ripper_US_SPORTS1.xml.gz"),
    ("UK", BASE_URL + "epg_ripper_UK1.xml.gz"),
    ("Australia", BASE_URL + "epg_ripper_AU1.xml.gz"),
    ("New Zealand", BASE_URL + "epg_ripper_NZ1.xml.gz"),
]

# Existing B&D guide remains the fallback.
BASELINE_URL = (
    "https://raw.githubusercontent.com/DonRQ/BD-Premium-Entertainment/"
    "main/BD_Premium_Entertainment_Final_EPG_Enhanced.xml.gz"
)

OUTPUT = Path("dist/BD_Premium_Entertainment_EPG.xml.gz")
REPORT = Path("dist/epg-update-report.txt")


def download(url, destination, minimum_size=1000):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "BD-Premium-Entertainment-EPG/5.0"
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

    # Verify gzip integrity.
    with gzip.open(destination, "rb") as test:
        test.read(1)


def get_playlist_ids():
    ids = set()

    with PLAYLIST.open(
        "r", encoding="utf-8", errors="ignore"
    ) as file:
        for line in file:
            if line.startswith("#EXTINF"):
                match = re.search(r'tvg-id="([^"]*)"', line)

                if match and match.group(1).strip():
                    ids.add(match.group(1).strip())

    if not ids:
        raise RuntimeError(
            "No playlist tvg-id values were found."
        )

    return ids


def scan_source(path, wanted):
    channel_ids = set()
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

                    if channel_id in wanted:
                        channel_ids.add(channel_id)

                elif element.tag == "programme":
                    total_programmes += 1
                    channel_id = element.get("channel")

                    if channel_id in wanted:
                        programme_ids.add(channel_id)

                element.clear()

            depth -= 1

    return (
        channel_ids,
        programme_ids,
        total_channels,
        total_programmes
    )


def write_records(path, output, selected_ids, record_type):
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
                    channel_id = element.get("id")
                else:
                    channel_id = element.get("channel")

                if channel_id in selected_ids:

                    # Write each channel definition once.
                    if record_type == "channel":
                        if channel_id not in seen_channels:
                            output.write(
                                ET.tostring(
                                    element,
                                    encoding="utf-8"
                                )
                            )
                            output.write(b"\n")
                            seen_channels.add(channel_id)
                            written += 1

                    # Preserve all programmes for selected channels.
                    else:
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

    baseline_file = (
        OUTPUT.parent / "baseline-source.xml.gz"
    )

    temporary_file = OUTPUT.with_name(
        OUTPUT.name + ".tmp.gz"
    )

    source_files = []
    source_stats = []

    try:
        # 1. Read playlist channel IDs.
        wanted = get_playlist_ids()

        print(f"Playlist channel IDs: {len(wanted)}")

        # 2. Download and inspect all live sources.
        for index, (name, url) in enumerate(
            SOURCES, start=1
        ):
            source_file = (
                OUTPUT.parent / f"source-{index}.xml.gz"
            )

            try:
                download(url, source_file)

                channels, programmes, total_ch, total_prog = (
                    scan_source(source_file, wanted)
                )

                # Require both channel definition and schedule.
                usable = channels & programmes

                source_files.append({
                    "name": name,
                    "path": source_file,
                    "usable": usable,
                })

                source_stats.append(
                    f"{name}: downloaded; "
                    f"{len(usable)} usable matching channels; "
                    f"{total_prog} programme records"
                )

                print(
                    f"{name}: "
                    f"{len(usable)} usable matching channels"
                )

            except Exception as error:
                source_stats.append(
                    f"{name}: FAILED - {error}"
                )

                print(
                    f"WARNING: {name} source failed: {error}"
                )

                source_file.unlink(missing_ok=True)

        if not source_files:
            raise RuntimeError(
                "All live EPG sources failed."
            )

        # 3. Download the existing B&D guide.
        download(
            BASELINE_URL,
            baseline_file,
            minimum_size=100_000
        )

        (
            base_channels,
            base_programmes,
            _,
            _
        ) = scan_source(baseline_file, wanted)

        baseline_usable = base_channels & base_programmes

        # 4. Assign each channel to its first usable source.
        source_selections = []
        assigned = set()

        for source in source_files:
            selected = source["usable"] - assigned

            source_selections.append(
                (source, selected)
            )

            assigned.update(selected)

        # Existing B&D guide covers all remaining channels.
        fallback_ids = wanted - assigned

        if not fallback_ids.issubset(baseline_usable):
            missing = fallback_ids - baseline_usable

            raise RuntimeError(
                "Baseline cannot cover all remaining channels. "
                f"Missing channel schedules: {len(missing)}. "
                "Previous output preserved."
            )

        if not assigned:
            raise RuntimeError(
                "No live source matched any playlist schedules. "
                "Previous output preserved."
            )

        print(f"Live source coverage: {len(assigned)}")
        print(
            f"Baseline fallback coverage: {len(fallback_ids)}"
        )

        # 5. Build a temporary EPG.
        with gzip.open(temporary_file, "wb") as output:

            output.write(
                b'<?xml version="1.0" encoding="UTF-8"?>\n'
                b"<tv>\n"
            )

            # Channel definitions first.
            for source, selected in source_selections:
                if selected:
                    write_records(
                        source["path"],
                        output,
                        selected,
                        "channel"
                    )

            write_records(
                baseline_file,
                output,
                fallback_ids,
                "channel"
            )

            # Programme schedules second.
            for source, selected in source_selections:
                if selected:
                    write_records(
                        source["path"],
                        output,
                        selected,
                        "programme"
                    )

            write_records(
                baseline_file,
                output,
                fallback_ids,
                "programme"
            )

            output.write(b"</tv>\n")

        # 6. Validate the complete temporary guide.
        (
            final_channels,
            final_programmes,
            _,
            total_programmes
        ) = scan_source(temporary_file, wanted)

        missing_channels = wanted - final_channels
        missing_schedules = wanted - final_programmes

        if missing_channels or missing_schedules:
            raise RuntimeError(
                "Final validation failed. "
                f"Missing channel definitions: "
                f"{len(missing_channels)}. "
                f"Missing schedules: "
                f"{len(missing_schedules)}. "
                "Previous output preserved."
            )

        if len(final_channels) != len(wanted):
            raise RuntimeError(
                "Final channel count does not match playlist."
            )

        # 7. Replace production output only after validation.
        temporary_file.replace(OUTPUT)

        # 8. Generate refresh report.
        report = [
            "B&D PREMIUM ENTERTAINMENT - EPG REFRESH REPORT",
            "================================================",
            f"Updated: {datetime.now(timezone.utc).isoformat()}",
            f"Playlist channel IDs: {len(wanted)}",
            f"Live source channels: {len(assigned)}",
            f"Baseline fallback channels: {len(fallback_ids)}",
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

        REPORT.write_text(
            "\n".join(report) + "\n",
            encoding="utf-8"
        )

        print(REPORT.read_text(encoding="utf-8"))

    finally:
        baseline_file.unlink(missing_ok=True)
        temporary_file.unlink(missing_ok=True)

        for source in source_files:
            source["path"].unlink(missing_ok=True)


if __name__ == "__main__":
    main()
