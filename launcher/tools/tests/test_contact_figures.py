"""The contact figure's scene simplifies under every seam policy at the figure's drawn limit, and free opens
the seam by enough contact vertices to see."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.bake_figures import contact_figures  # noqa: E402
from r3d.import_settings import SEAM_POLICIES  # noqa: E402


class ContactFigureTests(unittest.TestCase):
    def test_free_drops_contact_vertices_that_weld_and_lock_pin(self):
        points, faces, owners = contact_figures.source()
        contact = contact_figures.contact_vertices(points, faces, owners)
        held = {policy: contact_figures.pinned(points, contact, contact_figures.simplified(points, faces, owners,
                                                                                            policy)[0]).sum()
                for policy in SEAM_POLICIES}
        self.assertEqual(held["weld"], len(contact))
        self.assertEqual(held["lock"], len(contact))
        self.assertLessEqual(held["free"], len(contact) - contact_figures.FREE_OPENED_VERTICES)


if __name__ == "__main__":
    unittest.main()
