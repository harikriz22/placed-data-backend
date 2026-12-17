"""Import placements from the team's sheet (Airtable, Excel or Google Sheets), saved as CSV. Any mix of years."""
import csv
import io
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.validators import URLValidator
from django.db import transaction

from .models import COURSES, MONTHS, Placement
from .security import clean_photo
from .serializers import PlacementImportSerializer

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
BATCH = 12  # rows per request, so downloading their photos never hits a web server timeout

# Airtable exports attachments as "name.jpg (https://...)" links that expire after some hours.
# Only this host is ever fetched: a sheet must not be able to make the server call other addresses.
ATTACHMENT_HOST = "v5.airtableusercontent.com"
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_ATTACHMENT_SIDE = 2000

# Column headings we accept, letters only and lower case. Includes the dashboard's own CSV export.
HEADINGS = {
    "full_name": ["name", "fullname", "studentname"],
    "contact_number": ["contactnumber", "contact", "phone", "phonenumber", "mobile", "mobilenumber"],
    "email": ["email", "emailaddress", "emailid"],
    "month": ["placedmonth", "placementmonth", "month"],
    "year": ["placedyear", "placementyear", "year"],
    "company": ["company", "placedcompany", "companyname", "companyorganisation", "placedorganization", "placedorganisation",
                "placedorganisationorcompany"],
    "designation": ["designation", "designationjobrole", "designationorrole", "designationrole", "jobrole", "role",
                    "designationorpositionorroleorjobrole"],
    "course": ["course", "courseattechmindz", "courseattmz"],
    "batch_name": ["batchname", "batch"],
    "trainer_name": ["trainername", "trainer"],
    "qualification": ["qualification", "educationalqualification", "educationqualification",
                      "educationqualificationfromcollege"],
    "college": ["college", "collegename", "collegeuniversity"],
    "placement_type": ["placementtype"],
    "job_location": ["joblocation", "location"],
    "linkedin": ["linkedin", "linkedinlink"],
    "instagram": ["instagram", "instagramlink"],
    "photo": ["photo"],  # "Photo 1" and "Photo 2" alike
    "photo_link": ["photolink", "photomlink"],
    "marketing_photo": ["completeddesign", "completeddesigns"],
    "status": ["verifiedbyplacements", "verifiedbyplacementteam", "status"],
    "marketing_verified": ["postverifiedbymarketing", "postverifiedbymarketingteam", "marketingverified",
                           "postedverifiedbymarketingteam"],
    "placed_by_tmz": ["placementteam", "placementbytmz", "placedbytmz"],
    "package": ["package"],
    "journey_poster": ["journeyposter", "journeypost"],
    "community_shared": ["communityshared", "communitysharedstatus"],
    "is_published": ["published", "ispublished"],
    "consent": ["consent", "congratspostpermission"],
}
FIELD_FOR = {heading: field for field, headings in HEADINGS.items() for heading in headings}
NEEDED = ["full_name", "contact_number", "company"]
YES = {"true", "yes", "y", "1", "done", "approved", "verified", "checked"}
BLANK = {"-", "–", "na", "n/a", "nil", "none"}


# For course names that are not written exactly as in COURSES. First match wins.
COURSE_PATTERNS = [
    (r"digita\w*market", "Digital Marketing"), (r"uiux", "UIUX"), (r"mern", "MernStack"),
    (r"python\w*fullstack", "Python FullStack Developer"), (r"pythondjango", "Python Django"),
    (r"datascien", "Python Data Science"), (r"dataanaly", "Data Analytics"), (r"cyber", "Cyber Security"),
    (r"softwaretest", "Software Testing"), (r"flutter", "Flutter"), (r"devops", "DevOps"),
    (r"^java(?!script)", "Java"), (r"artificialintelligence", "AI"),
]


class ImportProblem(Exception):
    """The file as a whole cannot be used."""


def squash(text):
    return re.sub(r"[^a-z]", "", text.lower())


def parse_month(text):
    """(month, year) from 'March 2026', 'Mar-26', '15/03/2026' (day first), '2026-03-15' or 'March'; None where absent."""
    text = text.strip().lower()
    word = re.search(r"[a-z]{3,}", text)
    if word:
        month = next((n for n, name in MONTHS if name.lower().startswith(word[0][:3])), None)
        year = re.search(r"\d{4}", text)
        short = re.search(r"[a-z]\s*[-/']\s*(\d\d)$", text)
        return month, int(year[0]) if year else 2000 + int(short[1]) if short else None
    parts = [int(n) for n in re.findall(r"\d+", text)]
    if len(parts) == 3:
        year, month = (parts[0], parts[1]) if parts[0] > 999 else (parts[2], parts[1])
    elif len(parts) == 2:
        year, month = (parts[0], parts[1]) if parts[0] > 999 else (parts[1], parts[0])
    else:
        year, month = None, parts[0] if parts else None
    if year is not None and year < 100:
        year += 2000
    return (month if month and 1 <= month <= 12 else None), year


def read_rows(upload):
    """([(row number, {field: text})] for every filled row below the headings, [headings not used])."""
    if upload.size > MAX_BYTES:
        raise ImportProblem("The file is over 2 MB. Split it and import the parts.")
    raw = upload.read()
    if raw[:2] == b"PK" or raw[:4] == b"\xd0\xcf\x11\xe0" or b"\0" in raw:
        raise ImportProblem("This is not a CSV file. In Excel use Save As > CSV UTF-8; in Google Sheets use File > Download > CSV.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")  # Excel's plain "CSV" on Windows
    reader = csv.reader(io.StringIO(text, newline=""))
    columns, headings, unused, rows = None, [], set(), []
    try:
        for number, cells in enumerate(reader, 1):  # the row number a spreadsheet shows
            if columns is None:  # skip title lines above the headings
                found = [FIELD_FOR.get(squash(c)) for c in cells]
                if all(f in found for f in NEEDED):
                    columns, headings = found, cells
                continue
            row = {}
            for field, heading, cell in zip(columns, headings, cells):
                value = cell.replace("\xa0", " ").strip()
                if field != "journey_poster":  # the only text where line breaks matter
                    value = " ".join(value.split())
                if re.match(r"'[=+\-@]", value):
                    value = value[1:]  # added by our own export to stop Excel formulas
                if not value or value.lower() in BLANK:
                    continue
                if field is None:
                    unused.add(heading.strip())
                elif field == "photo":
                    row["photo"] = f"{row.get('photo', '')} {value}".strip()  # later photos are fallbacks
                else:
                    row.setdefault(field, value)  # a repeated column fills gaps
            if row:
                rows.append((number, row))
            if len(rows) > MAX_ROWS:
                raise ImportProblem(f"The file has more than {MAX_ROWS} rows. Split it and import the parts.")
    except csv.Error as e:
        raise ImportProblem(f"The file could not be read near line {reader.line_num}: {e}.")
    if columns is None:
        raise ImportProblem("No heading row found. The file needs at least the columns Name, Contact Number and Company.")
    return rows, sorted(unused)


def clean_contact(text):
    """One number as digits, keeping a leading +. '' if it cannot be read."""
    first = re.split(r"[,;/]|(?<=\d{10}) ", text)[0].strip()
    if re.search(r"[^\d+\-(). ]", first):
        return ""
    digits = re.sub(r"\D", "", first)
    return ("+" if first.startswith("+") else "") + digits if 7 <= len(digits) <= 15 else ""


def to_record(row, default_year):
    """(serializer input, notes for staff, photo links, design links)"""
    data, notes = dict(row), []
    month, year = parse_month(data.pop("month", ""))
    sheet_year = re.search(r"\d{4}", data.pop("year", ""))
    data["placement_month"] = month
    data["placement_year"] = year or (int(sheet_year[0]) if sheet_year else default_year)

    contact = data.pop("contact_number", "")
    if clean_contact(contact):
        data["contact_number"] = clean_contact(contact)
        if len(re.sub(r"\D", "", contact)) > 15:
            notes.append("the sheet has more than one contact number, only the first was kept")
    elif contact:
        notes.append("contact number could not be read")

    course = data.get("course", "")
    if course and course not in COURSES:
        plain = squash(course)
        data["course"] = (next((c for c in COURSES if squash(c) == plain), None)
                          or next((c for pattern, c in COURSE_PATTERNS if re.search(pattern, plain)), None) or "Other")
        if data["course"] == "Other" and plain != "other":
            notes.append(f'course "{course}" is not in the course list, saved as Other')

    status = data.get("status", "").lower()
    data["status"] = "approved" if status in YES else "rejected" if status == "rejected" else "pending"
    # Consent only when the sheet says so: nobody in an old sheet was asked through this site.
    for flag in ["marketing_verified", "community_shared", "is_published", "consent"]:
        data[flag] = data.get(flag, "").lower() in YES
    for link in ["linkedin", "instagram"]:
        if data.get(link) and "://" not in data[link]:
            data[link] = "https://" + data[link]
        try:
            if data.get(link):
                URLValidator(schemes=["http", "https"])(data[link])
        except ValidationError:
            data.pop(link)
            notes.append(f"{link} link is not a web address, left out")

    photo_cells = f"{data.pop('photo', '')} {data.pop('photo_link', '')}"
    photos, designs = attachments(photo_cells), attachments(data.pop("marketing_photo", ""))
    plain_link = next((u for u in re.findall(r"https?://[^\s)]+", photo_cells) if not is_attachment(u)), "")
    if plain_link and len(plain_link) <= 200:
        data["photo_link"] = plain_link

    missing = [f.replace("_", " ") for f in ["contact_number", "company", "designation", "course", "qualification", "college"]
               if f not in row]
    if missing:
        notes.append("missing in the sheet: " + ", ".join(missing))
    return data, notes, photos, designs


def is_attachment(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == ATTACHMENT_HOST


def attachments(text):
    return [u for u in re.findall(r"https://[^\s)]+", text) if is_attachment(u)]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect could lead away from ATTACHMENT_HOST


def download_first(urls):
    """The first link that gives a usable photo, cleaned like any upload; None if none does."""
    opener = urllib.request.build_opener(NoRedirect)
    for url in urls[:4]:
        try:
            with opener.open(url, timeout=15) as response:
                content = response.read(MAX_ATTACHMENT_BYTES + 1)
            return clean_photo(SimpleUploadedFile("photo", content), MAX_ATTACHMENT_BYTES, MAX_ATTACHMENT_SIDE)
        except (OSError, ValidationError):  # expired link, network trouble, PDF or HEIC: try the next one
            continue
    return None


def same_placement(contact, name, company):
    # Last 10 digits, so +91 98470 00000 and 9847000000 match. Without a number, the name has to do.
    return re.sub(r"\D", "", contact)[-10:] or squash(name), company.strip().lower()


def describe(errors):
    names = {"placement_month": "placed month", "placement_year": "placed year"}
    return " ".join(f"{names.get(f, f.replace('_', ' ')).capitalize()}: {' '.join(map(str, e))}" for f, e in errors.items())


def import_placements(upload, default_year, username, start=0):
    """Import BATCH rows from `start`; the caller repeats with `next` until it is None.

    Rows already present are not added again, but a photo or design they lack is filled in. So a corrected
    or freshly exported file can simply be imported again.
    """
    rows, unused = read_rows(upload)
    existing = {same_placement(contact, name, company): (pk, photo, design) for pk, contact, name, company, photo, design in
                Placement.objects.order_by().values_list("pk", "contact_number", "full_name", "company", "photo", "marketing_photo")}
    result = {"added": 0, "duplicates": 0, "filled": 0, "errors": [], "notes": [], "unused": unused,
              "total": len(rows), "next": start + BATCH if start + BATCH < len(rows) else None}

    jobs = []
    for line, row in rows[start:start + BATCH]:
        data, notes, photos, designs = to_record(row, default_year)
        where = {"row": line, "name": row.get("full_name", "")}
        key = same_placement(data.get("contact_number", ""), where["name"], data.get("company", ""))
        if key in existing:
            result["duplicates"] += 1
            pk, photo, design = existing[key]
            if pk and ((photos and not photo) or (designs and not design)):
                jobs.append((where, pk, None, [], [] if photo else photos, [] if design else designs))
            continue
        serializer = PlacementImportSerializer(data=data)
        if not serializer.is_valid():
            result["errors"].append({**where, "error": describe(serializer.errors)})
            continue
        existing[key] = (None, "", "")
        jobs.append((where, None, serializer, notes, photos, designs))

    with ThreadPoolExecutor(8) as pool:  # before the transaction, so the database is not locked meanwhile
        photo_files = list(pool.map(download_first, [j[4] for j in jobs]))
        design_files = list(pool.map(download_first, [j[5] for j in jobs]))

    with transaction.atomic():
        for (where, pk, serializer, notes, photos, designs), photo, design in zip(jobs, photo_files, design_files):
            files = {k: v for k, v in [("photo", photo), ("marketing_photo", design)] if v}
            failed = [label for label, links, file in [("photo", photos, photo), ("design", designs, design)] if links and not file]
            if failed:
                notes = notes + [f"{' and '.join(failed)} could not be downloaded (expired link, or not a JPG, PNG or WebP)"]
            if serializer:
                serializer.save(created_by=username, declaration=False, **files)
                result["added"] += 1
            elif files:
                placement = Placement.objects.get(pk=pk)
                for field, file in files.items():
                    setattr(placement, field, file)
                placement.save(update_fields=[*files, "updated_at"])
                result["filled"] += 1
            if notes:
                result["notes"].append({**where, "error": "; ".join(notes)})
    return result
