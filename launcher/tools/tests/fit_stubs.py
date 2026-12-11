"""Mocks for tests of the appearance fit pipeline."""

from unittest import mock


def stub_seal(seal):
    """Configure a seal mock to preserve each mesh and report zero changes."""
    from r3d.fit import seal as real

    def seal_fit(*args):
        with mock.patch.multiple(real, snap_back=seal.snap_back, split_t_junctions=seal.split_t_junctions,
                                 log_lines=seal.log_lines):
            return real.seal_fit(*args)

    seal.snap_back.side_effect = lambda start, fitted, copies, probes: (fitted, 0, 0, 0, 0, 0)
    seal.split_t_junctions.side_effect = lambda mesh: (mesh, 0)
    seal.seal_fit.side_effect = seal_fit
    return seal
