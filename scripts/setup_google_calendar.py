#!/usr/bin/env python3
"""
setup_google_calendar.py
One-time setup script to create the "City General Hospital" calendar in Google Calendar
and print its Calendar ID.

Usage
-----
  python scripts/setup_google_calendar.py

Prerequisites
-------------
1. Go to Google Cloud Console (https://console.cloud.google.com)
2. Create or select a project
3. Enable the "Google Calendar API" for that project
4. Go to IAM & Admin → Service Accounts → Create Service Account
5. Download the JSON key and save it as `credentials.json` in the project root
6. Run this script — it will:
     a. Create a new calendar called "City General Hospital Appointments"
     b. Print the Calendar ID
7. Copy the printed Calendar ID and set it as GOOGLE_CALENDAR_ID in your .env file

Note: The calendar is created under the service account's Google Workspace.
If you want it visible in your own Google Calendar UI, share it with your personal
Google account (the script prints a reminder to do this).
"""

import os
import sys

# Make sure we can import app.config from the project root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.calendar_service import get_calendar_service


CALENDAR_NAME = "City General Hospital Appointments"
CALENDAR_DESCRIPTION = (
    "Official appointment calendar for City General Hospital. "
    "Managed by the AI Voice Receptionist system."
)
CALENDAR_TIMEZONE = "UTC"


def create_hospital_calendar() -> str:
    """
    Create the hospital calendar and return its ID.
    If a calendar with the same name already exists, returns that one's ID instead.
    """
    service = get_calendar_service()

    # Check if calendar already exists to avoid duplicates
    existing = service.calendarList().list().execute()
    for cal in existing.get("items", []):
        if cal.get("summary") == CALENDAR_NAME:
            print(f"\n✅ Calendar '{CALENDAR_NAME}' already exists.")
            return cal["id"]

    # Create it
    calendar_body = {
        "summary": CALENDAR_NAME,
        "description": CALENDAR_DESCRIPTION,
        "timeZone": CALENDAR_TIMEZONE,
    }
    created = service.calendars().insert(body=calendar_body).execute()
    return created["id"]


def main():
    print("=" * 60)
    print("  City General Hospital — Google Calendar Setup")
    print("=" * 60)

    # Check credentials file
    creds_path = os.environ.get("GOOGLE_CREDENTIALS_FILE", "credentials.json")
    if not os.path.isabs(creds_path):
        creds_path = os.path.join(os.getcwd(), creds_path)

    if not os.path.exists(creds_path):
        print(f"\n❌ credentials.json not found at: {creds_path}")
        print("\nTo fix this:")
        print("  1. Go to https://console.cloud.google.com")
        print("  2. Enable the Google Calendar API")
        print("  3. Create a Service Account under IAM & Admin → Service Accounts")
        print("  4. Generate and download a JSON key")
        print("  5. Save it as `credentials.json` in the project root")
        sys.exit(1)

    print(f"\n✓ Found credentials file: {creds_path}")
    print(f"  Creating calendar: '{CALENDAR_NAME}' ...")

    try:
        calendar_id = create_hospital_calendar()
    except Exception as exc:
        print(f"\n❌ Failed to create calendar: {exc}")
        print("\nCommon causes:")
        print("  - Google Calendar API not enabled for your project")
        print("  - Service account key is invalid or expired")
        print("  - Missing required scope in the service account")
        sys.exit(1)

    print(f"\n✅ Success! Calendar created.")
    print("\n" + "=" * 60)
    print("  NEXT STEPS")
    print("=" * 60)
    print(f"\n1. Copy this Calendar ID:\n")
    print(f"   {calendar_id}\n")
    print(f"2. Open your .env file and set:\n")
    print(f"   GOOGLE_CALENDAR_ID={calendar_id}\n")
    print("3. (Optional) Share the calendar with your Google account so you")
    print("   can view it in Google Calendar UI:")
    print(f"   → Open Google Calendar → Other Calendars → Subscribe to calendar")
    print(f"   → Enter the Calendar ID above\n")
    print("   OR share the service account email with edit access to the calendar.")
    print("\nSetup complete! Restart the server and test with:")
    print('  "What appointments do I have this week?"')
    print("=" * 60)


if __name__ == "__main__":
    main()
