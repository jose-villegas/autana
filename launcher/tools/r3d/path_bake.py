"""Trace diffuse bounce light for meshes and incident radiance for probes.

`PathLight` exports the full-detail source and emitters. On LLVM, RayQuery selects surfaces and tests shadows,
while Mitsuba samples the emitters and evaluates the diffuse BSDF. CUDA uses Mitsuba's path integrator.

A mesh launches fixed cosine-weighted rays in each point's frame and gathers light after at least one bounce.
Their mean is irradiance over pi, the unit `light.light` returns. A probe also gathers light from the unoccluded sky.

Mitsuba's variant is process-wide, so this runs on the variant of the ray queries beside it, `ray_query.VARIANT`
unless the caller names one. Rays launch in chunks of at most `ray_query.LAUNCH`, each seeded by its number and the
side being lit, so the light at a point depends on its place in the launch and never on the device.
"""

import copy

import numpy as np

from r3d import ray_query
from r3d.geometry import corner_normals
from r3d.isa import precise_ray_math
from r3d.light import baked_lights, fixed_frame, hemisphere_ray, rows, sky_directions, summed_rays, vectors
from r3d.mitsuba_reference import integrator, prepare

SEED = 0
# Seeds apart per side of a double-sided point (light.lit_side), so the two sides draw separate samples.
SIDE_SEEDS = 1 << 16


class PathLight:
    def __init__(self, source, lights, double_sided, indirect, albedo_boost, variant=None, *, query=None,
                 hide_emitters=True):
        """`indirect` is the scene's `[bake].indirect` (bounces, rays) and `albedo_boost` its `[indirect]` boost, which
        belongs to the exported materials. Pure transport: the intensity is applied where the light is summed.
        Ambient stays with `light.light`. Pass the source's `query` to reuse acceleration and `hide_emitters=False`
        to include visible sky in an incident radiance probe."""
        emitters = [item for item in baked_lights(lights) if item["type"] != "ambient"]
        source.corner_normals = corner_normals(source.p, source.tri_v)
        variant = variant or ray_query.VARIANT
        self.query = None
        export = source
        if variant.startswith("llvm"):
            self.query = query if query is not None else ray_query.RayQuery(
                source.p, source.tri_v, variant, hit_filter=getattr(source, "alpha_test", None), robust=True)
            export = copy.copy(source)
            export.alpha_test = None  # The query has already followed alpha holes when it reports a surface.
        self.scene = prepare(export, emitters, double_sided, variant=variant, keep_textures=True,
                             albedo_boost=albedo_boost)
        self.mi = self.scene.mi
        self.bounces, self.rays = indirect.bounces, indirect.rays
        self.hide_emitters = hide_emitters
        if self.query is None:
            settings = integrator(self.bounces + 1, self.scene.masked)
            self.integrator = self.mi.load_dict(dict(settings, hide_emitters=hide_emitters))
        else:
            mi = self.mi
            shapes = {shape.id(): shape for shape in self.scene.scene.shapes()}
            materials, slot = np.unique(source.tri_m, return_inverse=True)
            self.shapes = mi.ShapePtr([shapes[f"mesh_{material}"] for material in materials])
            local = np.zeros(len(slot), dtype=np.uint32)
            for index in range(len(materials)):
                chosen = slot == index
                local[chosen] = np.arange(chosen.sum(), dtype=np.uint32)
            self.material_slot = mi.UInt32(slot.astype(np.uint32))
            self.local_triangle = mi.UInt32(local)

    def bounce(self, points, normals, ray_offset, frame=fixed_frame):
        """device_bounce for NumPy points and unit normals."""
        mi = self.mi
        return rows(self.device_bounce(vectors(mi.Point3f, points), vectors(mi.Vector3f, normals), ray_offset,
                                       frame=frame), len(points))

    def device_bounce(self, points, normals, ray_offset, side=0, frame=fixed_frame):
        """The bounced light at each point (Dr.Jit arrays), on its `normals` side, along each point's `frame`
        (light.fixed_frame or light.turned_frame): the mean over the point's rays."""
        import drjit as dr

        mi = self.mi
        ray = hemisphere_ray(mi, points + normals * ray_offset, normals, frame(points, normals),
                             sky_directions(self.rays))

        def radiance(point, k, chunk):
            return self._sample(ray(point, k), SEED + side * SIDE_SEEDS + chunk)

        return summed_rays(mi, mi.Color3f, dr.width(points), self.rays, radiance) / self.rays

    def _sample(self, ray, seed):
        import drjit as dr

        sampler = self.mi.load_dict({"type": "independent"})
        sampler.seed(seed, dr.width(ray))
        with precise_ray_math(ray.d.x):
            if self.query is None:
                return self.integrator.sample(self.scene.scene, sampler, ray)[0]
            return self._trace_llvm(ray, sampler)

    def _surface(self, ray, active):
        """Map a RayQuery hit back to Mitsuba's material mesh for its BSDF and shading frame."""
        dr, mi = self.query.dr, self.mi
        hit = self.query.device_hits(ray, active)
        _, u, v = self.query.barycentrics(hit.prim, hit.where, hit.valid)
        slot = dr.gather(mi.UInt32, self.material_slot, hit.prim, hit.valid)
        pi = dr.zeros(mi.PreliminaryIntersection3f)
        pi.valid = hit.valid
        pi.t = dr.select(hit.valid, hit.t, dr.inf)
        pi.prim_uv = mi.Point2f(u, v)
        pi.prim_index = dr.gather(mi.UInt32, self.local_triangle, hit.prim, hit.valid)
        pi.shape_index = slot
        pi.shape = dr.gather(mi.ShapePtr, self.shapes, slot, hit.valid)
        return pi.compute_surface_interaction(ray, mi.RayFlags.All, active=hit.valid)

    def _trace_llvm(self, ray, sampler):
        """Sample direct and environment light at the diffuse hits, using MIS to combine both strategies."""
        from mitsuba.ad.integrators.common import mis_weight

        dr, mi = self.query.dr, self.mi
        scene = self.scene.scene
        sky = scene.environment()
        context = mi.BSDFContext()
        active = mi.Bool(True)
        throughput, radiance = mi.Color3f(1), mi.Color3f(0)
        for depth in range(self.bounces + 1):
            si = self._surface(ray, active)
            if sky is not None and (depth or not self.hide_emitters):
                miss = active & ~si.is_valid()
                weight = 1.0
                if depth:
                    ds = mi.DirectionSample3f(scene, si=si, ref=previous)
                    weight = mis_weight(previous_pdf, scene.pdf_emitter_direction(previous, ds, miss))
                radiance += dr.select(miss, throughput * weight * sky.eval(si, miss), 0)
            if depth == self.bounces:
                break
            active &= si.is_valid()
            bsdf = si.bsdf(ray)
            ds, emitted = scene.sample_emitter_direction(si, sampler.next_2d(), False, active)
            sampled = active & (ds.pdf > 0)
            shadow = si.spawn_ray(ds.d)
            shadow.maxt = ds.dist * (1 - mi.math.ShadowEpsilon)
            clear = sampled & ~self.query.device_blocked(shadow, sampled)
            value, bsdf_pdf = bsdf.eval_pdf(context, si, si.to_local(ds.d), clear)
            weight = dr.select(ds.delta, 1, mis_weight(ds.pdf, bsdf_pdf))
            radiance += dr.select(clear, throughput * value * weight * emitted, 0)
            if depth + 1 == self.bounces and sky is None:
                break
            bs, reflected = bsdf.sample(context, si, sampler.next_1d(), sampler.next_2d(), active)
            ray = si.spawn_ray(si.to_world(bs.wo))
            active &= bs.pdf > 0
            throughput *= reflected
            previous_pdf, previous = bs.pdf, si
            dr.eval(active, ray, throughput, radiance, previous_pdf, previous)
        return radiance

    def _radiance(self, origin, direction, seed):
        """What the path integrator gathers along NumPy rays, one sample stream seeded by `seed`."""
        import drjit as dr

        mi = self.mi
        ray = mi.Ray3f(vectors(mi.Point3f, origin), vectors(mi.Vector3f, direction))
        radiance = self._sample(ray, seed)
        dr.eval(radiance)
        return rows(radiance, len(origin))
