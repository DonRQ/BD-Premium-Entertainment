import gzip
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLAYLIST = Path("BD_Premium_Entertainment_Final.m3u")
SOURCE_URL = "https://epgshare01.online/epgshare01/epg_ripper_ALL_SOURCES1.xml.gz"

OUTPUT = Path("dist/BD_Premium_Entertainment_EPG.xml.gz")
REPORT = Path("dist/epg-update-report.txt")


def get_channel_ids():
    ids = set()
    adult_ids = set()

    with PLAYLIST.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not line.startswith("#EXTINF"):
                continue

            match = re.search(r'tvg-id="([^"]+)"', line)
            if not match:
                continue

            channel_id = match.group(1).strip()
            if not channel_id:
                continue

            ids.add(channel_id)

            group = re.search(r'group-title="([^"]*)"', line)
            if group and "adult" in group.group(1).lower():
                adult_ids.add(channel_id)

    if not ids:
        raise RuntimeError("No tvg-id values found in playlist")

    return ids, adult_ids


def main():
    if not PLAYLIST.exists():
        raise FileNotFoundError(f"Playlist not found: {PLAYLIST}")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    wanted, adult_ids = get_channel_ids()

    source = Path("dist/source.xml.gz")
    request = urllib.request.Request(
        SOURCE_URL,
        headers={"User-Agent": "BD-EPG-Refresh/1.0"}
    )

    print("Downloading EPG source...")
    with urllib.request.urlopen(request, timeout=180) as response:
        with source.open("wb") as target:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                target.write(chunk)

    print("Processing XMLTV source...")
    root = ET.Element("tv")
    found = set()
    programme_count = 0

    with gzip.open(source, "rb") as stream:
        for event, element in ET.iterparse(stream, events=("end",)):
            if element.tag == "channel":
                channel_id = element.get("id")
                if channel_id in wanted:
                    root.append(element)
                    found.add(channel_id)

            elif element.tag == "programme":
                channel_id = element.get("channel")
                if channel_id in found:
                    root.append(element)
                    programme_count += 1

            element.clear()

    missing = wanted - found
    now = datetime.now(timezone.utc)

    # Add generic listings only for unmatched adult channels.
    placeholders = 0
    for channel_id in sorted(missing & adult_ids):
        ET.SubElement(root, "channel", {"id": channel_id})
        for day in range(14):
            start = now + timedelta(days=day)
            end = start + timedelta(days=1)
            ET.SubElement(
                root,
                "programme",
                {
                    "start": start.strftime("%Y%m%d%H%M%S +0000"),
                    "stop": end.strftime("%Y%m%d%H%M%S +0000"),
                    "channel": channel_id,
                },
            )
            placeholders += 1

    # Require a useful result before publishing.
    if not found:
        raise RuntimeError("No playlist channels matched the EPG source")

    temp = OUTPUT.with_suffix(".tmp.gz")
    with gzip.open(temp, "wb") as output:
        ET.ElementTree(root).write(
            output,
            encoding="utf-8",
            xml_declaration=True,
        )

    temp.replace(OUTPUT)
    source.unlink(missing_ok=True)

    REPORT.write_text(
        "B&D EPG refresh report\n"
        f"Playlist channels: {len(wanted)}\n"
        f"Channels with source data: {len(found)}\n"
        f"Unmatched channels: {len(missing)}\n"
        f"Adult placeholder channels: {len(missing & adult_ids)}\n"
        f"Placeholder listings: {placeholders}\n"
        f"Programme records: {programme_count}\n"
        f"Updated: {now.isoformat()}\n",
        encoding="utf-8",
    )

    print(REPORT.read_text(encoding="utf-8"))
    print("EPG refresh completed.")


if __name__ == "__main__":
    main()
