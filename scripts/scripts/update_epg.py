
import gzip
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLAYLIST = Path("BD_Premium_Entertainment_Final.m3u")
SOURCE_URL = "https://epgshare01.online/epgshare01/epg_ripper_ALL_SOURCES1.xml.gz"

OUTPUT = Path("dist/BD_Premium_Entertainment_EPG.xml.gz")
REPORT = Path("dist/epg-update-report.txt")

MIN_REGULAR_COVERAGE = 0.50


def get_channel_ids():
    ids = set()
    adult_ids = set()

    with PLAYLIST.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not line.startswith("#EXTINF"):
                continue

            match = re.search(r'tvg-id="([^"]*)"', line)
            if not match or not match.group(1).strip():
                continue

            channel_id = match.group(1).strip()
            ids.add(channel_id)

            group = re.search(
                r'group-title="([^"]*)"', line, re.IGNORECASE
            )
            group_name = group.group(1).lower() if group else ""
            channel_name = line.rsplit(",", 1)[-1].lower()

            if re.search(
                r"adult|xxx|18\s*\+", group_name + " " + channel_name
            ):
                adult_ids.add(channel_id)

    if not ids:
        raise RuntimeError("No tvg-id values found in playlist")

    return ids, adult_ids


def download_source(destination):
    request = urllib.request.Request(
        SOURCE_URL,
        headers={"User-Agent": "BD-EPG-Refresh/2.0"}
    )

    print("Downloading EPG source...")

    with urllib.request.urlopen(request, timeout=240) as response:
        with destination.open("wb") as target:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                target.write(chunk)

    if destination.stat().st_size < 100_000:
        raise RuntimeError("Downloaded EPG source is unexpectedly small")


def process_source(source, temporary, wanted):
    found = set()
    programme_count = 0
    seen_channels = set()

    with gzip.open(source, "rb") as input_stream:
        with gzip.open(temporary, "wb") as output:
            output.write(
                b'<?xml version="1.0" encoding="UTF-8"?>\n<tv>\n'
            )

            depth = 0

            for event, element in ET.iterparse(
                input_stream, events=("start", "end")
            ):
                if event == "start":
                    depth += 1
                    continue

                if depth == 2:
                    if element.tag == "channel":
                        channel_id = element.get("id")

                        if (
                            channel_id in wanted
                            and channel_id not in seen_channels
                        ):
                            output.write(
                                ET.tostring(element, encoding="utf-8")
                            )
                            output.write(b"\n")
                            seen_channels.add(channel_id)
                            found.add(channel_id)

                    elif element.tag == "programme":
                        channel_id = element.get("channel")

                        if channel_id in wanted:
                            output.write(
                                ET.tostring(element, encoding="utf-8")
                            )
                            output.write(b"\n")
                            programme_count += 1

                    element.clear()

                depth -= 1

            output.write(b"</tv>\n")

    return found, programme_count


def add_adult_placeholders(path, missing_adult):
    if not missing_adult:
        return 0

    now = datetime.now(timezone.utc)
    channel_xml = bytearray()
    programme_xml = bytearray()
    placeholder_count = 0

    for channel_id in sorted(missing_adult):
        escaped_id = (
            channel_id.replace("&", "&amp;")
            .replace('"', "&quot;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

        channel_xml.extend(
            (
                f'<channel id="{escaped_id}">'
                '<display-name>Adult 18+ Programming</display-name>'
                '</channel>\n'
            ).encode("utf-8")
        )

        for day in range(14):
            start = (
                now + timedelta(days=day)
            ).replace(hour=0, minute=0, second=0, microsecond=0)

            stop = start + timedelta(days=1)

            programme_xml.extend(
                (
                    f'<programme start="{start:%Y%m%d%H%M%S} +0000" '
                    f'stop="{stop:%Y%m%d%H%M%S} +0000" '
                    f'channel="{escaped_id}">'
                    '<title>Adult 18+ Programming</title>'
                    '<desc>Adult entertainment channel. '
                    'Detailed programme schedule is not available.</desc>'
                    '</programme>\n'
                ).encode("utf-8")
            )

            placeholder_count += 1

    with gzip.open(path, "rb") as f:
        original = f.read()

    first_programme = original.find(b"<programme")

    if first_programme == -1:
        insertion_point = original.find(b"</tv>")
    else:
        insertion_point = first_programme

    if insertion_point == -1:
        raise RuntimeError("Invalid XMLTV output")

    updated = (
        original[:insertion_point]
        + bytes(channel_xml)
        + original[insertion_point:]
    )

    updated = updated.replace(
        b"</tv>",
        bytes(programme_xml) + b"</tv>",
        1
    )

    with gzip.open(path, "wb") as f:
        f.write(updated)

    return placeholder_count


def validate_output(path):
    with gzip.open(path, "rb") as f:
        root = ET.parse(f).getroot()

    if root.tag != "tv":
        raise RuntimeError("Invalid XMLTV root element")

    channel_ids = {
        channel.get("id")
        for channel in root.findall("channel")
        if channel.get("id")
    }

    if not channel_ids:
        raise RuntimeError("No channel definitions found")

    programmes = root.findall("programme")

    if not programmes:
        raise RuntimeError("No programme records found")

    broken = {
        p.get("channel")
        for p in programmes
        if p.get("channel") not in channel_ids
    }

    if broken:
        raise RuntimeError(
            "Programme records reference undefined channels: "
            + ", ".join(sorted(str(x) for x in broken)[:10])
        )

    return len(channel_ids), len(programmes)


def main():
    if not PLAYLIST.exists():
        raise FileNotFoundError(f"Playlist missing: {PLAYLIST}")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    wanted, adult_ids = get_channel_ids()
    regular_ids = wanted - adult_ids

    source = OUTPUT.parent / "source.xml.gz"
    temporary = OUTPUT.with_name(OUTPUT.name + ".tmp.gz")

    try:
        download_source(source)

        print("Processing XMLTV source...")
        found, source_programmes = process_source(
            source, temporary, wanted
        )

        missing = wanted - found
        missing_adult = missing & adult_ids

        regular_found = len(regular_ids & found)
        coverage = (
            regular_found / len(regular_ids)
            if regular_ids else 1.0
        )

        if coverage < MIN_REGULAR_COVERAGE:
            raise RuntimeError(
                f"Regular channel coverage too low: "
                f"{regular_found}/{len(regular_ids)} "
                f"({coverage:.1%}). Previous output preserved."
            )

        if not found:
            raise RuntimeError("No playlist channels matched the source")

        placeholders = add_adult_placeholders(
            temporary, missing_adult
        )

        total_channels, total_programmes = validate_output(temporary)

        # Only replace the output after successful validation.
        temporary.replace(OUTPUT)

        report = (
            "B&D EPG REFRESH REPORT\n"
            f"Playlist channel IDs: {len(wanted)}\n"
            f"Adult channel IDs: {len(adult_ids)}\n"
            f"Regular channel IDs: {len(regular_ids)}\n"
            f"Regular source coverage: {regular_found}/{len(regular_ids)} "
            f"({coverage:.1%})\n"
            f"Source channel definitions: {len(found)}\n"
            f"Source programme records: {source_programmes}\n"
            f"Adult placeholder channels: {len(missing_adult)}\n"
            f"Adult placeholder listings: {placeholders}\n"
            f"Final channel definitions: {total_channels}\n"
            f"Final programme records: {total_programmes}\n"
            f"Unmatched non-adult channels: {len(missing - adult_ids)}\n"
            f"Updated: {datetime.now(timezone.utc).isoformat()}\n"
            "VALIDATION: PASSED\n"
        )

        REPORT.write_text(report, encoding="utf-8")
        print(report)

    finally:
        source.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
