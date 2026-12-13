"""The contact figure's scene simplifies under every seam policy at the figure's drawn limit."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r3d.bake_figures import contact_figures  # noqa: E402
from r3d.import_settings import SEAM_POLICIES  # noqa: E402


class ContactFigureTests(unittest.TestCase):
    def test_every_seam_policy_fits_the_figures_drawn_limit(self):
        points, faces, owners = contact_figures.source()
        for policy in SEAM_POLICIES:
            with self.subTest(policy=policy):
                _, kept_faces = contact_figures.simplified(points, faces, owners, policy)
                self.assertLessEqual(len(kept_faces), contact_figures.DRAWN_TRIANGLES)


if __name__ == "__main__":
    unittest.main()
