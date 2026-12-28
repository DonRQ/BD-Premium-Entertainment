import gzip
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

PLAYLIST = Path("BD_Premium_Entertainment_Final.m3u")

FRESH_URL = (
    "https://epgshare01.online/epgshare01/"
    "epg_ripper_ALL_SOURCES1.xml.gz"
)

BASELINE_URL = (
    "https://raw.githubusercontent.com/DonRQ/BD-Premium-Entertainment/"
    "main/BD_Premium_Entertainment_Final_EPG_Enhanced.xml.gz"
)

OUTPUT = Path("dist/BD_Premium_Entertainment_EPG.xml.gz")
REPORT = Path("dist/epg-update-report.txt")


def download(url, destination, minimum_size):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "BD-Premium-Entertainment-EPG/3.0"}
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
        raise RuntimeError(f"Downloaded file is unexpectedly small: {url}")

    # Confirm the downloaded file is valid gzip.
    with gzip.open(destination, "rb") as test:
        test.read(1)


def get_playlist_ids():
    ids = set()

    with PLAYLIST.open("r", encoding="utf-8", errors="ignore") as file:
        for line in file:
            if not line.startswith("#EXTINF"):
                continue

            match = re.search(r'tvg-id="([^"]*)"', line)

            if match and match.group(1).strip():
                ids.add(match.group(1).strip())

    if not ids:
        raise RuntimeError("No tvg-id values found in the playlist.")

    return ids


def scan_xmltv(path, wanted):
    channel_ids = set()
    programme_ids = set()
    channel_count = 0
    programme_count = 0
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
                    channel_count += 1
                    channel_id = element.get("id")
                    if channel_id in wanted:
                        channel_ids.add(channel_id)

                elif element.tag == "programme":
                    programme_count += 1
                    channel_id = element.get("channel")
                    if channel_id in wanted:
                        programme_ids.add(channel_id)

                element.clear()

            depth -= 1

    return (
        channel_ids,
        programme_ids,
        channel_count,
        programme_count
    )


def write_selected_records(path, output, wanted, record_type):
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

            if depth == 2:
                if element.tag == record_type:
                    if record_type == "channel":
                        channel_id = element.get("id")
                    else:
                        channel_id = element.get("channel")

                    if channel_id in wanted:
                        if record_type == "channel":
                            if channel_id not in seen_channels:
                                output.write(
                                    ET.tostring(
                                        element, encoding="utf-8"
                                    )
                                )
                                output.write(b"\n")
                                seen_channels.add(channel_id)
                                written += 1
                        else:
                            output.write(
                                ET.tostring(
                                    element, encoding="utf-8"
                                )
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

    fresh_file = OUTPUT.parent / "fresh-source.xml.gz"
    baseline_file = OUTPUT.parent / "baseline-source.xml.gz"
    temporary_file = OUTPUT.with_name(OUTPUT.name + ".tmp.gz")

    try:
        wanted = get_playlist_ids()

        print(f"Playlist channel IDs: {len(wanted)}")

        download(FRESH_URL, fresh_file, 100_000)
        download(BASELINE_URL, baseline_file, 1_000_000)

        print("Checking fresh EPG source...")
        fresh_channels, fresh_programmes, _, _ = scan_xmltv(
            fresh_file, wanted
        )

        usable_fresh = fresh_channels & fresh_programmes

        print("Checking existing B&D EPG baseline...")
        base_channels, base_programmes, _, _ = scan_xmltv(
            baseline_file, wanted
        )

        # Only use fresh schedules when BOTH a channel definition
        # and programme records exist in the fresh source.
        fresh_ids = usable_fresh
        fallback_ids = wanted - fresh_ids

        # The baseline must cover every channel that needs fallback.
        missing_base_channels = fallback_ids - base_channels
        missing_base_programmes = fallback_ids - base_programmes

        if missing_base_channels or missing_base_programmes:
            raise RuntimeError(
                "The existing baseline cannot safely cover all "
                "fallback channels. No new EPG will be published. "
                f"Missing baseline channel definitions: "
                f"{len(missing_base_channels)}. "
                f"Missing baseline schedules: "
                f"{len(missing_base_programmes)}."
            )

        if not fresh_ids:
            raise RuntimeError(
                "The fresh source contains no usable matching schedules. "
                "No new EPG will be published."
            )

        print(f"Fresh schedules selected: {len(fresh_ids)}")
        print(f"Baseline schedules retained: {len(fallback_ids)}")

        with gzip.open(temporary_file, "wb") as output:
            output.write(
                b'<?xml version="1.0" encoding="UTF-8"?>\n<tv>\n'
            )

            # Write all channel definitions first.
            write_selected_records(
                baseline_file, output, fallback_ids, "channel"
            )
            write_selected_records(
                fresh_file, output, fresh_ids, "channel"
            )

            # Then write their corresponding programme records.
            write_selected_records(
                baseline_file, output, fallback_ids, "programme"
            )
            write_selected_records(
                fresh_file, output, fresh_ids, "programme"
            )

            output.write(b"</tv>\n")

        print("Validating completed EPG...")

        final_channels, final_programmes, _, total_programmes = (
            scan_xmltv(temporary_file, wanted)
        )

        missing_channels = wanted - final_channels
        missing_schedules = wanted - final_programmes

        if missing_channels or missing_schedules:
            raise RuntimeError(
                "Final validation failed. "
                f"Missing channel definitions: {len(missing_channels)}. "
                f"Missing programme schedules: {len(missing_schedules)}. "
                "Previous output preserved."
            )

        if len(final_channels) != len(wanted):
            raise RuntimeError(
                "Final channel count does not match playlist channel count."
            )

        # Publish only after all validation checks pass.
        temporary_file.replace(OUTPUT)

        report = (
            "B&D PREMIUM ENTERTAINMENT - EPG REFRESH REPORT\n"
            "================================================\n"
            f"Playlist channel IDs: {len(wanted)}\n"
            f"Fresh source usable channels: {len(fresh_ids)}\n"
            f"Baseline fallback channels: {len(fallback_ids)}\n"
            f"Final channel definitions: {len(final_channels)}\n"
            f"Channels with programme schedules: "
            f"{len(final_programmes)}\n"
            f"Final programme records: {total_programmes}\n"
            f"Updated: {datetime.now(timezone.utc).isoformat()}\n"
            "VALIDATION: PASSED\n"
        )

        REPORT.write_text(report, encoding="utf-8")
        print(report)

    finally:
        fresh_file.unlink(missing_ok=True)
        baseline_file.unlink(missing_ok=True)
        temporary_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
