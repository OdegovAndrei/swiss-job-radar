"""Read live search settings using the runner's Google credentials."""

import re
from urllib.parse import quote

from criteria import profiles_from_rows


READ_ONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
PROFILE_RANGE = "'Profiles'!A:C"


class ProfileSheetError(RuntimeError):
    pass


def request_values(url):
    try:
        from google.auth import default
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import AuthorizedSession
        from requests.exceptions import RequestException
    except ImportError as error:
        raise ProfileSheetError("Install google-auth[requests] to use Google Sheets.") from error

    try:
        credentials, _ = default(scopes=[READ_ONLY_SCOPE])
        with AuthorizedSession(credentials) as session:
            response = session.get(url, params={"valueRenderOption": "FORMATTED_VALUE"}, timeout=15)
            response.raise_for_status()
            return response.json()
    except GoogleAuthError as error:
        raise ProfileSheetError("The runtime does not have valid Google credentials for the profiles sheet.") from error
    except RequestException as error:
        response = error.response
        if response is not None and response.status_code in (401, 403):
            raise ProfileSheetError("Google Sheets denied access to profiles. Verify read permission.") from error
        raise ProfileSheetError("Failed to load settings from Google Sheets.") from error


def read_live_profiles(spreadsheet_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", spreadsheet_id):
        raise ProfileSheetError("Provide a valid Google Sheets spreadsheet ID.")
    addr = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{quote(PROFILE_RANGE, safe='')}"
    data = request_values(addr)
    if not isinstance(data, dict) or not isinstance(data.get("values"), list):
        raise ProfileSheetError("Google Sheets did not return a 'Profiles' tab with settings.")
    return profiles_from_rows(data["values"])
