#!/usr/bin/env python3
"""
B&D Premium Entertainment
Automated XMLTV EPG updater
- Reads the B&D master playlist.
- Downloads and merges multiple EPG sources.
- Preserves existing source priority.
- Adds missing channel definitions.
- Adds placeholder listings where schedules are unavailable.
- Validates and writes a compressed XMLTV file.
- Produces a diagnostic report.
"""
import gzip
import io
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------
BASE_URL = "https://epgshare01.online/epgshare01/"
PLAYLIST = Path("BD_Premium_Entertainment_MASTER.m3u")
BASELINE_URL = (
    "https://raw.githubusercontent.com/DonRQ/"
    "BD-Premium-Entertainment/main/"
    "BD_Premium_Entertainment_Final_EPG_Enhanced.xml.gz"
)
OUTPUT_DIR = Path("dist")
OUTPUT_FILE = OUTPUT_DIR / "BD_Premium_Entertainment_EPG.xml.gz"
REPORT_FILE = OUTPUT_DIR / "epg-update-report.txt"
USER_AGENT = "BD-Premium-Entertainment-EPG/2.0"
CONNECT_TIMEOUT = 20
READ_TIMEOUT = 45
MAX_DOWNLOAD_BYTES = 750 * 1024 * 1024
PLACEHOLDER_DAYS = 7
# --------------------------------------------------
# EPG SOURCES
# Order matters: earlier sources have priority.
# --------------------------------------------------
SOURCES = [
    ("Canada", "epg_ripper_CA2.xml.gz"),
    ("USA", "epg_ripper_US2.xml.gz"),
    ("US Locals", "epg_ripper_US_LOCALS1.xml.gz"),
    ("US Sports", "epg_ripper_US_SPORTS1.xml.gz"),
    ("SSPORTPLUS", "epg_ripper_SSPORTPLUS1.xml.gz"),
    ("THESPORTPLUS", "epg_ripper_THESPORTPLUS1.xml.gz"),
    ("FanDuel", "epg_ripper_FANDUEL1.xml.gz"),
    ("Sportklub", "epg_ripper_SPORTKLUB1.xml.gz"),
    ("UK", "epg_ripper_UK1.xml.gz"),
    ("Ireland", "epg_ripper_IE1.xml.gz"),
    ("Australia", "epg_ripper_AU1.xml.gz"),
    ("New Zealand", "epg_ripper_NZ1.xml.gz"),
    ("MusicBox", "epg_ripper_MUSICBOX1.xml.gz"),
    ("Plex", "epg_ripper_PLEX1.xml.gz"),
    ("All Sources", "epg_ripper_ALL_SOURCES1.xml.gz"),
    ("Dummy Channels", "epg_ripper_DUMMY_CHANNELS.xml.gz"),
]
# --------------------------------------------------
# GLOBAL DATA
# --------------------------------------------------
channels = {}
programmes = {}
playlist_ids = {}
adult_ids = set()
seen_programmes = set()
report = []
source_results = []
stats = defaultdict(int)
# --------------------------------------------------
# LOGGING
# --------------------------------------------------
def log(message):
    print(message, flush=True)
    report.append(str(message))
# --------------------------------------------------
# DOWNLOAD
# --------------------------------------------------
def download_bytes(url, description):
    log(f"Downloading: {description}")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT}
    )
    start = time.monotonic()
    data = bytearray()
    try:
        with urllib.request.urlopen(
            request,
            timeout=CONNECT_TIMEOUT
        ) as response:
            while True:
                if time.monotonic() - start > READ_TIMEOUT:
                    raise TimeoutError(
                        f"Download exceeded {READ_TIMEOUT} seconds"
                    )
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > MAX_DOWNLOAD_BYTES:
                    raise ValueError(
                        "Download exceeded maximum permitted size"
                    )
        if not data:
            raise ValueError("Downloaded file was empty")
        log(
            f"Downloaded {description}: "
            f"{len(data):,} bytes"
        )
        return bytes(data)
    except Exception as exc:
        raise RuntimeError(
            f"Download failed for {description}: {exc}"
        ) from exc
# --------------------------------------------------
# XML PARSING
# --------------------------------------------------
def parse_xmltv(data):
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    root = ET.fromstring(data)
    if root.tag != "tv":
        raise ValueError("Downloaded XML is not XMLTV format")
    return root
# --------------------------------------------------
# PLAYLIST READER
# --------------------------------------------------
def read_playlist():
    if not PLAYLIST.exists():
        raise FileNotFoundError(
            f"Playlist not found: {PLAYLIST}"
        )
    log(f"Reading playlist: {PLAYLIST}")
    current_group = ""
    with PLAYLIST.open(
        "r",
        encoding="utf-8",
        errors="replace"
    ) as file:
        for line in file:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#EXTINF:"):
                current_group = ""
                if 'group-title="' in line:
                    current_group = (
                        line.split('group-title="', 1)[1]
                        .split('"', 1)[0]
                    )
                tvg_id = ""
                if 'tvg-id="' in line:
                    tvg_id = (
                        line.split('tvg-id="', 1)[1]
                        .split('"', 1)[0]
                    )
                if tvg_id:
                    playlist_ids[tvg_id] = current_group
                    group_upper = current_group.upper()
                    if (
                        "ADULT" in group_upper
                        or "XXX" in group_upper
                    ):
                        adult_ids.add(tvg_id)
    log(f"Playlist EPG IDs found: {len(playlist_ids):,}")
    log(f"Adult channel IDs found: {len(adult_ids):,}")
# --------------------------------------------------
# MERGE XMLTV SOURCE
# --------------------------------------------------
def merge_source(root, source_name):
    added_channels = 0
    added_programmes = 0
    for element in root:
        if element.tag == "channel":
            channel_id = element.get("id")
            if not channel_id:
                continue
            if channel_id not in playlist_ids:
                continue
            if channel_id not in channels:
                channels[channel_id] = element
                added_channels += 1
        elif element.tag == "programme":
            channel_id = element.get("channel")
            if not channel_id:
                continue
            if channel_id not in playlist_ids:
                continue
            start = element.get("start", "")
            stop = element.get("stop", "")
            if not start or not stop:
                continue
            key = (channel_id, start, stop)
            if key in seen_programmes:
                continue
            seen_programmes.add(key)
            programmes.setdefault(
                channel_id, []
            ).append(element)
            added_programmes += 1
    log(
        f"{source_name}: "
        f"{added_channels:,} channels, "
        f"{added_programmes:,} programmes added"
    )
    return added_channels, added_programmes
# --------------------------------------------------
# CHANNEL DEFINITIONS
# --------------------------------------------------
def add_missing_channel_definitions():
    added = 0
    for channel_id in playlist_ids:
        if channel_id in channels:
            continue
        channel = ET.Element(
            "channel",
            {"id": channel_id}
        )
        display_name = ET.SubElement(
            channel,
            "display-name"
        )
        display_name.text = channel_id
        channels[channel_id] = channel
        added += 1
    log(
        f"Missing channel definitions created: {added:,}"
    )
# --------------------------------------------------
# PLACEHOLDER PROGRAMMES
# --------------------------------------------------
def parse_xmltv_date(value):
    try:
        return datetime.strptime(
            value[:14],
            "%Y%m%d%H%M%S"
        ).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
def add_placeholders():
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=PLACEHOLDER_DAYS)
    added = 0
    for channel_id in playlist_ids:
        channel_programmes = programmes.get(
            channel_id, []
        )
        has_upcoming_schedule = False
        for programme in channel_programmes:
            stop = parse_xmltv_date(
                programme.get("stop", "")
            )
            if stop and stop > now:
                has_upcoming_schedule = True
                break
        if has_upcoming_schedule:
            continue
        is_adult = channel_id in adult_ids
        if is_adult:
            title = "Adult 18+ Programming"
            description = (
                "Adult entertainment channel. "
                "Detailed programme schedule is not available."
            )
        else:
            title = "No EPG data available"
            description = (
                "Programme schedule is currently unavailable "
                "for this channel."
            )
        start_text = now.strftime("%Y%m%d%H%M%S +0000")
        end_text = end.strftime("%Y%m%d%H%M%S +0000")
        programme = ET.Element(
            "programme",
            {
                "start": start_text,
                "stop": end_text,
                "channel": channel_id,
            }
        )
        title_element = ET.SubElement(
            programme,
            "title",
            {"lang": "en"}
        )
        title_element.text = title
        description_element = ET.SubElement(
            programme,
            "desc",
            {"lang": "en"}
        )
        description_element.text = description
        programmes.setdefault(
            channel_id, []
        ).append(programme)
        added += 1
    log(f"Placeholder schedules added: {added:,}")
# --------------------------------------------------
# VALIDATION
# --------------------------------------------------
def validate_output():
    missing_channels = []
    missing_schedules = []
    for channel_id in playlist_ids:
        if channel_id not in channels:
            missing_channels.append(channel_id)
        if not programmes.get(channel_id):
            missing_schedules.append(channel_id)
    if missing_channels:
        raise ValueError(
            f"{len(missing_channels)} channel definitions missing"
        )
    if missing_schedules:
        raise ValueError(
            f"{len(missing_schedules)} channel schedules missing"
        )
    total_programmes = sum(
        len(items) for items in programmes.values()
    )
    log("VALIDATION PASSED")
    log(f"Channels: {len(channels):,}")
    log(f"Programmes: {total_programmes:,}")
    return total_programmes
# --------------------------------------------------
# WRITE XMLTV OUTPUT
# --------------------------------------------------
def write_output():
    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )
    root = ET.Element("tv")
    for channel_id in sorted(channels):
        root.append(channels[channel_id])
    for channel_id in sorted(programmes):
        for programme in sorted(
            programmes[channel_id],
            key=lambda item: item.get("start", "")
        ):
            root.append(programme)
    temporary_file = OUTPUT_FILE.with_suffix(
        ".xml.gz.tmp"
    )
    with gzip.open(
        temporary_file,
        "wb",
        compresslevel=6
    ) as file:
        tree = ET.ElementTree(root)
        xml_data = ET.tostring(
            tree.getroot(),
            encoding="utf-8",
            xml_declaration=True
        )
        file.write(xml_data)
    temporary_file.replace(OUTPUT_FILE)
    log(
        f"Output written: {OUTPUT_FILE}"
    )
    log(
        f"Compressed size: "
        f"{OUTPUT_FILE.stat().st_size:,} bytes"
    )
# --------------------------------------------------
# WRITE REPORT
# --------------------------------------------------
def write_report():
    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )
    total_programmes = sum(
        len(items) for items in programmes.values()
    )
    report.append("")
    report.append("B&D PREMIUM ENTERTAINMENT")
    report.append("EPG UPDATE SUMMARY")
    report.append("")
    report.append(
        f"Playlist IDs: {len(playlist_ids):,}"
    )
    report.append(
        f"Channel definitions: {len(channels):,}"
    )
    report.append(
        f"Programmes: {total_programmes:,}"
    )
    report.append(
        f"Adult channels: {len(adult_ids):,}"
    )
    report.append("")
    report.append("SOURCE RESULTS")
    for result in source_results:
        report.append(result)
    REPORT_FILE.write_text(
        "\n".join(report),
        encoding="utf-8"
    )
    log(f"Report saved: {REPORT_FILE}")
# --------------------------------------------------
# MAIN
# --------------------------------------------------
def main():
    log("")
    log("========================================")
    log("B&D PREMIUM ENTERTAINMENT EPG REFRESH")
    log("========================================")
    start_time = time.monotonic()
    read_playlist()
    # Process all primary EPG sources.
    for source_name, filename in SOURCES:
        url = BASE_URL + filename
        try:
            data = download_bytes(
                url,
                source_name
            )
            root = parse_xmltv(data)
            channel_count, programme_count = merge_source(
                root,
                source_name
            )
            source_results.append(
                f"SUCCESS: {source_name} - "
                f"{channel_count} channels, "
                f"{programme_count} programmes"
            )
            del root
            del data
        except Exception as exc:
            message = f"WARNING: {source_name}: {exc}"
            log(message)
            source_results.append(message)
    # Process the existing B&D baseline if available.
    log("")
    log("Processing existing B&D baseline...")
    try:
        data = download_bytes(
            BASELINE_URL,
            "B&D baseline"
        )
        root = parse_xmltv(data)
        channel_count, programme_count = merge_source(
            root,
            "B&D baseline"
        )
        source_results.append(
            f"SUCCESS: B&D baseline - "
            f"{channel_count} channels, "
            f"{programme_count} programmes"
        )
        del root
        del data
    except Exception as exc:
        message = f"WARNING: B&D baseline: {exc}"
        log(message)
        source_results.append(message)
    # Complete channel definitions and schedules.
    log("")
    log("Completing channel definitions...")
    add_missing_channel_definitions()
    log("Checking programme coverage...")
    add_placeholders()
    # Validate before publishing.
    log("")
    total_programmes = validate_output()
    write_output()
    elapsed = time.monotonic() - start_time
    log("")
    log("========================================")
    log("EPG REFRESH COMPLETED SUCCESSFULLY")
    log(f"Total programmes: {total_programmes:,}")
    log(f"Runtime: {elapsed:.1f} seconds")
    log("========================================")
    write_report()
if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            f"FATAL ERROR: {exc}",
            file=sys.stderr,
            flush=True
        )
        report.append(f"FATAL ERROR: {exc}")
        OUTPUT_DIR.mkdir(
            parents=True,
            exist_ok=True
        )
        REPORT_FILE.write_text(
            "\n".join(report),
            encoding="utf-8"
        )
        sys.exit(1)
