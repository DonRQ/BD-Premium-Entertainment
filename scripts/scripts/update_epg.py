
#!/usr/bin/env python3

"""
B&D Premium Entertainment - EPG Builder

Builds a combined XMLTV EPG for the B&D master playlist.
- Reads the V9 master playlist.
- Downloads and merges multiple XMLTV sources.
- Prioritizes real EPG listings.
- Uses the enhanced baseline EPG as a fallback.
- Adds a 14-day placeholder schedule for Adult XXX channels
  that do not have genuine programme data.
- Validates the final output before saving.
- Generates a refresh report.
"""

import gzip
import io
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET

from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path


# ---------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------

BASE_URL = "https://epgshare01.online/epgshare01/"

PLAYLIST = Path("BD_Premium_Entertainment_MASTER.m3u")

BASELINE_URL = (
    "https://raw.githubusercontent.com/"
    "DonRQ/BD-Premium-Entertainment/main/"
    "BD_Premium_Entertainment_Final_EPG_Enhanced.xml.gz"
)

OUTPUT_DIR = Path("dist")
OUTPUT_FILE = OUTPUT_DIR / "BD_Premium_Entertainment_EPG.xml.gz"
REPORT_FILE = OUTPUT_DIR / "epg-update-report.txt"

USER_AGENT = "BD-Premium-Entertainment-EPG/1.0"

ADULT_GROUP_KEYWORDS = (
    "ADULT",
    "XXX",
)

# Sources are processed in order.
# Existing programme data is not overwritten by later sources.

SOURCES = [
    ("Canada", BASE_URL + "epg_ripper_CA2.xml.gz"),
    ("USA", BASE_URL + "epg_ripper_US2.xml.gz"),
    ("US Locals", BASE_URL + "epg_ripper_US_LOCALS1.xml.gz"),
    ("US Sports", BASE_URL + "epg_ripper_US_SPORTS1.xml.gz"),
    ("SSPORTPLUS", BASE_URL + "epg_ripper_SSPORTPLUS1.xml.gz"),
    ("THESPORTPLUS", BASE_URL + "epg_ripper_THESPORTPLUS1.xml.gz"),
    ("FanDuel", BASE_URL + "epg_ripper_FANDUEL1.xml.gz"),
    ("Sportklub", BASE_URL + "epg_ripper_SPORTKLUB1.xml.gz"),
    ("UK", BASE_URL + "epg_ripper_UK1.xml.gz"),
    ("Ireland", BASE_URL + "epg_ripper_IE1.xml.gz"),
    ("Australia", BASE_URL + "epg_ripper_AU1.xml.gz"),
    ("New Zealand", BASE_URL + "epg_ripper_NZ1.xml.gz"),
    ("MusicBox", BASE_URL + "epg_ripper_MUSICBOX1.xml.gz"),
    ("Plex", BASE_URL + "epg_ripper_PLEX1.xml.gz"),
    ("All Sources", BASE_URL + "epg_ripper_ALL_SOURCES1.xml.gz"),
    ("Dummy Channels - last resort",
     BASE_URL + "epg_ripper_DUMMY_CHANNELS.xml.gz"),
]


# ---------------------------------------------------------
# DOWNLOAD AND XML HELPERS
# ---------------------------------------------------------

def download_bytes(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT}
    )

    with urllib.request.urlopen(request, timeout=180) as response:
        return response.read()


def parse_xmltv(data):
    """Parse plain XML or gzip-compressed XMLTV data."""

    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)

    return ET.parse(io.BytesIO(data)).getroot()


def clean_text(value):
    if value is None:
        return ""
    return " ".join(value.split())


# ---------------------------------------------------------
# READ MASTER PLAYLIST
# ---------------------------------------------------------

def read_playlist(path):
    if not path.exists():
        raise FileNotFoundError(
            f"Master playlist not found: {path}"
        )

    channels = {}
    adult_ids = set()

    current_group = ""

    with path.open("r", encoding="utf-8-sig") as file:
        for line in file:
            line = line.strip()

            if not line:
                continue

            if line.startswith("#EXTINF:"):
                match = re.search(
                    r'tvg-id="([^"]*)"',
                    line,
                    re.IGNORECASE
                )

                group_match = re.search(
                    r'group-title="([^"]*)"',
                    line,
                    re.IGNORECASE
                )

                tvg_id = match.group(1).strip() if match else ""

                current_group = (
                    group_match.group(1).strip()
                    if group_match else ""
                )

                if tvg_id:
                    channels[tvg_id] = current_group

                    if any(
                        keyword in current_group.upper()
                        for keyword in ADULT_GROUP_KEYWORDS
                    ):
                        adult_ids.add(tvg_id)

    if not channels:
        raise RuntimeError(
            "No tvg-id values were found in the master playlist."
        )

    return channels, adult_ids


# ---------------------------------------------------------
# EPG MERGING
# ---------------------------------------------------------

def merge_source(root, wanted_ids, channel_data, programme_data):
    source_channels = 0
    source_programmes = 0

    for channel in root.findall("channel"):
        channel_id = channel.get("id", "").strip()

        if channel_id not in wanted_ids:
            continue

        if channel_id not in channel_data:
            channel_data[channel_id] = channel
            source_channels += 1

    for programme in root.findall("programme"):
        channel_id = programme.get("channel", "").strip()

        if channel_id not in wanted_ids:
            continue

        start = programme.get("start", "").strip()
        stop = programme.get("stop", "").strip()

        if not start or not stop:
            continue

        # Avoid duplicate programme entries.
        key = (channel_id, start, stop)

        if key not in programme_data:
            programme_data[key] = programme
            source_programmes += 1

    return source_channels, source_programmes


# ---------------------------------------------------------
# ADULT PLACEHOLDER SCHEDULE
# ---------------------------------------------------------

def make_adult_placeholder(channel_id, start, stop):
    programme = ET.Element(
        "programme",
        {
            "channel": channel_id,
            "start": start.strftime("%Y%m%d%H%M%S +0000"),
            "stop": stop.strftime("%Y%m%d%H%M%S +0000"),
        }
    )

    title = ET.SubElement(
        programme,
        "title",
        {"lang": "en"}
    )
    title.text = "Adult 18+ Programming"

    description = ET.SubElement(
        programme,
        "desc",
        {"lang": "en"}
    )
    description.text = (
        "Adult entertainment channel. "
        "Detailed programme schedule is not available."
    )

    return programme


def add_adult_placeholders(
    adult_ids,
    channel_data,
    programme_data
):
    now = datetime.now(timezone.utc)
    start_day = now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    )

    added = 0

    for channel_id in adult_ids:
        if channel_id not in channel_data:
            continue

        has_real_schedule = any(
            key[0] == channel_id
            for key in programme_data
        )

        if has_real_schedule:
            continue

        for day in range(14):
            start = start_day + timedelta(days=day)
            stop = start + timedelta(days=1)

            programme = make_adult_placeholder(
                channel_id,
                start,
                stop
            )

            key = (
                channel_id,
                programme.get("start"),
                programme.get("stop")
            )

            if key not in programme_data:
                programme_data[key] = programme
                added += 1

    return added


# ---------------------------------------------------------
# VALIDATION
# ---------------------------------------------------------

def validate_output(
    wanted_ids,
    channel_data,
    programme_data,
    adult_ids
):
    missing_channels = sorted(
        wanted_ids - set(channel_data.keys())
    )

    scheduled_ids = {
        key[0] for key in programme_data
    }

    missing_schedules = sorted(
        wanted_ids - scheduled_ids
    )

    # Adult channels may have placeholders only when a channel
    # definition was successfully found.
    missing_non_adult_schedules = [
        channel_id
        for channel_id in missing_schedules
        if channel_id not in adult_ids
    ]

    if missing_channels:
        raise RuntimeError(
            "Missing EPG channel definitions for "
            f"{len(missing_channels)} playlist IDs. "
            f"Examples: {missing_channels[:20]}"
        )

    if missing_non_adult_schedules:
        raise RuntimeError(
            "Missing programme schedules for "
            f"{len(missing_non_adult_schedules)} non-adult IDs. "
            f"Examples: {missing_non_adult_schedules[:20]}"
        )

    if not programme_data:
        raise RuntimeError("No programme data was collected.")

    return len(missing_schedules)


# ---------------------------------------------------------
# WRITE OUTPUT
# ---------------------------------------------------------

def write_epg(channel_data, programme_data):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "B&D Premium Entertainment",
            "generator-info-url": (
                "https://github.com/DonRQ/BD-Premium-Entertainment"
            )
        }
    )

    for channel_id in sorted(channel_data):
        tv.append(channel_data[channel_id])

    sorted_programmes = sorted(
        programme_data.values(),
        key=lambda item: (
            item.get("channel", ""),
            item.get("start", "")
        )
    )

    for programme in sorted_programmes:
        tv.append(programme)

    xml_data = ET.tostring(
        tv,
        encoding="utf-8",
        xml_declaration=True
    )

    temporary_file = OUTPUT_FILE.with_suffix(
        OUTPUT_FILE.suffix + ".tmp"
    )

    with gzip.open(temporary_file, "wb", compresslevel=6) as file:
        file.write(xml_data)

    # Only replace the final output after successful writing.
    temporary_file.replace(OUTPUT_FILE)

    return len(xml_data)


# ---------------------------------------------------------
# REPORT
# ---------------------------------------------------------

def write_report(
    playlist_count,
    adult_count,
    source_results,
    channel_count,
    programme_count,
    placeholder_count,
    xml_size
):
    lines = [
        "B&D PREMIUM ENTERTAINMENT - EPG REFRESH REPORT",
        "=" * 55,
        f"Refresh time UTC: {datetime.now(timezone.utc).isoformat()}",
        "",
        f"Master playlist IDs: {playlist_count}",
        f"Adult XXX IDs: {adult_count}",
        f"EPG channel definitions: {channel_count}",
        f"Programme entries: {programme_count}",
        f"Adult placeholder entries added: {placeholder_count}",
        f"Uncompressed XML size: {xml_size:,} bytes",
        "",
        "SOURCE RESULTS",
        "-" * 55,
    ]

    for name, status, channels, programmes in source_results:
        lines.append(
            f"{name}: {status} | "
            f"Channels: {channels} | "
            f"Programmes: {programmes}"
        )

    lines.extend([
        "",
        "VALIDATION",
        "-" * 55,
        "All playlist channel IDs have channel definitions.",
        "All non-adult playlist IDs have programme schedules.",
        "Adult channels without genuine EPG data receive placeholders.",
        "Output was written only after validation.",
        "",
        "STATUS: SUCCESS",
    ])

    REPORT_FILE.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8"
    )


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main():
    print("Starting B&D Premium Entertainment EPG refresh...")

    playlist_channels, adult_ids = read_playlist(PLAYLIST)

    wanted_ids = set(playlist_channels.keys())

    print(f"Playlist IDs found: {len(wanted_ids)}")
    print(f"Adult XXX IDs found: {len(adult_ids)}")

    channel_data = {}
    programme_data = {}
    source_results = []

    # Download and merge primary EPG sources.
    for name, url in SOURCES:
        try:
            print(f"Downloading: {name}")

            data = download_bytes(url)
            root = parse_xmltv(data)

            channels, programmes = merge_source(
                root,
                wanted_ids,
                channel_data,
                programme_data
            )

            source_results.append(
                (name, "OK", channels, programmes)
            )

            print(
                f"  Added {channels} channels and "
                f"{programmes} programmes."
            )

        except Exception as error:
            source_results.append(
                (name, f"FAILED: {error}", 0, 0)
            )

            print(f"  Source unavailable: {error}")

    # Merge the enhanced baseline after live sources.
    try:
        print("Downloading enhanced baseline EPG...")

        data = download_bytes(BASELINE_URL)
        root = parse_xmltv(data)

        channels, programmes = merge_source(
            root,
            wanted_ids,
            channel_data,
            programme_data
        )

        source_results.append(
            ("Enhanced baseline", "OK", channels, programmes)
        )

        print(
            f"  Baseline added {channels} channels and "
            f"{programmes} programmes."
        )

    except Exception as error:
        source_results.append(
            ("Enhanced baseline", f"FAILED: {error}", 0, 0)
        )

        print(f"Baseline unavailable: {error}")

    # Add placeholders only for adult channels with no
    # genuine programme data.
    placeholder_count = add_adult_placeholders(
        adult_ids,
        channel_data,
        programme_data
    )

    print(
        f"Adult placeholder entries added: {placeholder_count}"
    )

    # Validate before creating or replacing the output file.
    missing_schedule_count = validate_output(
        wanted_ids,
        channel_data,
        programme_data,
        adult_ids
    )

    xml_size = write_epg(
        channel_data,
        programme_data
    )

    write_report(
        len(wanted_ids),
        len(adult_ids),
        source_results,
        len(channel_data),
        len(programme_data),
        placeholder_count,
        xml_size
    )

    print("")
    print("EPG REFRESH SUCCESSFUL")
    print(f"Output: {OUTPUT_FILE}")
    print(f"Report: {REPORT_FILE}")
    print(f"Channels: {len(channel_data)}")
    print(f"Programmes: {len(programme_data)}")
    print(f"Unscheduled IDs: {missing_schedule_count}")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"\nEPG REFRESH FAILED: {error}", file=sys.stderr)
        sys.exit(1)
