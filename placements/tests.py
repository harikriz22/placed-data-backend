import io
import shutil
import tempfile

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from PIL import Image

from .models import Placement

TMP_MEDIA = tempfile.mkdtemp()


def photo():
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "blue").save(buf, "JPEG")
    return SimpleUploadedFile("p.jpg", buf.getvalue(), content_type="image/jpeg")


def form(**over):
    data = {
        "full_name": "Asha K", "contact_number": "9999999999", "email": "asha@example.com",
        "course": "MERN Stack", "qualification": "B.Tech", "college": "CET",
        "placement_type": "Full-Time Job", "company": "Acme", "designation": "Developer",
        "placement_month": 3, "placement_year": 2026, "job_location": "Kochi",
        "consent": True, "declaration": True, "photo": photo(),
    }
    data.update(over)
    return data


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class PortalTests(TestCase):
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

    def test_duplicate_email_or_contact_rejected(self):
        self.assertEqual(self.submit().status_code, 201)
        self.assertEqual(self.submit(contact_number="1111111111").status_code, 400)  # same email
        self.assertEqual(self.submit(email="other@example.com").status_code, 400)  # same contact

    def test_contact_number_validated_server_side(self):
        self.assertEqual(self.submit(contact_number="call me maybe").status_code, 400)

    def test_declaration_required(self):
        self.assertEqual(self.submit(declaration=False).status_code, 400)

    def test_public_list_only_approved_published_consented_and_private_fields_hidden(self):
        for i, (status, pub, consent) in enumerate([
            ("approved", True, True), ("pending", True, True),
            ("approved", False, True), ("approved", True, False),
        ]):
            self.submit(email=f"s{i}@x.com", contact_number=f"900000000{i}", full_name=f"S{i}", consent=consent)
            Placement.objects.filter(email=f"s{i}@x.com").update(status=status, is_published=pub)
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
        self.submit(package="ignored")  # students cannot set internal fields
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
        self.assertEqual((row["package"], row["created_by"], row["status_label"]), ("", "Student form", "Pending Verification"))

        # Login is CSRF-protected; the public form still works for a logged-in admin.
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post("/api/staff/login/", {"username": "hr", "password": "pw-12345!"},
                                     content_type="application/json").status_code, 403)
        strict.force_login(staff)
        self.assertEqual(strict.post("/api/submissions/", form(email="b@x.com", contact_number="8888888888")).status_code, 201)

    def test_staff_edit_create_delete(self):
        self.submit(consent=False)
        p = Placement.objects.get()
        staff = User.objects.create_user("hr", password="x", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_placement"))
        self.client.force_login(staff)
        url = f"/api/staff/placements/{p.id}/"
        self.assertEqual(self.client.patch(url, {"package": "5 LPA"}, content_type="application/json").status_code, 403)

        staff.user_permissions.add(*Permission.objects.filter(codename__in=["change_placement", "add_placement", "delete_placement"]))
        r = self.client.patch(url, {"package": "5 LPA", "status": "approved"}, content_type="application/json")
        self.assertEqual(r.json()["package"], "5 LPA")
        # No consent: cannot publish.
        self.assertEqual(self.client.patch(url, {"is_published": True}, content_type="application/json").status_code, 400)
        self.client.patch(url, {"consent": True, "is_published": True}, content_type="application/json")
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
