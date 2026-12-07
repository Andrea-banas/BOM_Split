"""Formátování povolených diagnostických údajů pro webové formuláře."""

from ..core.sourcing_lookup import ALLOWED_SOURCING

_SOURCING_EXPECTED = "One of: " + ", ".join(sorted(ALLOWED_SOURCING))


def input_error(
    reason: str, *, remedy: str, file: str | None = None, sheet: str | None = None,
    cell: str | None = None, row: int | None = None, assembly: str | None = None, item: str | None = None,
    found: object | None = None, expected: object | None = None,
) -> str:
    fields = (
        ("File", file), ("Sheet", sheet), ("Cell", cell), ("Line", row), ("Assembly", assembly),
        ("Item", item), ("Found", found), ("Expected", expected),
    )
    details = " · ".join(f"{label}: {str(value)[:300] or '(blank)'}" for label, value in fields if value is not None)
    return f"{details}. {reason} {remedy}" if details else f"{reason} {remedy}"


def sourcing_form_error(item: str, sourcing: str, material: str, *, filename: str | None = None) -> str:
    problems = []
    if sourcing not in ALLOWED_SOURCING:
        problems.append(input_error("Sourcing is missing or unsupported.", file=filename, item=item,
                                    found=sourcing, expected=_SOURCING_EXPECTED,
                                    remedy="Choose an allowed value from the Sourcing list."))
    if not material.strip():
        problems.append(input_error("Material type is missing.", file=filename, item=item, found=material,
                                    expected="A non-empty material type", remedy="Enter the material type and save again."))
    return " ".join(problems) or input_error("The form is out of date.", item=item,
                                           remedy="Reload the current record before saving.")
