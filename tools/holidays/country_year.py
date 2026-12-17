"""Generate and validate national public holiday documents for the app."""

import argparse
import importlib.metadata
import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path


# The first verified bundle contained 251 country codes. Later publications
# must also retain every country in the previously published bundle.
MINIMUM_COUNTRY_COUNT = 251


def country_code(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{2}", value) is not None


def generate(output, years):
    import holidays

    # No subdivisions. Include national public holidays and observed days.
    countries = sorted(code for code in holidays.list_supported_countries() if country_code(code))
    output.mkdir(parents=True, exist_ok=False)
    for country in countries:
        destination = output / country
        destination.mkdir()
        calendar = holidays.country_holidays(country, years=years, observed=True, categories=holidays.PUBLIC)
        for year in years:
            rows = [
                {"date": day.isoformat(), "name": name}
                for day, name in sorted(calendar.items())
                if day.year == year
            ]
            document = {"schemaVersion": 1, "countryCode": country, "year": year, "holidays": rows}
            (destination / f"{year}.json").write_text(
                json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    provenance = {
        "holidaysVersion": importlib.metadata.version("holidays"),
        "sourceCommit": os.environ.get("GITHUB_SHA"),
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "years": list(years),
        "countries": countries,
    }
    (output / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    print(f"Generated with holidays {provenance['holidaysVersion']}.")


def read_document(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular JSON file: {path}")
    if path.stat().st_size > 512 * 1024:
        raise ValueError(f"Document exceeds the app's download limit: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def validate(root, years=None, source_commit=None):
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Expected a bundle directory: {root}")
    provenance_path = root / "provenance.json"
    provenance = read_document(provenance_path)
    if not isinstance(provenance, dict) or set(provenance) != {
            "holidaysVersion", "sourceCommit", "generatedAtUtc", "years", "countries"}:
        raise ValueError("The bundle has an invalid provenance manifest.")
    generated_at = datetime.fromisoformat(provenance["generatedAtUtc"])
    if generated_at.utcoffset() != timezone.utc.utcoffset(None):
        raise ValueError("The bundle generation time must be UTC.")
    recorded_years = provenance.get("years")
    if (not isinstance(provenance.get("holidaysVersion"), str)
            or not provenance["holidaysVersion"].strip()
            or not isinstance(recorded_years, list)
            or len(recorded_years) != 4
            or any(type(year) is not int or not 1 <= year <= 9999 for year in recorded_years)
            or recorded_years != list(range(recorded_years[0], recorded_years[0] + 4))
            or years is not None and recorded_years != list(years)):
        raise ValueError("The bundle is missing its library version or year range.")
    if source_commit is not None and provenance.get("sourceCommit") != source_commit:
        raise ValueError("The bundle was not generated from the expected source commit.")
    recorded_countries = provenance.get("countries")
    if not isinstance(recorded_countries, list) or any(not country_code(code) for code in recorded_countries):
        raise ValueError("The bundle is missing its country manifest.")
    countries = set(recorded_countries)
    if (len(countries) != len(recorded_countries)
            or len(countries) < MINIMUM_COUNTRY_COUNT
            or not {"KR", "US", "JP"}.issubset(countries)):
        raise ValueError("The bundle is missing required country coverage or contains duplicated countries.")
    if set(root.iterdir()) != {root / country for country in countries} | {provenance_path}:
        raise ValueError("The bundle contains a missing or unexpected root entry.")

    for country in sorted(countries):
        directory = root / country
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"Expected a country directory: {directory}")
        expected = {directory / f"{year}.json" for year in recorded_years}
        if set(directory.iterdir()) != expected:
            raise ValueError(f"The bundle contains missing or unexpected country/year entries: {directory}")
        for year in recorded_years:
            validate_country_year(directory / f"{year}.json", country, year)
    print(f"Validated {len(countries) * len(recorded_years)} files for {len(countries)} countries.")
    return countries, recorded_years


def validate_country_year(path, country, year):
    document = read_document(path)
    if (not isinstance(document, dict)
            or set(document) != {"schemaVersion", "countryCode", "year", "holidays"}
            or type(document["schemaVersion"]) is not int or document["schemaVersion"] != 1
            or type(document["year"]) is not int or document["year"] != year
            or document["countryCode"] != country):
        raise ValueError(f"Document identity does not match its path: {path}")
    rows = document["holidays"]
    if not isinstance(rows, list) or len(rows) > 366:
        raise ValueError(f"Invalid holiday list: {path}")
    if country in {"KR", "US", "JP"} and not rows:
        raise ValueError(f"Unexpected empty holiday list: {path}")
    previous = None
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"date", "name"}:
            raise ValueError(f"Invalid holiday row: {path}")
        day = date.fromisoformat(row["date"])
        name = row["name"]
        if day.isoformat() != row["date"] or day.year != year or previous is not None and day <= previous:
            raise ValueError(f"Invalid or duplicated date: {path}")
        if not isinstance(name, str) or not name.strip() or len(name.encode("utf-16-le")) // 2 > 512:
            raise ValueError(f"Invalid holiday name: {path}")
        previous = day


def validate_replacement(previous_directory, countries, years):
    if not previous_directory.exists() and not previous_directory.is_symlink():
        return
    previous_countries, previous_years = validate(previous_directory)
    missing = previous_countries - countries
    if missing:
        raise ValueError(f"The replacement drops previously published countries: {', '.join(sorted(missing))}")
    if years[0] < previous_years[0]:
        raise ValueError("The replacement moves the published year range backwards.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["generate", "validate"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--reference-year", type=int, default=datetime.now(timezone.utc).year)
    parser.add_argument("--source-commit")
    parser.add_argument("--previous-directory", type=Path)
    args = parser.parse_args()
    years = range(args.reference_year - 1, args.reference_year + 3)
    if args.action == "generate":
        generate(args.directory, years)
    else:
        countries, recorded_years = validate(args.directory, years, args.source_commit)
        if args.previous_directory is not None:
            validate_replacement(args.previous_directory, countries, recorded_years)


if __name__ == "__main__":
    main()
