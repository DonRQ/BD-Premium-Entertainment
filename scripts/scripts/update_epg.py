import gzip
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

PLAYLIST = "BD_Premium_Entertainment_Final.m3u"
EPG_URL = "https://epgshare01.online/epgshare01/epg_ripper_ALL_SOURCES1.xml.gz"
OUTPUT = "dist/BD_Premium_Entertainment_EPG.xml.gz"

def get_playlist_ids():
    ids = set()
    adult_ids = set()

    with open(PLAYLIST, encoding="utf-8", errors="replace") as file:
        for line in file:
            if not line.startswith("#EXTINF"):
                continue

            match = re.search(r'tvg-id="([^"]+)"', line, re.I)
            group = re.search(r'group-title="([^"]+)"', line, re.I)

            if match:
                channel_id = match.group(1).strip()
                ids.add(channel_id)

                if group and re.search(r"adult|xxx|18\+", group.group(1), re.I):
                    adult_ids.add(channel_id)

    if not ids:
        raise ValueError("No channel IDs found in playlist.")

    return ids, adult_ids

def download_epg():
    request = urllib.request.Request(
        EPG_URL,
        headers={"User-Agent": "BD-Premium-Entertainment"}
    )

    with urllib.request.urlopen(request, timeout=180) as response:
        data = response.read()

    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)

    return ET.fromstring(data)

def main():
    ids, adult_ids = get_playlist_ids()
    source = download_epg()

    if source.tag != "tv":
        raise ValueError("Invalid XMLTV source.")

    output = ET.Element("tv", source.attrib)
    channels = set()
    scheduled = set()

    for channel in source.findall("channel"):
        cid = channel.get("id")
        if cid in ids:
            output.append(channel)
            channels.add(cid)

    for programme in source.findall("programme"):
        cid = programme.get("channel")
        if cid in channels:
            output.append(programme)
            scheduled.add(cid)

    now = datetime.now(timezone.utc).replace(
        minute=0, second=0, microsecond=0
    )

    placeholders = 0

    for cid in sorted(adult_ids - scheduled):
        if cid not in channels:
            channel = ET.SubElement(output, "channel", {"id": cid})
            ET.SubElement(channel, "display-name").text = "Adult 18+ Programming"
            channels.add(cid)

        for hours in range(0, 336, 6):
            start = now + timedelta(hours=hours)
            stop = start + timedelta(hours=6)

            programme = ET.SubElement(output, "programme", {
                "start": start.strftime("%Y%m%d%H%M%S +0000"),
                "stop": stop.strftime("%Y%m%d%H%M%S +0000"),
                "channel": cid
            })

            ET.SubElement(programme, "title", {"lang": "en"}).text = (
                "Adult 18+ Programming"
            )

            ET.SubElement(programme, "desc", {"lang": "en"}).text = (
                "Adult entertainment channel. Detailed programme schedule is unavailable."
            )

            placeholders += 1

    programmes = output.findall("programme")

    if not channels or not programmes:
        raise ValueError("EPG validation failed: empty output.")

    if any(p.get("channel") not in channels for p in programmes):
        raise ValueError("EPG validation failed: missing channel reference.")

    os.makedirs("dist", exist_ok=True)

    with gzip.open(OUTPUT, "wb", compresslevel=6) as file:
        file.write(ET.tostring(
            output,
            encoding="utf-8",
            xml_declaration=True
        ))

    with gzip.open(OUTPUT, "rb") as file:
        ET.parse(file)

    with open("dist/epg-update-report.txt", "w") as report:
        report.write("B&D EPG refresh successful\n")
        report.write(f"Playlist IDs: {len(ids)}\n")
        report.write(f"Channel definitions: {len(channels)}\n")
        report.write(f"Programmes: {len(programmes)}\n")
        report.write(f"Adult placeholders: {placeholders}\n")
        report.write("XML validation: PASS\n")

    print("B&D EPG refresh completed successfully.")

if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"EPG refresh failed: {error}", file=sys.stderr)
        raise
