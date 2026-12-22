"""Resume opening comparisons from content-checked bake products."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

import numpy as np

from bake import bake, produce
from r3d.geometry import trial_key
from r3d.import_settings import world_placement
from r3d.objects.allocate import Measurements
from . import choice


SUFFIX = ".npz"
COMPARISON_ROOTS = ("r3d/mesh_import.py:_geometry_inputs", "r3d/mesh_import.py:_prepare_geometry",
                    "r3d/cards/openings/choice.py:attribution_inputs")
DECISION_ROOTS = ("r3d/cards/openings/choice.py:decide",)


class OpeningPasses:
    def __init__(self, job, scene, carve, cards, reuse):
        self.cache = bake.default_cache()
        self.measurements = reuse.floors
        self.pricing = reuse.pricing
        self.source = job.settings.source["path"]
        tools = {"blend": bake.tool_digest("blend")} if bake.is_blend(job.settings) else {}
        recipe = bake.mesh_recipe(job, scene, tools)
        placement = world_placement(scene, job.object) if job.object is not None else None
        self.key = bake.digest([recipe, bake.canonical(getattr(job.renderer, "fit", None)), carve,
                                trial_key(placement, cards).hex(), produce.maker(), bake.file_sha256(__file__),
                                bake.tool_digest("mesh", COMPARISON_ROOTS)])
        self.decision = bake.digest([self.key, bake.tool_digest("mesh", DECISION_ROOTS)])

    def read(self, key):
        row = produce.made(key, self.cache)
        if not row:
            return None
        with np.load(bake.cached(row, SUFFIX, self.cache), allow_pickle=False) as data:
            if self.pricing is not None and "terms" in data:
                self.pricing['terms'] = json.loads(str(data['terms']))
            for name, outline, samples in json.loads(str(data["measurements"])):
                self.measurements[bytes.fromhex(name)] = Measurements(
                    tuple(outline) if outline else None, {error: tuple(pair) for error, pair in samples})
            return {name: data[name] for name in data.files if name not in ("measurements", "terms")}

    def store(self, key, **arrays):
        if self.pricing and 'terms' in self.pricing:
            arrays['terms'] = json.dumps(self.pricing['terms'])
        samples = [(name.hex(), value.outline, list(value.samples.items()))
                   for name, value in self.measurements.items() if isinstance(value, Measurements)]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ("openings" + SUFFIX)
            np.savez(path, measurements=json.dumps(samples, default=np.generic.item), **arrays)
            product = bake.Bake(path.name, self.source, "openings", "mesh", key, SUFFIX, path, packed=False)
            produce.record(product, path, self.cache)

    def floors(self, cuts, prepare):
        """Store only the triangles attribution reads and the per-card output of cutting."""
        key = bake.digest([self.key, bool(cuts)])
        data = self.read(key)
        if data is None:
            mesh = prepare(cuts)
            corners, owners = choice.attribution_inputs(mesh)
            cards = [dict(objects=card.objects.tolist(), swallowed=card.swallowed,
                          mesh=[values.tolist() for values in card.mesh]) for card in cuts]
            report = {name: int(mesh.mesh_report[name]) for name in ("scene_total", "stored_total")}
            if "floor_share" in mesh.mesh_report:
                report["floor_share"] = mesh.mesh_report["floor_share"]
            self.store(key, corners=corners, owners=owners, cards=json.dumps(cards), report=json.dumps(report))
            return mesh
        for card, saved in zip(cuts, json.loads(str(data["cards"])), strict=True):
            card.objects = np.asarray(saved["objects"], dtype=int)
            card.swallowed = saved["swallowed"]
            card.mesh = tuple(map(np.asarray, saved["mesh"]))
        corners = data["corners"]
        return SimpleNamespace(positions=corners.reshape(-1, corners.shape[-1]), owners=data["owners"],
                               tris=np.arange(np.prod(corners.shape[:2])).reshape(corners.shape[:2]),
                               shapes=(), mesh_report=json.loads(str(data["report"])))

    def save_results(self, rows, totals):
        self.store(self.decision, rows=json.dumps(rows, default=np.generic.item), totals=totals)

    def results(self):
        data = self.read(self.decision)
        if data is None:
            return None
        rows = json.loads(str(data["rows"]))
        for row in rows:
            choice.list_rectangle(row)
        return rows, data["totals"].tolist()
