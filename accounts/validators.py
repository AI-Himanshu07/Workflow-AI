
import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat


def normalize_phone_number(value, default_region="IN"):
    """
    Validate a phone number and return it in international E.164 format.
    Indian national numbers are validated using India's numbering rules.
    International numbers should include their + country code.
    """
    value = (value or "").strip()

    if not value:
        return ""

    try:
        region = None if value.startswith("+") else default_region
        number = phonenumbers.parse(value, region)

        if not phonenumbers.is_valid_number(number):
            raise ValueError(
                "Please enter a valid phone number with the correct country code."
            )

        return phonenumbers.format_number(number, PhoneNumberFormat.E164)

    except NumberParseException:
        raise ValueError(
            "Invalid phone number. Please include the correct country code."
        )
