
name: B&D Premium Entertainment - EPG Refresh

run-name: EPG Refresh - ${{ github.event_name }} - Run #${{ github.run_number }}

on:
  workflow_dispatch:

  schedule:
    # GitHub cron uses UTC.
    # 03:00, 11:00 and 19:00 UTC.
    # Edmonton: 8 PM, 4 AM and noon during MST.
    # Daylight saving time shifts these one hour later locally.
    - cron: "0 3,11,19 * * *"

permissions:
  contents: read

concurrency:
  group: bd-epg-refresh
  cancel-in-progress: false

jobs:
  refresh:
    name: Build and Validate B&D EPG
    runs-on: ubuntu-latest
    timeout-minutes: 45

    steps:
      - name: Checkout repository
        uses: actions/checkout@v4
        with:
          persist-credentials: false

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Confirm required files
        run: |
          test -f BD_Premium_Entertainment_MASTER.m3u
          test -f scripts/scripts/update_epg.py
          echo "Master playlist and updater files found."

      - name: Refresh EPG from multiple sources
        run: python scripts/scripts/update_epg.py

      - name: Verify generated EPG
        run: |
          python - <<'PY'
          import gzip
          from pathlib import Path

          epg = Path("dist/BD_Premium_Entertainment_EPG.xml.gz")
          report = Path("dist/epg-update-report.txt")

          if not epg.exists():
              raise SystemExit("ERROR: EPG output was not generated.")

          if epg.stat().st_size < 100_000:
              raise SystemExit("ERROR: EPG output is unexpectedly small.")

          if not report.exists():
              raise SystemExit("ERROR: EPG refresh report is missing.")

          with gzip.open(epg, "rb") as f:
              header = f.read(200)

          if b"<tv" not in header:
              raise SystemExit("ERROR: Output does not look like XMLTV.")

          print(f"EPG file verified: {epg.stat().st_size:,} bytes")
          print("Refresh report verified.")
          PY

      - name: Add refresh report to job summary
        if: success()
        run: |
          echo "## B&D EPG Refresh Results" >> "$GITHUB_STEP_SUMMARY"
          cat dist/epg-update-report.txt >> "$GITHUB_STEP_SUMMARY"

      - name: Upload validated EPG
        if: success()
        uses: actions/upload-artifact@v4
        with:
          name: BD-Premium-Entertainment-EPG-${{ github.run_number }}
          path: |
            dist/BD_Premium_Entertainment_EPG.xml.gz
            dist/epg-update-report.txt
          if-no-files-found: error
          retention-days: 14

      - name: Upload diagnostic report if available
        if: failure()
        uses: actions/upload-artifact@v4
        with:
          name: BD-EPG-Diagnostic-${{ github.run_number }}
          path: dist/epg-update-report.txt
          if-no-files-found: ignore
          retention-days: 7
