import base64
import io
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import Permission, User
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from PIL import Image

from .importing import parse_month
from .models import Placement, StaffAccount

TMP_MEDIA = tempfile.mkdtemp()


def photo():
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "blue").save(buf, "JPEG")
    return SimpleUploadedFile("p.jpg", buf.getvalue(), content_type="image/jpeg")


def form(**over):
    data = {
        "full_name": "Asha K", "contact_number": "9999999999", "email": "asha@example.com",
        "course": "MernStack", "qualification": "B.Tech", "college": "CET",
        "placement_type": "Full-Time Job", "company": "Acme", "designation": "Developer",
        "placement_month": 3, "placement_year": 2026, "job_location": "Kochi",
        "consent": True, "declaration": True, "photo": photo(),
    }
    data.update(over)
    return data


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class PortalTests(TestCase):
    def setUp(self):
        cache.clear()  # login and form limits are counted in the cache

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def submit(self, **over):
        return self.client.post("/api/submissions/", form(**over))

    def test_submission_saved_as_pending_and_unpublished(self):
        r = self.submit(status="approved", is_published=True)  # client cannot self-approve
        self.assertEqual(r.status_code, 201, r.content)
        p = Placement.objects.get()
        self.assertEqual(p.status, Placement.Status.PENDING)
        self.assertFalse(p.is_published)
        self.assertNotIn("p.jpg", p.photo.name)  # stored under a random name
        storage, name = p.photo.storage, p.photo.name
        Placement.objects.all().delete()  # bulk delete, like the admin action
        self.assertFalse(storage.exists(name))

    def test_duplicate_contact_rejected(self):
        self.assertEqual(self.submit(batch_name="Batch A", trainer_name="John").status_code, 201)
        self.assertEqual(self.submit().status_code, 400)  # same contact
        p = Placement.objects.get()
        self.assertEqual((p.batch_name, p.trainer_name), ("Batch A", "John"))

    def test_contact_number_validated_server_side(self):
        self.assertEqual(self.submit(contact_number="call me maybe").status_code, 400)

    def test_declaration_required(self):
        self.assertEqual(self.submit(declaration=False).status_code, 400)

    def test_public_list_only_approved_published_consented_and_private_fields_hidden(self):
        for i, (status, pub, consent) in enumerate([
            ("approved", True, True), ("pending", True, True),
            ("approved", False, True), ("approved", True, False),
        ]):
            self.submit(email=f"s{i}@x.com", contact_number=f"900000000{i}", full_name=f"S{i}")
            Placement.objects.filter(contact_number=f"900000000{i}").update(status=status, is_published=pub, consent=consent)
        rows = self.client.get("/api/placements/").json()
        self.assertEqual([r["full_name"] for r in rows], ["S0"])
        self.assertNotIn("email", rows[0])
        self.assertNotIn("contact_number", rows[0])
        self.assertNotIn("package", rows[0])
        self.assertNotIn("created_by", rows[0])
        stats = self.client.get("/api/stats/").json()
        self.assertEqual(stats["total_students"], 1)
        self.assertEqual(stats["years"], [2026])

    def test_staff_area_admin_only(self):
        self.submit(package="4.5 LPA", journey_poster="ignored", community_shared=True)  # package is the student's to fill in
        url = "/api/staff/placements/"
        self.assertEqual(self.client.get(url).status_code, 403)

        login = lambda u: self.client.post("/api/staff/login/", {"username": u, "password": "pw-12345!"},
                                           content_type="application/json")
        User.objects.create_user("student", password="pw-12345!")
        self.assertEqual(login("student").status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 403)

        staff = User.objects.create_user("hr", password="pw-12345!", is_staff=True)
        self.assertEqual(login("hr").status_code, 400)  # staff without placement permission
        staff.user_permissions.add(Permission.objects.get(codename="view_placement"))
        self.assertEqual(login("hr").status_code, 200)
        row = self.client.get(url).json()[0]
        self.assertEqual(row["contact_number"], "9999999999")
        self.assertEqual((row["package"], row["created_by"], row["status_label"]), ("4.5 LPA", "Student form", "Pending Verification"))
        self.assertEqual((row["journey_poster"], row["community_shared"]), ("", False))  # staff-only fields are ignored

        # Login is CSRF-protected; the public form still works for a logged-in admin.
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post("/api/staff/login/", {"username": "hr", "password": "pw-12345!"},
                                     content_type="application/json").status_code, 403)
        strict.force_login(staff)
        self.assertEqual(strict.post("/api/submissions/", form(email="b@x.com", contact_number="8888888888")).status_code, 201)

    def test_staff_edit_create_delete(self):
        self.submit()
        p = Placement.objects.get()
        Placement.objects.filter(id=p.id).update(consent=False)
        staff = User.objects.create_user("hr", password="x", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_placement"))
        self.client.force_login(staff)
        url = f"/api/staff/placements/{p.id}/"
        self.assertEqual(self.client.patch(url, {"package": "5 LPA"}, content_type="application/json").status_code, 403)

        staff.user_permissions.add(*Permission.objects.filter(codename__in=["change_placement", "add_placement", "delete_placement"]))
        r = self.client.patch(url, {"package": "5 LPA", "status": "approved"}, content_type="application/json")
        self.assertEqual(r.json()["package"], "5 LPA")
        # Staff can mark any record published, but the public sees it only once approved with consent.
        self.assertEqual(self.client.patch(url, {"is_published": True}, content_type="application/json").status_code, 200)
        self.assertEqual(Placement.objects.public().count(), 0)
        self.client.patch(url, {"consent": True, "status": "pending"}, content_type="application/json")
        self.assertEqual(Placement.objects.public().count(), 0)
        self.client.patch(url, {"status": "approved"}, content_type="application/json")
        self.assertEqual(Placement.objects.public().count(), 1)

        old = Placement.objects.get().photo.name
        r = self.client.patch(url, encode_multipart(BOUNDARY, {"photo": photo()}),
                              content_type=MULTIPART_CONTENT)  # how the browser sends a new photo
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(Placement.objects.get().photo.storage.exists(old))

        r = self.client.post("/api/staff/placements/", form(email="n@x.com", contact_number="7777777777", declaration=False))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["created_by"], "hr")
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(Placement.objects.count(), 1)

    def test_submission_without_consent_defaults_true_and_inline_staff_fields(self):
        data = form(email="noconsent@example.com", contact_number="6666666666")
        del data["consent"]
        r = self.client.post("/api/submissions/", data)
        self.assertEqual(r.status_code, 201, r.content)
        p = Placement.objects.get(contact_number="6666666666")
        self.assertTrue(p.consent)

        staff = User.objects.create_user("hr2", password="x", is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(codename__in=["view_placement", "change_placement"]))
        self.client.force_login(staff)
        url = f"/api/staff/placements/{p.id}/"

        r = self.client.patch(url, {
            "placed_by_tmz": "Yes - Kochi Batch",
            "journey_poster": "Poster ready in Canva",
            "marketing_verified": True,
            "design_completed": True,
            "community_shared": True,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["placed_by_tmz"], "Yes - Kochi Batch")
        self.assertEqual(body["journey_poster"], "Poster ready in Canva")
        self.assertTrue(body["marketing_verified"])
        self.assertTrue(body["design_completed"])
        self.assertTrue(body["community_shared"])

        r = self.client.patch(url, encode_multipart(BOUNDARY, {"marketing_photo": photo()}), content_type=MULTIPART_CONTENT)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["marketing_photo"])
        old_mp = Placement.objects.get(id=p.id).marketing_photo.name
        r = self.client.patch(url, encode_multipart(BOUNDARY, {"marketing_photo": photo()}), content_type=MULTIPART_CONTENT)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(Placement.objects.get(id=p.id).marketing_photo.storage.exists(old_mp))

    def test_staff_registration_and_admin_verification(self):
        # Register a new user -> pending, cannot log in yet
        r = self.client.post("/api/staff/register/", {
            "full_name": "Riya Menon",
            "username": "riya",
            "email": "riya@example.com",
            "password": "Kochi-batch-42",
            "confirm_password": "Kochi-batch-42",
        }, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        acc = StaffAccount.objects.get(user__username="riya")
        self.assertEqual(acc.status, StaffAccount.VerificationStatus.PENDING)
        self.assertFalse(acc.user.is_active)

        r = self.client.post("/api/staff/login/", {"username": "riya", "password": "Kochi-batch-42"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("pending", r.json()["error"].lower())

        # Non-admin staff cannot access user verification
        regular_staff = User.objects.create_user("staff1", password="pw", is_staff=True)
        regular_staff.user_permissions.add(Permission.objects.get(codename="view_placement"))
        self.client.force_login(regular_staff)
        self.assertEqual(self.client.get("/api/staff/users/").status_code, 403)
        self.assertEqual(self.client.post(f"/api/staff/users/{acc.id}/approve/").status_code, 403)

        # Admin (superuser) can list and approve
        admin_user = User.objects.create_superuser("superadmin", "admin@example.com", "pw")
        self.client.force_login(admin_user)
        me = self.client.get("/api/staff/me/").json()
        self.assertTrue(me["is_user_admin"])

        users = self.client.get("/api/staff/users/").json()
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["status"], "pending")

        r = self.client.post(f"/api/staff/users/{acc.id}/approve/")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "approved")
        self.assertEqual(r.json()["reviewed_by"], "superadmin")

        # Approved user can now log in and view placements
        self.client.logout()
        r = self.client.post("/api/staff/login/", {"username": "riya", "password": "Kochi-batch-42"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.client.get("/api/staff/placements/").status_code, 200)

        # Admin can reject -> user can no longer log in
        self.client.force_login(admin_user)
        r = self.client.post(f"/api/staff/users/{acc.id}/reject/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "rejected")
        self.client.logout()
        r = self.client.post("/api/staff/login/", {"username": "riya", "password": "Kochi-batch-42"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("rejected", r.json()["error"].lower())

    @override_settings(STORAGES={
        "default": {"BACKEND": "placements.storage.PrivateS3Storage", "OPTIONS": {
            "bucket_name": "b", "endpoint_url": "https://s3.example.com", "access_key": "k", "secret_key": "s", "region_name": "auto"}},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
    def test_bucket_photos_keep_the_privacy_check(self):
        data = {k: v for k, v in form(status="approved", is_published=True).items() if k != "photo"}
        p = Placement.objects.create(**data, photo="photos/a.jpg")
        self.assertEqual(self.client.get("/api/placements/").json()[0]["photo"], "/media/photos/a.jpg")
        r = self.client.get("/media/photos/a.jpg")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("https://s3.example.com/b/photos/a.jpg?"), r["Location"])
        self.assertIn("X-Amz-Signature=", r["Location"])
        Placement.objects.filter(pk=p.pk).update(is_published=False)
        self.assertEqual(self.client.get("/media/photos/a.jpg").status_code, 404)

    @override_settings(PLACEMENT_HEADS=["head1@example.com"], FRONTEND_URL="https://site.example.com")
    def test_email_links_to_the_separately_hosted_site(self):
        self.submit()
        self.assertIn("Review it: https://site.example.com/staff", mail.outbox[0].body)

    def login(self, username, password):
        return self.client.post("/api/staff/login/", {"username": username, "password": password},
                                content_type="application/json")

    def staff(self, *perms, username="hr"):
        user = User.objects.create_user(username, password="pw-12345!", is_staff=True)
        user.user_permissions.add(*Permission.objects.filter(codename__in=perms))
        return user

    def test_repeated_wrong_passwords_lock_both_logins(self):
        User.objects.create_superuser("boss", "boss@example.com", "pw-12345!")
        for _ in range(10):
            self.assertEqual(self.login("boss", "guess").status_code, 400)
        r = self.login("boss", "pw-12345!")  # even the right password has to wait
        self.assertEqual(r.status_code, 429)
        self.assertIn("error", r.json())
        self.client.post("/admin/login/", {"username": "boss", "password": "pw-12345!"})
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.login("someone-else", "guess").status_code, 400)  # others are not locked out

    def test_spoofed_forwarded_header_does_not_reset_the_lock(self):
        for i in range(11):
            r = self.client.post("/api/staff/login/", {"username": "boss", "password": "guess"},
                                 content_type="application/json", headers={"x-forwarded-for": f"10.0.0.{i}"})
        self.assertEqual(r.status_code, 429)

    def test_http_basic_auth_is_not_accepted(self):
        self.staff("view_placement")
        token = base64.b64encode(b"hr:pw-12345!").decode()
        r = self.client.get("/api/staff/placements/", headers={"authorization": f"Basic {token}"})
        self.assertEqual(r.status_code, 403)  # it would skip the login lock

    def test_malformed_login_body_is_a_normal_error(self):
        for body in ("[]", '{"username": null}', '{"username": 5, "password": {}}', "nope"):
            r = self.client.post("/api/staff/login/", body, content_type="application/json")
            self.assertEqual(r.status_code, 400, body)

    def test_registration_rejects_weak_password_and_bad_names(self):
        def register(**over):
            body = {"full_name": "Riya Menon", "username": "riya", "email": "riya@example.com", "password": "Kochi-batch-42"}
            return self.client.post("/api/staff/register/", {**body, **over}, content_type="application/json")
        self.assertIn("password", register(password="password123").json()["errors"])
        self.assertIn("username", register(username="bad name<>").json()["errors"])
        self.assertIn("full_name", register(full_name="x" * 121).json()["errors"])
        self.assertEqual(User.objects.count(), 0)
        for _ in range(20):
            r = register(password="short")
        self.assertEqual(r.status_code, 429)

    def test_form_submissions_are_limited(self):
        for _ in range(60):
            self.client.post("/api/submissions/", {})
        self.assertEqual(self.client.post("/api/submissions/", {}).status_code, 429)

    def test_testimonial_length_enforced_server_side(self):
        self.assertEqual(self.submit(testimonial="x" * 501).status_code, 400)

    def test_upload_strips_location_and_only_allows_web_formats(self):
        exif = Image.Exif()
        exif[0x8825] = {1: "N", 2: (9.0, 58.0, 0.0)}  # GPS position
        buf = io.BytesIO()
        Image.new("RGB", (10, 10), "blue").save(buf, "JPEG", exif=exif)
        self.assertTrue(Image.open(buf).getexif())
        self.assertEqual(self.submit(photo=SimpleUploadedFile("p.jpg", buf.getvalue())).status_code, 201)
        with Placement.objects.get().photo.open() as f:
            self.assertFalse(Image.open(f).getexif())

        buf = io.BytesIO()
        Image.new("RGB", (10, 10)).save(buf, "GIF")
        r = self.submit(email="g@x.com", contact_number="5555555555", photo=SimpleUploadedFile("p.gif", buf.getvalue()))
        self.assertEqual(r.status_code, 400)

    def test_photo_is_only_public_while_the_record_is(self):
        self.submit()
        p = Placement.objects.get()
        self.assertEqual(self.client.get(p.photo.url).status_code, 404)
        Placement.objects.update(status="approved", is_published=True)
        r = self.client.get(p.photo.url)
        self.assertEqual(r.status_code, 200)
        r.close()
        Placement.objects.update(is_published=False)
        self.assertEqual(self.client.get(p.photo.url).status_code, 404)
        self.client.force_login(self.staff("view_placement"))
        r = self.client.get(p.photo.url)
        self.assertEqual(r.status_code, 200)
        r.close()

    def test_view_only_staff_cannot_run_admin_actions(self):
        self.submit()
        p = Placement.objects.get()
        acc = StaffAccount.objects.create(user=User.objects.create_user("riya", is_active=False), full_name="Riya")
        self.client.force_login(self.staff("view_placement", "view_staffaccount", "change_staffaccount"))
        self.client.post("/admin/placements/placement/", {"action": "approve", "_selected_action": p.id})
        self.client.post("/admin/placements/staffaccount/", {"action": "approve_users", "_selected_action": acc.id})
        p.refresh_from_db()
        acc.user.refresh_from_db()
        self.assertEqual(p.status, "pending")
        self.assertFalse(acc.user.is_active)

    def test_admin_upload_is_cleaned_too(self):
        self.submit()
        p = Placement.objects.get()
        self.client.force_login(User.objects.create_superuser("boss", "b@example.com", "x"))
        exif = Image.Exif()
        exif[0x010E] = "private note"
        buf = io.BytesIO()
        Image.new("RGB", (10, 10)).save(buf, "JPEG", exif=exif)
        data = {**form(photo=SimpleUploadedFile("n.jpg", buf.getvalue())), "status": "pending", "created_by": "x"}
        r = self.client.post(f"/admin/placements/placement/{p.id}/change/", data)
        self.assertEqual(r.status_code, 302)
        old = p.photo.name
        p.refresh_from_db()
        self.assertNotEqual(p.photo.name, old)
        with p.photo.open() as f:
            self.assertFalse(Image.open(f).getexif())

    @override_settings(PLACEMENT_HEADS=["head1@example.com", "head2@example.com"])
    def test_submission_emails_the_placement_heads(self):
        self.submit(full_name="Asha\nBcc: x@example.com")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["head1@example.com", "head2@example.com"])
        self.assertIn("Asha", mail.outbox[0].subject)
        self.assertIn("/staff", mail.outbox[0].body)
        self.assertNotIn("9999999999", mail.outbox[0].body)
        self.submit()  # a refused duplicate sends nothing
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(PLACEMENT_HEADS=["head1@example.com"])
    def test_submission_is_saved_when_email_fails(self):
        with mock.patch("placements.notifications.send_mail", side_effect=OSError("down")), self.assertLogs("placements.notifications"):
            self.assertEqual(self.submit().status_code, 201)
        self.assertEqual(Placement.objects.count(), 1)

    def import_csv(self, text, **data):
        raw = text if isinstance(text, bytes) else text.encode("utf-8-sig")
        return self.client.post("/api/staff/placements/import/", {"file": SimpleUploadedFile("p.csv", raw), **data})

    def test_import_mixed_years_skips_duplicates_and_reports_bad_rows(self):
        self.client.force_login(self.staff("view_placement", "add_placement", "change_placement"))
        sheet = (
            "Placements till date,,,,,,,,,,,\n"
            "Name,Contact Number,Placed Month,Placed Company,Designation or role,Course at TMZ,Education Qualification,College name,"
            "Linkedin,Verified by placement team,Published,Photo\n"
            "Asha,\'+91 98470 00001,March 2024,Acme,Dev,MERN Stack,B.Tech,CET,linkedin.com/in/asha,TRUE,Yes,https://drive.example.com/a\n"
            "Binu,9847000002,Jan-25,Acme,QA,software testing,BCA,CET,-,Pending,,\n"
            "Cini,9847000003,June,Acme,QA,Java,BCA,CET,,,,\n"
            "Asha again,9847000001,March 2024,ACME,Dev,Java,B.Tech,CET,,,,\n"
            "Dev,9847000004,sometime,Acme,QA,Knitting,BCA,CET,,,,\n"
            ",,,,,,,,,,,\n"
        )
        r = self.import_csv(sheet, year="2023")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual((body["added"], body["duplicates"]), (3, 1))
        self.assertEqual([(e["row"], e["name"]) for e in body["errors"]], [(7, "Dev")])
        self.assertIn("Placed month", body["errors"][0]["error"])

        asha, binu, cini = (Placement.objects.get(full_name=n) for n in ["Asha", "Binu", "Cini"])
        self.assertEqual([(p.placement_month, p.placement_year) for p in (asha, binu, cini)], [(3, 2024), (1, 2025), (6, 2023)])
        self.assertEqual((asha.course, asha.status, asha.linkedin), ("MernStack", "approved", "https://linkedin.com/in/asha"))
        self.assertEqual((asha.photo_link, asha.contact_number, asha.created_by), ("https://drive.example.com/a", "+919847000001", "hr"))
        self.assertEqual(Placement.objects.public().count(), 0)  # nobody in the sheet gave consent

        # Importing the same file again adds nothing.
        self.assertEqual(self.import_csv(sheet, year="2023").json()["added"], 0)

        # A record without photo or email can be edited, and does not break the public list.
        r = self.client.patch(f"/api/staff/placements/{asha.id}/", {"consent": True, "email": "", "job_location": ""}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([p["photo"] for p in self.client.get("/api/placements/").json()], [""])

    def test_import_needs_permission_and_a_real_csv(self):
        self.assertEqual(self.import_csv("Name").status_code, 403)
        self.client.force_login(self.staff("view_placement"))
        self.assertEqual(self.import_csv("Name").status_code, 403)
        self.client.force_login(self.staff("view_placement", "add_placement", username="hr2"))
        self.assertEqual(self.client.post("/api/staff/placements/import/", {}).status_code, 400)
        self.assertIn("CSV", self.import_csv(b"PK\x03\x04excel").json()["error"])
        self.assertIn("heading", self.import_csv("a,b\n1,2\n").json()["error"])

    def test_parse_month(self):
        for text, expected in {
            "March 2026": (3, 2026), "Mar-26": (3, 2026), "sept 2025": (9, 2025), "15/03/2026": (3, 2026), "15-03-26": (3, 2026),
            "2026-03-15": (3, 2026), "03/2026": (3, 2026), "15-Mar-2026": (3, 2026), "March": (3, None), "March 15": (3, None),
            "": (None, None), "soon": (None, None), "13/2026": (None, 2026),
        }.items():
            self.assertEqual(parse_month(text), expected, text)

    AIRTABLE = (
        "Name,Contact Number,Placed Month,Placed Organization,Designation,Course at Techmindz,Education Qualification from college,"
        "College name,Congrats Post Permission,Photo1,Photo 2,Verified By Placement Team,Completed design,Community shared Status,"
        "Journey Post,Final Remark\n"
        "Asha,(984) 700-0001,Jan 2025,Acme,Dev,UI/UX Designing,BCA,CET,Yes,a.heic (https://v5.airtableusercontent.com/bad),"
        "b.jpg (https://v5.airtableusercontent.com/good),checked,d.png (https://v5.airtableusercontent.com/good),checked,"
        "\"Joined\nPlaced\",left\n"
        "Binu,\"9847000002,9847000003\",Feb 2025,,Dev,Knitting,BCA,CET,No,x.jpg (https://evil.example.com/x),,,,,,\n"
    )

    def test_import_airtable_export_with_photos(self):
        fetched = []

        def fake_open(opener, url, timeout):
            fetched.append(url)
            return io.BytesIO(photo().read() if url.endswith("good") else b"not a photo")

        self.client.force_login(self.staff("view_placement", "add_placement"))
        with mock.patch("urllib.request.OpenerDirector.open", fake_open):
            body = self.import_csv(self.AIRTABLE).json()
        self.assertEqual((body["added"], body["errors"], body["next"], body["unused"]), (2, [], None, ["Final Remark"]))
        self.assertFalse([u for u in fetched if "evil" in u])
        asha, binu = Placement.objects.get(full_name="Asha"), Placement.objects.get(full_name="Binu")
        self.assertEqual((asha.contact_number, asha.course, asha.status, asha.consent, asha.community_shared),
                         ("9847000001", "UIUX", "approved", True, True))
        self.assertTrue(asha.photo and asha.marketing_photo)
        self.assertEqual(asha.journey_poster, "Joined\nPlaced")
        self.assertEqual((binu.contact_number, binu.course, binu.status, binu.consent, binu.company), ("9847000002", "Other", "pending", False, ""))
        self.assertIn("Knitting", body["notes"][0]["error"])
        self.assertIn("company", body["notes"][0]["error"])

    def test_reimport_fills_missing_photo_and_batches(self):
        self.client.force_login(self.staff("view_placement", "add_placement"))
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=OSError("expired")):
            body = self.import_csv(self.AIRTABLE).json()
        self.assertIn("photo and design could not be downloaded", body["notes"][0]["error"])
        with mock.patch("urllib.request.OpenerDirector.open", lambda *a, **k: io.BytesIO(photo().read())):
            body = self.import_csv(self.AIRTABLE).json()
        self.assertEqual((body["added"], body["duplicates"], body["filled"]), (0, 2, 1))
        self.assertTrue(Placement.objects.get(full_name="Asha").photo)

        sheet = "Name,Contact Number,Company,Month\n" + "".join(f"S{i},98470001{i:02d},Acme,May 2024\n" for i in range(15))
        self.assertEqual(self.import_csv(sheet).json()["next"], 12)
        body = self.import_csv(sheet, start=12).json()
        self.assertEqual((body["added"], body["next"], body["total"]), (3, None, 15))

    def test_import_keeps_student_with_bad_link_and_reports_spreadsheet_row(self):
        self.client.force_login(self.staff("view_placement", "add_placement"))
        body = self.import_csv(
            'Name,Contact Number,Company,Month,Journey Post,Linkedin\n'
            'Asha,9847000001,Acme,May 2024,"one\ntwo\nthree",\n'
            'Binu,9847000002,Acme,May 2024,,my profile\n').json()
        self.assertEqual((body["added"], body["errors"]), (2, []))
        self.assertIn((3, "Binu"), [(n["row"], n["name"]) for n in body["notes"] if "linkedin" in n["error"]])
        self.assertEqual(Placement.objects.get(full_name="Binu").linkedin, "")
